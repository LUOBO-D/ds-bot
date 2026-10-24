# 关系状态（P2：会变、会回落、会影响说话）

> 2026-10-22 起：她对他人的态度从「角色卡写死的标签」变成「带温度的关系状态」。
> P1 只记录和展示；P2（本页）接上了「会变」和「影响行为」两件事。

## 数据

```sql
relationships(persona, user_id, stage, warmth, tension, trust,
              baseline_warmth, note, last_event_at, last_conflict_at,
              cold_until, updated_at)

relationship_events(id, at, persona, user_id, kind,
                    delta_warmth, delta_tension, reason, source_msg_id)
```

- `warmth` 0~100：亲密温度，越高越熟
- `tension` 0~100：没解开的别扭/委屈，越高越僵
- `trust` 0~100：长期信任（当前只存不用）
- `baseline_warmth`：关系的「底」，时间久了会往这里回落
- 关系按 `persona` + `user_id` 双隔离；每个好友各自一条

## 三个阶段怎么走

### 1. 日常信号（每轮对话后）

`memory.reflect` 的 JSON 里加了 `relationship` 字段，由反思模型给：

```json
"relationship": {"delta_warmth": 0.0, "delta_tension": 0.0,
                 "kind": "chat|warm|conflict|repair|neutral",
                 "reason": "哪句话/哪件事"}
```

- 只认**明显**的信号：被认真对待 / 被敷衍 / 吵架 / 和好；日常客套一律 0
- 单次限幅 `±5`（好感）、`±6`（张力）
- 每人每天正向、负向好感增量各封顶 `±8`（`RELATIONSHIP_DAILY_CAP`）
- 手动调整和每日衰减**不计入**这个上限，否则一天就调不动了

### 2. 时间衰减（每天一次，心跳里跑）

- 好感每天向 `baseline_warmth` 回落 `1` 点（低于底线时回升 0.5）
- 张力每天 `−3`（`RELATIONSHIP_DECAY_TENSION`）
- 超过 `7` 天没说话（`RELATIONSHIP_NEGLECT_DAYS`），回落速度翻倍 —— 长期不理她，关系真的会退
- 用 kv `relationship_decay_day` 防重复；一天只落一次
- 张力 > 60 进入冷战（`cold_until = now + 24h`）；到期或张力降到 40 以下自动解除

### 3. 影响行为

`RelationshipService.block()` 会生成一段关系块，注入 prompt（mood 之后、life 之前）：

```
你们现在的关系（只影响你说话的分寸，别提分数，也别解释这段文字）：
- 阶段：熟络（好感 35/100）。你们挺熟了：说话随意，可以损他两句、开点玩笑。
- 还有点没解开的别扭（张力 42）：别装没事，也别硬吵。
- 最近一次被暖到（10-22 21:03）：他记得我说过的话
```

阶段对应的分寸：

| 阶段 | 她说话的分寸 |
| --- | --- |
| 冷战 | 话短、客气，不主动开新话题，不翻旧账 |
| 生分 | 礼貌但不热络，不撒娇，不问私事 |
| 客气 | 礼貌、有分寸，可以聊但不往深里走 |
| 熟络 | 随意，可以损他两句、开玩笑 |
| 亲近 | 主动分享，在意他回不回，偶尔撒娇 |
| 黏人 | 想多聊两句，直白要关注，但不刷屏 |

主动消息（`qqbot/proactive.py`）：

- 冷战期不主动找他
- 生分 / 客气 / 熟络 / 亲近 / 黏人 的主动概率系数：`0.4 / 0.8 / 1.0 / 1.25 / 1.4`
- `RELATIONSHIP_INFLUENCE=0` 可以一键关掉所有行为影响（只记录、不改变说话方式）

## 阶段映射

`stage` 由温度/张力推出（`qqbot/store.py::_stage_of`）：

| 条件 | 阶段 |
| --- | --- |
| `cold_until` 未到 | 冷战 |
| `tension > 60` | 生分 |
| `warmth < 20` | 生分 |
| 20 ~ 34 | 客气 |
| 35 ~ 54 | 熟络 |
| 55 ~ 74 | 亲近 |
| ≥ 75 | 黏人 |

## 初始值（2026-10-21 定的）

- 主人（<好友QQ>）：**35**（熟络）
- 其他好友：**20**（客气）
- 环境变量：`RELATIONSHIP_SEED_OWNER=35`、`RELATIONSHIP_SEED_DEFAULT=20`

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/relationships` | 当前角色下每个好友的阶段/温度/张力/最近事件，附服务统计 |
| POST | `/api/relationships/adjust` | `{"uid":<好友QQ>,"warmth":2,"tension":0,"reason":"…"}` 手动调整 |
| POST | `/api/relationships/reset` | 重置（body 可带 `uid`，不带则全部重置回种子） |
| POST | `/api/relationships/decay` | 手动跑一次每日回落（验收用；正常由心跳跑） |

控制台「心智」页能看到一条只读的关系条：温度、张力、阶段。

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `RELATIONSHIP_ENABLED` | `1` | 关系系统总开关 |
| `RELATIONSHIP_INFLUENCE` | `1` | 是否让关系影响语气/主动性 |
| `RELATIONSHIP_SEED_OWNER` | `35` | owner 的初始温度 |
| `RELATIONSHIP_SEED_DEFAULT` | `20` | 其他好友的初始温度 |
| `RELATIONSHIP_DAILY_CAP` | `8` | 每人每天好感增量上限 |
| `RELATIONSHIP_DECAY_WARMTH` | `1.0` | 每天回落多少 |
| `RELATIONSHIP_DECAY_TENSION` | `3.0` | 张力每天消退多少 |
| `RELATIONSHIP_NEGLECT_DAYS` | `7` | 多少天没说话算冷落 |

## 已确定的规则（用户选的）

- 允许关系倒退到「生分」
- 允许冷战（张力 > 60 进入，冷 24 小时，现在会真的影响说话）
- 她**不会**主动说「我们最近是不是有点远」
- 数值不给用户看，只通过语气体现

## 设计取舍

- 信号走**反思模型**而不是关键词：吵架/和好是语义事件，正则认不全
- 日上限挡「礼貌性加分」：模型天然爱给正数，结构上限制比 prompt 里喊话可靠
- 衰减走**每天一次**而不是每小时：关系是慢变量，逐小时算会把噪声放大
- 行为影响只写进 prompt + 主动概率，不做硬编码台词：她的人设不能变成「温度计」
