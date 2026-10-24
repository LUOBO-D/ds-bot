# 在场感（presence）

> 2026-10-21 上线第一版：她「此刻」在哪、在做什么、被打断会说什么。

## 为什么需要它

生活线（`life_log` / `plan`）回答的是「她今天在过什么日子」，颗粒度是半天到一天；
聊天里真正需要的是「她**现在**在干嘛」——没有这一层，她只会说「我在改稿」这种泛泛的话，说不出「等一下，水开了」。

presence 是生活线的「当前指针」：15 分钟尺度、会过期、会被聊天打断。

## 数据

```sql
presence(
  id, at, day, persona,
  place TEXT,        -- 书房 / 厨房 / 地铁上 / 楼下便利店
  doing TEXT,        -- 在整理书架，刚把最上面一层清出来擦灰
  progress INTEGER,  -- 0~100（只在有进度的事上给）
  energy TEXT,       -- 专注 / 闲散 / 忙 / 困 / 累
  interrupt TEXT,    -- 被人叫住时第一句话
  until INTEGER,     -- 预计持续到几点
  source TEXT        -- life / night / fallback / chat
)
```

按 `persona` 隔离；每次只取最新一条作为「此刻」，`presence` 历史保留用于排查。

## 谁在推进

- `qqbot/keeper.py` 每 15 分钟（`LIFE_TICK_SECONDS`）调一次 `presence.tick()`。
- 规则：状态还没过期时，有 70% 概率原地延续（不生成）；过期或强制才生成新状态。
- 夜里 0–7 点默认「在睡」，不走模型。
- 生成用后台模型（`BACKGROUND_MODEL`，默认 deepseek-flash），输入：今天的日程、最近 4 条生活事件、当前心情、上一个状态；输出 JSON。
- 模型失败或输出空时，用日程第一项做兜底（`source=fallback`），保证永远有一条状态可用。

## 注入给聊天（每次回复）

- **在场块**：`现在 14:32。你此刻：在书房，在整理书架…精力闲散，大概还要 24 分钟。要是突然被人叫住，你第一句大概是「诶，怎么了？」`
- **时间距离块**：距他上一条消息多少分钟、距你上一条回复多少分钟、今天你们聊了多少条（来自 `messages` 表）。
- 两块都拼进 system 上下文，语气提示写明「真实状态，问起时自然带出，不用每条都主动报」。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/presence` | 当前状态 + 最近 N 条流水 + 统计 |
| POST | `/api/presence/tick?force=true` | 手动推进一次（调试用） |

控制台「总览」页顶部有「此刻」卡片：地点 / 在做什么 / 进度条 / 被打断时那句话。

## 开关

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PRESENCE_ENABLED` | 1 | 总开关（关掉后不生成、不注入） |
| `PRESENCE_STAY_PROBABILITY` | 0.7 | 到点后原地延续的概率 |
| `PRESENCE_MIN_MINUTES` / `PRESENCE_MAX_MINUTES` | 15 / 90 | 一条状态的存活区间 |
| `PRESENCE_HISTORY` | 20 | `/api/presence` 返回的历史条数 |
| `PRESENCE_NIGHT_SLEEP` | 1 | 0–7 点自动「在睡」 |

## 夜里被叫醒（2026-10-22）

- presence.is_asleep()：夜间状态（source=night）或描述里含「睡得/睡着/熟睡」即为睡着。
- 收到消息时 utoreply 先调 presence.wake_if_asleep()：改成「卧室 / 被消息吵醒，手机举到脸前，眼睛还没完全睁开 / 精力困 / interrupt「……嗯？几点了」」，有效期 15 分钟。
- 角色规则同步要求：被吵醒就带着睡意接话，不要编出「刚吃完饭」这类没发生的事。

## 已知边界

- 只有「状态」，还没有「延迟回复 / 先回一个词」——那是第二步（回复节奏），本版没做。
- 聊天里如果她自己说「我在洗澡」，目前不会回写 presence；下一轮可能对不上。需要回写时再加。
- 生成依赖生活线：某天生活线很空，presence 就会重复（已用兜底避免空值，但会出现「一直在书房」）。
- 回滚：`.cache/rollback_presence.py --restore` 会删除 `qqbot/presence.py`、`docs/PRESENCE.md` 并还原改动过的文件（上线前备份在 `.cache/presence-backup-v1/`）。
