# 心智层设计：记忆 / 情绪 / 生活线

> v1，2026-10-19 上线。目标不是「更聪明的回复」，而是让她在时间上连贯：她记得、她有自己的日子、她的情绪会漂。

## 1. 为什么这样分

| 层 | 回答的问题 | 存储 | 生命周期 |
| --- | --- | --- | --- |
| L0 工作记忆 | 刚才在聊什么 | `messages` 最近 N 条 | 默认 80 条滚动（`AUTO_REPLY_HISTORY`） |
| L0.5 当天备忘 | 今天一整天都聊了什么 | `day_memo` 滚动压缩 | 按天，随对话增量更新 |
| L0.6 想法流 | 她一个人时在想什么 | 	houghts | 每天 ≤40 条，保留最近 |
| L1 情节记忆 | 我们之间发生过什么 | `events` 事件卡 | 长期 |
| L2 语义记忆 | 关于他，我知道什么 | `memories` 事实 | 长期，带权重 |
| L2.5 性格 | 她本来是个什么样的人 | `kv traits:<slug>` + `trait_marks` | 周～月，重事件留痕 |
| L3 生活线 | 她今天在过什么日子 | `life_log` + `day_summary` | 按天 |
| L3.5 日记 | 她记得的那一天（连人带事） | `day_summary.summary` + `data/diary/<day>.md` | 按天，**同时作为记忆注入聊天** |

补充：情绪层（`emotion.py`）是分钟～小时；性格层（`personality.py`）是周～月，两者都按角色隔离。

补充：`memories` 同时承担「显式记住」（用户说「记住…」）和「反思提炼」（事后由模型总结），用 `kind` 与 `source` 区分。

## 2. 数据表

```sql
memories(id, at, kind, user_id, content, source, salience, last_used_at, weight)
events(id, at, user_id, kind, summary, emotion, salience, source, source_msg_id, mood_delta, archived, episode_id)
episodes(id, at, day, user_id, persona, title, summary, emotion, salience, source_ids, source)
life_log(id, at, day, kind, content, mood, tags)
day_summary(day PK, at, summary, mood, highlights)
day_memo(day, user_id, persona PK, memo, last_msg_id, msg_count, updated_at)
day_notes(day, user_id PK, summary, mood, highlights, persona)
self_reviews(id, at, day, model, message, proposals, error, delivered)
relationships(persona, user_id, stage, warmth, tension, trust, baseline_warmth, note, last_event_at, last_conflict_at, cold_until, updated_at)
relationship_events(id, at, persona, user_id, kind, delta_warmth, delta_tension, reason, source_msg_id)
```

- `kind`：`explicit` / `fact` / `event` / `preference`
- `source`：`chat`（显式记住）/ `reflection`（反思）/ `manual`
- `salience` 0–1，`weight` 随被召回次数上升（越常用越靠前），`last_used_at` 用于新鲜度排序。
- `events.archived=1`：这条碎片已经被夜间巩固收进情节卡，不再进 prompt，但**不删除**；
  `episode_id` 指回所属的情节卡。`episodes.source_ids` 是 JSON 数组，记着它由哪些碎片拼成。
- `self_reviews`：夜间自省的报告与提案，`proposals` 是 JSON 数组；`delivered=1` 表示已经发到 owner 的 QQ。

## 3. 情绪（`qqbot/emotion.py`）

三维：`valence`（愉悦）/ `arousal`（唤醒）/ `energy`（精力），外加一句 `note`（为什么）。

- 基线：0.44 / 0.38 / 0.70
- 每 tick 向基线回落（`DECAY_PER_TICK=0.18`），情绪是「会好起来的」而不是永久状态
- 来源：反思模型给出 `mood_delta`（-1..1），按 `scale` 衰减后叠加，并写一句中文 note
- 注入方式：`prompt_block()` 告诉模型「现在的心情、要真实体现在语气和长短上、别用数值说话」

### 3.1 关系温度（`qqbot/relationships.py`）

- 每轮反思的 JSON 多一个 `relationship` 字段（`delta_warmth` / `delta_tension` / `kind` / `reason`），只认明显信号：被认真对待、被敷衍、吵架、和好；日常客套一律 0。单次 ±5/±6，每人每天正负好感各封顶 ±8
- 心跳每天跑一次衰减：好感向 `baseline_warmth` 回落 1、张力 −3；超过 7 天没说话回落翻倍；张力 > 60 进冷战 24 小时，到期自动解除
- 聊天时 `RelationshipService.block()` 把阶段/张力/最近一次变化注入 prompt（mood 之后），只影响语气与分寸，不直接说数值
- 主动消息按阶段调节概率（冷战不主动；生分 0.4 → 黏人 1.4）
- `RELATIONSHIP_INFLUENCE=0` 可一键关掉行为影响，只记录不改变说话方式。细节见 [RELATIONSHIPS](RELATIONSHIPS.md)

## 4. 记忆（`qqbot/memory.py`）

- `terms(text)`：中文 2-gram + ASCII 词，用于 LIKE 命中
- `recall(uid, text, k)`：SQLite `memories` 关键词打分（命中数 × salience + weight），另取最近 `events` 8 条 + 昨天/前天的 `day_summary`
- `reflect(uid, user_text, reply, name, message_id)`：每条回复后异步跑一次，让模型输出 JSON：
  - `facts`（关于他的长期事实）、`event`（今天这件小事）、`mood_delta`
  - 落库到 `memories` / `events`，并更新 `mood`
- `update_memo(uid, name, force)`：**当天备忘**。把今天新聊的消息（每批 `MEMORY_MEMO_BATCH=60` 条，从早到晚推进）增量压进 `day_memo.memo`，保留仍然有效的内容、删掉过时的；同一人同一天只有一条，`last_msg_id` 逐批前进。积压超过 `MEMORY_MEMO_MAX_MSGS` 时不再只取最后 120 条，而是**按批滚压**、每批落一次库，模型中途失败也保住已经压好的部分；旧备忘接近字数上限时提示词要求真的重写压缩（同类合并、删寒暄），而不是往后追加。触发：每条回复后异步一次（`MEMORY_MEMO_MIN_SECONDS=180` 限流、`MEMORY_MEMO_MIN_MSGS=6` 起步），日结前再强制补一次
- `memo_block(uid)`：把当天备忘注入聊天上下文，让她「记得这一整天」而不是只记得最近 30 条
- `nightly(day, uid=...)`：23:30 把当天事件压成一段「她视角」的日记式摘要；按人日结优先吃当天备忘（已压缩过的对话），写 `day_notes`。模型输出截断或 JSON 解析失败时会**打捞正文降级入库**（`degraded=True`，计入 `stats.nightly_salvaged`），宁可少个标题也不把一整天的日记丢掉
- `consolidate(day, uid)`：**夜间巩固（情节卡）**。白天每轮对话都会写几条二三十字的 `events`，一天几百条就成了流水账；夜里把它们重组成几张 120~200 字的 `episodes`（谁做了什么、说了哪一句、她当时什么反应），碎片全部 `archived=1` 归档。碎片多的一天按时间**分块巩固**（90 条一块、每块最多 4 张卡），否则一次塞两百条进去，模型只会挑开头几件事、后面的细节全被略过；只归档不删除，可随时翻查；跑成功后再跑一次没有新碎片，天然幂等。`force=True` 才连已归档的一起重做（会替换当天旧卡）
- `episodes_window(uid, since_day, k)`：聊天时注入的情节卡不是「最新的几张」，而是**近 `MEMORY_EPISODES_DAYS` 天里按显著度挑**，再按时间从新到旧排——一天产出十几张卡时不会把前几天的全挤掉
- `consolidate_pending(...)`：兜底补跑——进程没开过夜、或刚上线时，按（日子 × 人 × 角色）把欠着的巩固补上；失败按原因分级退避：解析/空输出先退 5 分钟、连续失败翻倍（5→10→20…封顶 1 小时），调用异常直接退 1 小时，不会每拍都烧模型；退避状态落在 kv，重启后依然生效

### 4.1 向量召回（2026-10-22）

关键词 LIKE 只能命中字面相同的词，换个说法就召回不到。现在语义记忆多了一层向量召回：

- 每条记忆算一个 1024 维向量（`qwen3.7-text-embedding`，存 `memories.embedding`，`array('f')` 打包）。
- 聊天时先对这句话算向量，再和这个人的全部记忆算余弦：**≥0.45** 的按相似度 × 显著度 × 新鲜度排序，取前 `MEMORY_VECTOR_K` 条，再和关键词结果合并（向量命中的优先排前面，关键词补足剩余名额）。
- 向量算不出来（网络/额度）时自动退回纯关键词，不影响聊天。
- 白天新写的记忆在深夜里批量补向量（`backfill_embeddings`），一次 80 条，约 ¥0.0001。

### 4.2 记忆卫生（2026-10-22）

`memory.hygiene()` 每晚 23:30 跑一次，做三件事：

1. **合并语义重复**：同一个人、同角色卡下余弦 ≥0.90 的记忆聚成一簇，保留信息量最大的一条，其余 `archived=1`（不删除，可恢复）。
2. **归档过时**：超过 180 天、从没被召回、显著度 <0.5 的，归档。
3. **清理旧角色残留**：角色卡文件已经不存在的（比如删掉的沈知微），整批归档。

默认 `MEMORY_HYGIENE_DRY_RUN=1` 只出报告；写成 0 才会真的改数据。本次手动执行：合并 134 条、归档旧角色 41 条。

### 4.3 模型空返回与退避（2026-10-23）

`deepseek-flash` 这类推理档模型偶尔会把 token 全花在思考上、返回空正文，一晚能撞几十次。现在的处理分三层：

1. **原地重试**：`Brain.complete` 在同模型上先重试 `BRAIN_EMPTY_RETRIES` 次（间隔 `BRAIN_EMPTY_RETRY_DELAY`），仍空才回退 `DEEPSEEK_FALLBACK_MODEL`。
2. **临时降级**：主模型连续两次空返回，就把它拉黑 `BRAIN_EMPTY_COOLDOWN` 秒，冷却期内直接走备选，不再每次都先撞一次空。恢复成功会自动清掉拉黑。
3. **可观测**：`/api/state` 的 `mind.brain` 和 `/api/traffic` 暴露 `empty` / `fallbacks` / `short_circuits` / `degraded`，出问题不用翻日志。

夜间任务（日结、巩固）的退避现在**落库到 kv**（`memfail:<kind>:<day>:<uid>:<persona>`）：进程半夜重启，也不会立刻把刚失败的任务再撞一遍。日结失败退 15 分钟；巩固按原因分级（解析/空输出 5 分钟起、指数翻倍封顶 1 小时，调用异常 1 小时）。备忘批次失败时保留旧备忘不写空，下一拍从最后成功的 `last_msg_id` 继续。

4. **错误分类与告警**（2026-10-24）：`BrainError` 细分为 `auth` / `balance` / `rate_limit` / `server` / `timeout` / `http`。402 余额不足会进入 `BRAIN_BALANCE_COOLDOWN` 秒冷却，冷却期内直接失败、不再打上游；keeper 每拍检查 `brain.balance_blocked`，只在状态翻转时私聊 owner 一条告警（6 小时去重），`/api/state` 的 `mind.brain.balance_blocked` 与 `last_error` 可查。401/402 不再重试也不切备选模型（切了也一样失败）。
5. **余额巡检**（2026-10-24）：除 402 事后告警，心跳每 `BALANCE_CHECK_SECONDS`（默认 6 小时）查一次 `/user/balance`；余额低于 `BALANCE_ALERT_THRESHOLD`（默认 5 元）或账户不可用就私聊 owner，24 小时内不重复。最近一次余额快照在 `/api/state` 的 `mind.balance`（`total` / `currency` / `low` / `checked_at`）。
6. **任务健康**（2026-10-24）：`qqbot/health.py` 的 `TaskHealth` 把日结、巩固、备忘、自省的状态（上次成功/失败、连续失败数、下次重试时间、最后错误与结果摘要）落到 kv `task_health`，并暴露在 `/api/state` 的 `mind.tasks`。失败的任务到点前不会重复撞；这些任务在心跳里独立跑，慢任务不再堵住心跳循环。

## 5. 生活线（`qqbot/life.py`）

- `ensure_plan(day)`：每天第一次心跳时生成日程
  - `mood_start`（醒来时的心情）、`plan`（3–5 条今天要做的事）、`intention`（心里挂着的一件事）
- `tick()`：15 分钟一拍，45% 概率推进一个小事件（正在做的事 / 路上的见闻 / 想到的事），深夜静默
- `context_block(day, limit=3)`：把「今天醒来的样子 + 日程 + 心里挂着的 + 今天已发生的事」拼成一段，注入对话
- 不发主动消息：生活线只影响她说话时自然带出的内容

## 6. 心跳（`qqbot/keeper.py`）

`LIFE_TICK_SECONDS=900` 的后台任务：

1. `mood.decay()`
2. `life.tick()`
3. 到点（`NIGHTLY_TIME=23:30`）且当天未做、且 `task_health.nightly` 不在退避期 → `memory.nightly()`
4. 记忆巩固：过去的（日子 × 人）随时补，当天的到 23:30 之后再做 → `memory.consolidate_pending()`（按 `task_health.consolidate` 退避）
5. 夜间自省：到点（`SELF_REVIEW_TIME=23:40`）且当天未做 → 以独立 `asyncio` 任务跑 `self_review.maybe_run()`，只读翻工程、写提案、发消息给 owner；超过 `SELF_REVIEW_TIMEOUT` 视为卡死可被下一拍接管
6. 备忘滚压、关系衰减等按 `TaskHealth.due()` 门控，失败写退避、成功清状态

每拍开头还会检查 `brain.balance_blocked`，余额不足时私聊 owner 一次告警；另外每 `BALANCE_CHECK_SECONDS` 查一次账户余额，低于预警线提前提醒，不等 402。

全部有状态统计（`/api/keeper`：ticks / life_events / nightlies / errors / last_error / self_reviews / brain_alerts）。`/api/state` 的 `mind.tasks` 可看每个后台任务的上次成败与下次重试时间。

## 7. 上下文装配（一次回复）

```
system: persona 卡（当前角色）
system: 能力说明（识图/语音/表情包等）
system: 你记得关于他的事：<memories 命中>
system: 你还记得的这些日子：<episodes 情节卡，近 7 天按显著度挑 N 张>
system: 你们之间发生过的事：<还没巩固的 events 碎片>
system: 今天和他聊过的重点：<day_memo 当天备忘>
system: 你最近写的日记：<diary_block：最近 2 天，各截断 700 字>
system: 你自己这一两天：<生活线>
system: 社交线（好友空间动态）
system: 你现在的情绪：<mood>
system: 你们现在的关系：<阶段/张力/最近一次变化，只影响分寸>
system: 你刚刚真的读了这些东西：<[读取] 块，仅 owner 说「看看 X」时出现>
system: 你的本子：<love/ 最近写了什么，一句话，没有就空着>
system: 最近说过的话（防复读）
user:   历史对话 N 条 + 当前消息
```

`/api/chat` 返回值里带 `context` 字段，可直接看到本次注入了什么。实测一次 1487 prompt tokens（缓存命中 1152），1.2s 左右出话。

## 8. 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/mind` | 情绪 + 生活线 + 心跳 + 记忆一步看全 |
| GET | `/api/diary?day=` | 某一天的日记（`data/diary/<day>.md`） |
| GET | `/api/diaries` | 写过日记的日期列表（控制台日记页用） |
| GET/POST | `/api/mood` | 读写情绪 |
| GET | `/api/memory` | 列出事实（`?limit=`） |
| POST | `/api/memory` | 手写一条（`{content,kind}`） |
| DELETE | `/api/memory/{id}` | 删一条事实 |
| GET | `/api/memory/events` | 事件卡（`?limit=&kind=`） |
| DELETE | `/api/memory/events/{id}` | 删事件卡 |
| GET | `/api/memory/days` | 每日摘要 |
| POST | `/api/memory/reflect` | 手动触发一次反思（测试用） |
| POST | `/api/memory/nightly` | 手动触发日结（测试用） |
| GET | `/api/memory/episodes` | 已巩固的情节卡（`?uid=&limit=&persona=`） |
| POST | `/api/memory/consolidate` | 手动巩固（`?day=&uid=&force=`；不传 `uid` 就把欠着的都补一遍） |
| GET | `/api/self/reviews` | 她的夜间自省记录（`?limit=&day=`） |
| POST | `/api/self/review` | 立刻让她只读翻一遍工程并发给 owner（`?notify=`，可能跑 1~2 分钟） |
| GET | `/api/love` | 她自己的本子：目录、最近几篇、统计 |
| GET | `/api/love/file?name=` | 读本子里的一篇（只收 `.md`，路径限 `love/`） |
| POST | `/api/love` | 手动补写一篇（`{title, body}`，调试用） |
| GET | `/api/life` | 今日日程 + 生活日志 |
| POST | `/api/life/tick` | 手动推进一拍（测试用） |
| GET | `/api/keeper` | 心跳状态 |
| POST | `/api/keeper/tick` | 立刻跑一拍 |

## 9. 开关与参数（`.env`）

```ini
MEMORY_RECALL_K=8
MEMORY_EPISODES_ENABLED=1
MEMORY_EPISODES_K=6
MEMORY_EPISODES_DAYS=7
MEMORY_EPISODE_MIN_EVENTS=3
MEMORY_EPISODE_MAX_CARDS=8
REFLECTION_ENABLED=1
MOOD_ENABLED=1
LIFE_ENABLED=1
LIFE_TICK_SECONDS=900
LIFE_EVENT_PROBABILITY=0.5
NIGHTLY_TIME=23:30
SELF_REVIEW_ENABLED=1
SELF_REVIEW_TIME=23:40
SELF_REVIEW_MAX_ROUNDS=8
SELF_REVIEW_TIMEOUT=300
SELF_REVIEW_BACKOFF=3600
SELF_REVIEW_MODEL=
SELF_REVIEW_NOTIFY=1
LOVE_ENABLED=1
LOVE_DIR=love
LOVE_MAX_CHARS=8000
LOVE_DAILY_MAX=5
BRAIN_BALANCE_COOLDOWN=600
BALANCE_ALERT_THRESHOLD=5
BALANCE_CHECK_SECONDS=21600
MOOD_BASE_VALENCE=0.44
```

## 10. 已知边界

- 检索是关键词 LIKE，不是向量；超出关键词的联想会漏（后续可加 sqlite-vec 或外部 embedding）
- 反思是每条消息触发，成本约为回复本身的 1/3；可改成「每 3–5 轮一次」或按显著度抽样
- 生活线是「叙述」而非「世界模型」：她不会真的记住三天前具体吃了什么，除非进了 `events` 或 `day_summary`
- 每天日程由模型生成，可能出现与现实时间不符的安排（如半夜在改稿），靠提示词约束，未做硬校验


## 日记与记忆（2026-10-20）

- 每天 23:30（或手动 `POST /api/memory/nightly`）写**一篇日记**：白天自己的生活 + 今天和各位朋友的相处，允许出现名字和对话细节，用第一人称转述。
- 日记同时写入 `day_summary.summary` 与 `data/diary/<day>.md`；聊天时 `diary_block()` 注入最近 2 天，作为「她记得的事」的一部分。
- 隐私：日记是她私下的记录，注入时会附一句「别人的私事只你自己知道，不要对其他人讲」；按人日结 `day_notes` 仍是严格私有的那一页。

## 隐私边界（不同好友之间）

好友名单（昵称/备注 + QQ 号）会整体注入每次聊天，让她知道「自己有哪些朋友」；但名单里没有任何聊天内容，别人的私聊与日结依然按人隔离。

她是一个「人」，所以情绪、生活线、空间动态是共享的；但**私密内容按 QQ 号隔离**。

| 数据 | 范围 | 说明 |
| --- | --- | --- |
| `messages` | 按 `user_id` | 最近 30 条对话只属于该好友 |
| `memories` | 按 `user_id`；`user_id IS NULL` 为「关于她自己」的通用事实 | 写入时带 uid，检索时 `user_id = uid OR user_id IS NULL` |
| `events` | 严格按 `user_id` | 情节记忆不跨人 |
| `day_notes` | 按 `(day, user_id)` 唯一 | 和每个人各一份日结，只注入给本人 |
| `day_summary` | 全局一份 | 只用生活线生成，**禁止写任何人的对话内容** |
| `life_log` / `mood` / `qzone_feeds` | 全局（按角色卡） | 她自己的生活，共享 |

- 23:30 心跳：先跑全局日结（`nightly(day)`，生活线专属 prompt），再对当天聊过的人逐个跑 `nightly(day, uid=...)`，各写一条 `day_notes`。
- 手动补跑：`POST /api/memory/nightly?uid=10001`。
- 反向检查：`/api/chat` 返回的 `context.memory_text` 里不该出现别的 QQ 号相关的事实或日结。

## 11. 性格层（`qqbot/personality.py`）

| 维度 | 出厂 | 含义 |
| --- | --- | --- |
| closeness 亲密感 | 50 | 愿不愿意主动靠近 |
| talkativeness 话量 | 55 | 爱不爱说、说多说少 |
| sensitivity 敏感度 | 45 | 对语气与细节的在意 |
| tsundere 傲娇 | 60 | 嘴硬程度 |
| stability 稳定性 | 65 | 情绪起伏与恢复速度 |

- 日常互动只推「当前状态」，每天按 `TRAITS_NOW_RETURN` 回基线；
- 分量重的事件（权重 ≥ `TRAITS_MARK_MIN_WEIGHT`）才推「性格基线」，单次 ±2 封顶、累计偏离出厂 ±25，并写一条 `trait_marks` 年轮；
- 60 天没有新事件，基线极慢回出厂；管理员可单条回滚或整体 reset；
- 每 7 天写一段「我最近怎么了」的自我叙事，注入聊天（`TRAITS_NARRATIVE_DAYS`）。

情绪期（episode）：愉悦度跌破阈值时进入，带一句理由，持续 6~48 小时（越长越深），
到期自动回暖；期间正向安慰打折，避免一句「别难过」就满血复活。

接口：`GET /api/traits`、`POST /api/traits/mark|settle|narrative|rollback/{id}|reset`；
`/api/mood` 现在额外返回 `episode` 与 `style`（`playful/short/silent/tired/...`）。


## 语义召回（2026-10-22）
- `memories` 与 `events` 都有 1024 维向量（`qwen3.7-text-embedding`，存 `embedding` BLOB）。
- 聊天时：关键词命中 + 向量余弦混合；记忆阈值 0.45、情节卡阈值 0.45，最多各取 12 / 4 条排在前面。
- 每晚 23:30 自动回填新条目的向量（各 40/80 条）；`MEMORY_EMBEDDING_ENABLED=0` 可退回纯关键词。
- 接口：`GET /api/memory/vectors`、`POST /api/memory/vectors/backfill`、`POST /api/memory/hygiene?dry_run=`。

## 12. 夜间自省（2026-10-23）

她每晚只读地翻一遍自己的工程，像开发者一样提优化建议，并把复盘直接发到 owner 的 QQ。

- 入口：`qqbot/selfreview.py` 的 `SelfReview`；心跳第 5 步在 `SELF_REVIEW_TIME` 之后以独立任务调用 `maybe_run()`，每天只跑一次（`kv self_review_day` 去重）。失败按 `SELF_REVIEW_BACKOFF` 起指数退避（1h→2h→4h→8h），退避时间落 kv，重启后仍生效；单次运行超过 `SELF_REVIEW_TIMEOUT`（默认 300 秒）视为卡死，下一拍可以接管重跑，不会永久占着「已在运行」。
- 工具协议：模型每轮输出一个 JSON 对象，只允许三个只读动作 —— `ls`（列目录）、`read`（按行读文件）、`grep`（正则搜索）；最后一轮必须输出 `final`，带 `message` 与 2~5 条 `proposals`。
- 只读边界：路径必须落在仓库根目录内；`.env`、`data/`、`.git/`、`.venv/`、`friends.json`、日志与数据库、图片音频等二进制一律拒绝。她不能写文件、不能执行命令、不能改配置。
- 收敛约束：最多 6 次工具调用（读/搜），同一段内容重复读会被拒绝并要求给结论，最后一轮强制 `final`；读 `qqbot/selfreview.py` 本身会被直接挡回（防止她盯着自己的循环）。同一时刻只跑一份，自动触发撞上手动触发就跳过。
- 兜底：轮数用尽还没给 `final`，会再补一次「只输出结论」的短调用；仍不收敛就把过程摘要落成一条报告（`error` 里标未收敛），不会静默消失。
- 证据注入：启动时先给她一份运行时快照（库统计、最近的审计失败、日志里的 ERROR/WARNING、`git log`、`git status`），省掉前几轮瞎翻。
- 落库与发送：报告写进 `self_reviews`；`SELF_REVIEW_NOTIFY=1` 时通过 `actions.send_text("private", OWNER_UID, ...)` 发一条消息（发送失败不丢报告，下一次心跳补发）。
- 接口：`GET /api/self/reviews`、`POST /api/self/review?notify=`。
- 聊天内即时复盘（2026-10-24）：主人在私聊里发「看看工程 / 看下工程 / 看看代码 / 查查工程 / 工程复盘 / 翻翻工程 / /review / /工程」，她会先回一句「行，我去翻翻工程」，后台跑完同一条复盘再把结论发回这个会话；非主人只会收到「这个只有主人能看」，`SELF_REVIEW_ENABLED=0` 时回复「自省模块没开」。手动触发只是「现在看一眼」，不占用当晚的自动复盘（当晚到点照常跑）。
- 边界：她给的是**提案**，不会自己改代码；真正动手仍要走人审——这是有意的权限设计。
- 成本：每天一次、最多 8 轮；模型取 `SELF_REVIEW_MODEL`，留空则用主模型。final 要吐完整 JSON，建议配 `deepseek-chat` 这类非推理模型，本机 `.env` 已固定为 `deepseek-chat`（推理模型会在 max_tokens 处截断 final）。

## 13. 快速查看（2026-10-24）

「看看 X」现在是真的去读一眼，而不是顺着话编。

- 入口：`qqbot/reader.py` 的 `RepoReader`。`AutoReply._context()` 在 owner 私聊里解析「看看 / 看下 / 看一下 / 瞅瞅 / 读一下 / 查看 / 打开 + 目标」，命中就秒级读文件或列目录，结果拼成 `[读取] 路径（第 a-b 行 / 共 N 行）` 块，经 `ctx["read_text"]` 交给 `brain.chat(read_text=...)`，追加在历史之前。
- 目标写法：相对路径（`qqbot/brain.py`）、行范围（「前 40 行」「第 10-12 行」）、别名（`角色卡` → 当前人格卡、`配置` → `.env.example`、`README`、`目录`）。说「工程 / 项目 / 整个仓库」不接管，继续走 selfreview 的深度复盘。
- 边界：与自省一致——路径必须在仓库内，拒绝 `.env`、`data/`、`.git/`、`.venv/`、`friends.json`、日志、数据库与二进制；单次最多 120 行 / 6000 字，目录最多列 40 项；只读，不写、不执行。
- 事实闸门（P0）：`CAPABILITY_NOTE` 和角色卡都写明「没有 [读取] 块就看不到文件」。回复生成后 `_check_vision_claim()` 检查「看到了 / 我看了 / 瞄了一眼 / 能看到」这类措辞，当轮没有读取记录就记一次 `stats["claims_without_read"]` 并打 warning——先只观测，用来判断提示词是否真的压住了编造。
- 观测：`GET /api/brain` 返回的 `stats` 里有 `reads` 与 `claims_without_read`；每次读取写一条 audit（`action=read`）。
- 还没做：自然语言意图识别（「你能看到你的角色卡吗」这种问法），计划 P2 再接；整仓深度复盘仍然手动「看看工程」或夜里自动跑。

## 自省与日结的故障兜底（2026-10-24）

- **日结原始输出留档**：memory.nightly() 解析失败或正文为空时，把模型原始返回写入 data/diary/<day>[__uid].raw.txt（带时间戳分隔，可追加多次），返回值带 
aw_path；不再只留一行日志。
- **当天备忘降级追加**：update_memo() 某一批两次都返回空时，不再直接返回 empty memo，而是把这一批原文要点以「追加（未压缩）：」形式拼进旧备忘（受 MEMORY_MEMO_MAX_CHARS 限制），并记 stats.memo_degraded。
- **自省任务可观察**：SelfReview.status() + GET /api/self/status（running / running_for / fail_until / retry_in / fails / last_day / notify）；退避时间同时落 kv，进程重启后仍认；单飞由 _running + SELF_REVIEW_TIMEOUT 强制接管兜底。
- **自省不再默认推 QQ**：SELF_REVIEW_NOTIFY=0（默认），POST /api/self/review 默认 
otify=false；结果只落库，由对话/控制台查看。

## 14. 她自己的本子（`love/`，2026-10-24）

她有一个只属于她的文件夹 `love/`，里面只放 Markdown 文档。

- **怎么写**：聊天时她在回复最后写 `[[love]]` 标题 + 正文 `[[/love]]`，`AutoReply._extract_love_notes` 会把块取出来落盘，并把整块从要发出去的消息里删掉——对方看不到这段。
- **落到哪**：`love/<日期>-<标题>.md`，文件名由日期 + 标题净化生成（只留中英文、数字、`_`、`-`），不建子目录；标题里的 `../` 之类会被抹掉。
- **边界**（`qqbot/love.py`）：目录必须在工程根内；只写 `.md`；单篇 ≤ `LOVE_MAX_CHARS`，每天 ≤ `LOVE_DAILY_MAX` 篇；写失败会把内容退回回复里说出来，不会凭空消失。
- **她会看到什么**：`love.block()` 一句话（最近写了哪几篇 / 还空着）随聊天注入，不占多少 token。
- **接口**：`GET /api/love`、`GET /api/love/file?name=`、`POST /api/love`。
- **不入库**：`love/*.md` 在 `.gitignore` 里，只保留 `love/README.md`；她的私密内容不会进公开仓库。
