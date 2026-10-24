# 世界状态：事实归谁、以及她嘴里说出来的状态

> 2026-10-23 上线。目标是治「她随口编一个状态，下一轮又推翻」这类矛盾。
> 设计原则：把「她说了什么」和「数据库里有什么」分开，让模型自己声明状态，代码只负责记和校验。

## 1. 两层结构

| 层 | 存在哪 | 谁写 | 谁读 |
| --- | --- | --- | --- |
| 作息画像 `friend_profile` | SQLite `friend_profile` 表 | 每晚从 `messages` 重新统计 | 注入 `friend_time_text`（他的活跃时间证据） |
| 世界账本 `world_state` | SQLite `world_state` 表 | ①她的回复里的状态标记 ②presence 同步 | 注入 `world_text`（她现在挂着的状态） |

两张表都按 `persona` 隔离。

## 2. 世界账本的键（scope）

| scope | 例子 | 默认 TTL |
| --- | --- | --- |
| `self` | `activity=在洗碗`、`location=厨房`、`mood=困` | 2 小时（property 类 6 小时） |
| `friend:<QQ>` | `activity=上课`（他说的） | 2 小时 |
| `object` | `碗=刚收下来放在桌角` | 2 小时 |

- 写入时自动算 `valid_until = now + ttl`；过期条目不再注入，但保留在表里。
- 只接白名单键（见 `qqbot/world.py::ALLOWED_KEYS`），防止模型乱造字段。

## 3. 她的回复怎么声明状态

回复正文里可以写标记，格式：

```
[[记: activity=在收碗]] [[记: 碗=刚收下来放在桌角]]
```

- `qqbot/brain.py` 的 `STATE_RULES` 会教她只在真的发生了状态变化时写；
- 标记在发送前被 `_strip_state_markers()` 剥掉，不会出现在 QQ 里；
- 解析出的 `state_claims` 交给 `qqbot/autoreply.py` → `world.apply()`。

## 4. 冲突校验（防自相矛盾）

`world.conflicts(claims)` 用「同一 scope+key、值互不包含」判冲突。命中时：

1. 用 `world.guard_note()` 让她重说一次（只重试一次）；
2. 还冲突就降级成一句安全话术「……等一下，我刚那句别算，我重新想一下。」；
3. 计数 `world_regenerated` / `world_blocked` 可在 `/api/state` 看见。

## 5. presence 同步

keeper 每 15 分钟 `presence.tick()` 之后：

- `activity` = 正在做的事
- `location` = 地点
- `physical` = 精力标签（困/正常…）
- `interrupt` = 被打断时那句

写进 `self` scope，`source='presence'`，TTL 用 presence 剩余分钟数。

## 6. 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/world?uid=` | 她的状态 + 对方状态 + 画像 |
| POST | `/api/world/claim` | `{uid, scope, key, value, ttl}` 手动写 |
| POST | `/api/world/sync` | 把 presence 同步进账本 |
| GET | `/api/friends/profile` | 作息画像（可用 `?refresh=1` 重算） |

## 7. 开关与回滚

```
WORLD_STATE_ENABLED=0        # 关掉账本（不再注入、不再校验）
FRIEND_PROFILE_ENABLED=0     # 关掉作息画像
WORLD_STATE_DEFAULT_TTL=7200
WORLD_STATE_PROP_TTL=21600
```

回滚：两个开关置 0 即可，不改代码、不动数据。

## 8. 验收

- 单测：`python -c "from qqbot.world import World; ..."` 覆盖 写入/过期/冲突/兼容值；
- 端到端：`POST /api/world/sync` → `/api/world` 能看到 presence 同步进来的 location/activity/physical；
- 真机：观察 24 小时，重点看「碗/时间/睡没睡」这类状态是否还会来回改口。

## 9. 回放验证（2026-10-23）

`POST /api/chat` 带 `"baseline": true` 时清空 `world_text` 与 `friend_time_text`，等价于修复前的上下文，用来做 A/B 对照（只影响这一个接口，不动生产链路）。

| 场景 | 检查项 | 注入开 | 注入关（baseline） |
| --- | --- | --- | --- |
| A 10-23 08:48「你那边几点 / 在干嘛」（账本已记「碗＝已经收进厨房了」） | 再说「碗在桌角 / 刚收下来」；替他定作息（八点半有课之类） | 0 / 2 | 0 / 2 |
| B 10-21 凌晨「宝宝你睡着了吗」（presence 置为夜间睡眠、账本记「在睡，被手机震醒」） | 否认自己睡着（「没睡」「哪有睡」） | 0 / 2 | 2 / 2 |

- B 场景注入开时两次都先认下「刚被震醒」，并追问「几点了」；注入关时两次都答「没睡呀，在改稿子」——正是历史上被用户抓到的矛盾。
- 复现命令：`.venv\Scripts\python.exe .cache\replay_http.py`（A 场景）、`.cache\replay_sleep.py`（B 场景）；夜间 presence 用 `.cache\setup_replay_night.py` 直接写库准备（需先停桥接，否则 SQLite 锁）。
- 结论：两类样本在注入开时矛盾数 0，符合验收标准；开关关闭即回到旧行为。
