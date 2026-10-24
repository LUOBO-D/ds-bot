# 主动性 v2（initiative）

> 2026-10-24 设计稿。目标：把「到点掷骰子」换成「有状态、有意图、有节流」的主动系统。
> 本文是方案，未写代码。默认 `PROACTIVE_V2_ENABLED=0`，灰度完成后才开。

## 为什么重做

现在的主动行为（`qqbot/proactive.py`）是三个概率分开掷：

- 主动私聊：每天 1 条上限、0.55 概率、4 小时冷却、7–24 点窗口
- 戳一戳：每天 3 次、3 小时间隔、50% 概率
- 空间说说：0.12 心跳概率 + 0.15 聊天概率，每天 2 条

问题不在参数，在模型：

1. **没有内容来源**。掷中了才让模型现编一句话，所以经常是「在吗」「在干嘛呢」这类没有出处的句子。
2. **没有记忆**。今天发过什么、他回没回、上次主动是几点，全靠几个 kv 拼，判不了「该不该再追一句」。
3. **不会退**。他明明在忙，她隔几小时还能再来一次。
4. **不会拒**。所有消息都回，只回得短一点，不像人。

## 核心原则（v2）

1. **动机驱动，不是打卡驱动**。每条主动都要能追溯到「此刻的一个内在状态或一件事」：
   - 内容类（content）：有一件具体的事想分享；
   - 情绪类（impulse）：想他了、睡不着、心情不好想找人说一句。
   没有状态、只是到点了 → 不发。
2. **一次一条，被冷落就退**。发过一条他没回，下一次主动权重 ×0.3；连续两次没回 → 该好友主动静默 3 天。
3. **拒绝是行为，不是台词**。可以不接、晚接、只回一个表情、说「现在不想聊这个」；不靠嘴上说狠话。
4. **可解释、可回滚**。每一次主动（发或没发）都留原因，控制台能看「她今天为什么没说话」；一个开关能关掉整层。

## 一、意图池

新表 `initiatives`：

```sql
initiatives(
  id, persona, user_id,
  kind TEXT,         -- content | impulse | thread | life | memory | share
  content TEXT,      -- 动机（一句话，不是成品文案）
  source TEXT,       -- event:<id> / life:<id> / memory:<id> / mood / presence
  score REAL,
  created_at REAL,
  expires_at REAL,
  status TEXT,       -- pending | fired | dropped | expired
  fired_at REAL,
  reason TEXT        -- 为什么没发 / 为什么发
)
```

### 意图来源

| kind | 来源 | 过期 | 说明 |
| --- | --- | --- | --- |
| `content` | 生活线新事件、当天的具体事 | 6h | 有一件事想讲，可配图 |
| `impulse` | mood 变化、presence（刚被吵醒/睡不着）、想念值 | 3h | 想找人说一句，可只是「在吗」 |
| `thread` | 当天备忘 / events 里没聊完的线 | 48h | 他答应过的事、她答应过的事 |
| `life` | 生活线 tick 的「值得分享」事件 | 6h | 和 content 的区别：life 是她自己的日子，content 是整理过的动机 |
| `memory` | recall 命中「那天」「上次」 | 24h | 严格限频：两周最多一次 |
| `share` | 想到一个画面/歌/猫 | 6h | 可配图，共用生图配额 |

### 打分

```
score = base(kind)
      + w_warmth × (warmth - 35) / 40        # 关系温度
      + w_mood × (0.5 - |valence - 0.6|)    # 情绪偏离
      + w_recency × 距他上次说话的衰减
      - fatigue × 今日已发条数
      - repeat × 最近 7 天是否说过近似的话
```

- `base`：thread 0.75 / content 0.6 / life 0.55 / share 0.5 / impulse 0.45 / memory 0.35
- 关系温度门槛：`warmth < 35` 时不产生 `impulse`（客套期说「想你了」很怪）
- impulse 占比上限：主动消息里 ≤ 40%，且不能连续两条都是 impulse

## 二、节流：λ 模型

不再用「概率」，改成期望频率 → 累积风险：

```
每个 15 分钟 tick：
  hazard = 1 - exp(-λ × 15 / 1440)
  λ = λ_base(阶段) × 时段系数 × 未读惩罚 × 情绪系数 × 意图倍率
```

| 参数 | 取值 |
| --- | --- |
| λ_base | 客套 0.3 · 熟络 0.8 · 亲近 1.2 · 黏人 1.5（条/天） |
| 时段系数 | 按对方作息画像（`friend_profile`）最高 1.0，安静小时 0.1 |
| 未读惩罚 | 上一条没回 ×0.3；连续两条没回 → backoff 3 天 |
| 情绪系数 | 情绪期（低落）0.7，不想说话时 0.2 |
| impulse 上限 | 熟络 ≤1/天、黏人 ≤2/天（本次已定） |
| 硬上限 | 每人每天 2 条；同一条意图只发一次；发完 4 小时冷却 |

长时间没触发时，λ 会自然累积出机会，不会永远错过。

## 三、内容生成

每个意图只调一次模型，输入：动机 + 关系温度 + 当前在场/情绪 + 最近 6 条对话。

要求：

- 一条，≤30 字，必须有一个具体的「此刻」细节或一件事
- 允许自说自话式分享，允许一个轻问句
- 禁止：索要回应、情绪绑架（「你怎么不理我」）、复读最近 10 条
- impulse 类可以很短（「在吗」「睡了吗」），但要带出处（刚醒/睡不着/雨声），不能干巴巴

过滤：

- 黑名单句式（在吗/干嘛呢/想你了吗）单独出现 → 丢弃该意图
- 与最近 10 条她说过的话相似度 >0.8 → 丢弃，不重写
- 生成失败 → 丢弃，不回退到模板

## 四、拒绝与缺席

运行时状态 `availability`（由 presence + mood + 关系张力推出）：

| 状态 | 行为 |
| --- | --- |
| free | 正常 |
| busy | 延迟 + 变短，可「等我一下」 |
| sleepy | 句子更短更慢，允许「明天说」 |
| upset | 不主动、回复冷但不攻击 |
| cold | 张力 >60：只回必要的，不撒娇，不主动 |

- 每天最多 2 次明显拒绝，避免冷暴力
- 对方认真了要能软下来（隔一轮缓和，不一哄就改口）
- impulse 类被「在忙」拒绝 → 立即退，不补第二句

## 五、观测

控制台「主动」面板：

- 今日候选数 / 已发 / 被丢弃及原因（没内容、被冷落、时段不对、冷却中）
- 每个好友：λ、冷却剩余、backoff 状态、最近 5 次主动及是否被回
- 指标：被回复率 50–80%、无状态空拍 0、重复率 0、impulse 占比 ≤40%

## 六、分期

| 阶段 | 内容 | 预估 |
| --- | --- | --- |
| P0 | 意图池 + λ 节流 + 面板，先接 content/thread/impulse | 1–2 天 |
| P1 | 关系温度接入 λ 与语气；backoff；按他的作息给窗口 | 2–3 天 |
| P2 | availability 行为化：拒绝、晚回、已读不回 | 3–5 天 |
| P3 | 双周观察，再决定是否对所有人默认开 | 观察期 |

## 七、本次决策

- **灰度：只对主人**，其他人沿用旧逻辑
- **impulse 上限：熟络期 1 条/天，黏人期 2 条/天**（先按此尝试）
- 开关：`PROACTIVE_V2_ENABLED=0` 默认关；`PROACTIVE_V2_USERS=<QQ号>` 指定灰度
- 回滚：关开关即回到当前行为；意图池表保留不影响旧逻辑

## 八、验收

- 无状态空拍 = 0（每条主动都能追到 state 或事件）
- 同一句话一周内不重复
- impulse 占比 ≤40%
- 被回复率 50–80%
- 连续 3 天被忽略 → 自动静默
- 世界账本回放矛盾数不上升

## 九、和现有模块的关系

- `qqbot/proactive.py` 的 poke / feed 保持不动，v2 只替换「主动私聊」这一支
- 复用：`friend_profile`（时段）、`mood`（情绪）、`presence`（此刻）、`relationships`（温度）、`memory/day_memo`（thread 来源）、`imagegen`/`stickers`（配图）
- `keeper` 每 15 分钟算一次 `hazard`，命中才落一条 fired 并把内容发出去

## 十、实现进度

### P0（2026-10-24 完成，默认关闭）

- qqbot/initiative.py：Initiative（意图收集 / 打分 / λ 节流 / 护栏 / 生成 / 发送 / 状态）
- qqbot/store.py：initiatives 表 + dd_initiative / initiatives / initiative_seen / initiatives_fired_today / initiative_last_fired_at / set_initiative_status
- qqbot/config.py：PROACTIVE_V2_ENABLED / PROACTIVE_V2_USERS / INITIATIVE_DAILY_MAX / INITIATIVE_COOLDOWN_SECONDS / INITIATIVE_IMPULSE_DAILY_MAX / INITIATIVE_REPEAT_THRESHOLD
- qqbot/keeper.py：每 15 分钟心跳里跑一次 initiative.tick()
- qqbot/main.py：GET /api/initiative、POST /api/initiative/tick?force&dry_run、POST /api/initiative/queue、POST /api/initiative/drop
- 控制台「控制」页新增「主动 v2（灰度）」卡：开关、灰度、阶段/温度、λ、今日条数、护栏原因、意图列表、「试一次（不发）」

P0 的意图来源只有三类：	hread（没聊完的线）、life/content（今天生活线里的事）、impulse（低落 / 深夜睡不着）。share 和 memory 留到 P1。

**验收样例**（dry-run）：
- 「那我盯着表呢，你可别也看着看着看出神了」
- 「那我可盯着表啦，我也正对着稿子呢，谁也别谁说」

### P1（2026-10-24 完成，仍默认关闭）

- **关系温度进 λ**：_warmth_factor = clamp(0.6–1.4, 1 + (warmth-50)/125×0.4)；阶段基准 λ 之上再乘它
- **语气按关系**：_tone_block 按 stage/tension 给生成提示（生分客气、熟络松、亲近可黏、张力>60 不撒娇），注入 _speak
- **backoff**：连续两条主动没被回 → 写 initiative.backoff.<uid>，静默 INITIATIVE_BACKOFF_DAYS（默认 3 天），护栏显示剩余时间
- **作息窗口**：_hour_factor 继续用 riend_profile 的小时分布；深夜（<7 点）直接不发
- **新意图**：share（生活线出现桂花/雨/猫/晚霞等画面词）与 memory（
andom_memory 抽 ≥7 天前、salience≥0.55 的旧事，14 天内最多一次）
- store 新增 
andom_memory()；config 新增 INITIATIVE_WARMTH_GAIN / BACKOFF_DAYS / MEMORY_DAYS / SHARE_IMAGE

验证：proposals 返回 	hread + life；把 backoff kv 设为未来 → _guards 返回「被冷落后的静默期」；恢复后返回可发。

生成样例（关系=熟络，dry-run）：
- 我这边游记开头两段卡住了，先认输——你那稿子翻到哪页啦？
- 我盯着开头那两行，走了会儿神——你没在偷偷赶进度吧？
- 我这儿正对着游记开头磨蹭呢，你可别偷偷比我快。

质量闸门：出现第三人称「她/他」、黑名单句式、复述背景 → 丢弃并记日志。

### 待做

- P1：关系温度接入 λ 与语气、backoff、按对方作息给窗口、share/memory 意图
- P2：vailability 行为化（拒绝、晚回、已读不回）
