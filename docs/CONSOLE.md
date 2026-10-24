# 控制台（Web Console）

> 2026-10-20 上线。浏览器里就能看她、改她，不用再敲 curl。

打开 <http://127.0.0.1:3001/ui/>，首次输入 `.env` 里的 `ADMIN_TOKEN`；token 只存在本机浏览器
`localStorage`（key：`dafeiyu.console.token`），不会上传。

## 页面

- **日记**：她每天的日记（`data/diary/<day>.md`），左侧按天列表，可翻页、可「让她现在写一篇」（`POST /api/memory/nightly`）。


| 页面 | 看什么 | 能做什么 |
| --- | --- | --- |
| 总览 | 连接状态、累计消息、自动回复参数、并发、今日心情、性格刻度、生活线、最近消息 | 刷新 |
| 聊天 | 好友列表、两人对话（图/语音/表情包会标成占位文字） | 搜索、以她的身份直接发消息 |
| 心智 | 情绪三个环、当天备忘、情节记忆、长期记忆、性格年轮 | 搜关键词、删单条记忆、切角色 |
| 控制 | 自动回复开关、回复参数、运行状态（戳一戳/说说/私聊/生图/签名） | 戳一下、换个签名、说说预览、跑一次心跳 |
| 素材 | 表情包库、收到的图片、她生成过的图 | 浏览 |

右上角「换角色」会列出 `assets/personas/` 下的角色卡并切换（等价于 QQ 里发「切换角色 X」）。

## 实现

- 纯静态前端：`qqbot/webui/index.html` + `styles.css` + `app.js`，零构建、零依赖。
- `qqbot/main.py` 末尾挂载：`/ui`（StaticFiles，`html=True`）、`/media/inbox`、`/media/outbox`；
  `/` 302 到 `/ui/`；新增 `GET /api/media/outbox` 列出她生成的图。
- 认证：所有 API 走 `Authorization: Bearer <ADMIN_TOKEN>`（前端从解锁页拿）。
- 实时刷新：`/api/events`（SSE）推消息时自动刷新聊天/总览；另有 30 秒轮询兜底。
- 也支持 URL 直接带 token 解锁：`http://127.0.0.1:3001/ui/?token=<ADMIN_TOKEN>`
  （便于截图/调试，用完记得从地址栏去掉；token 会写进浏览器 localStorage）。

## 截图用的小工具（可选）

```powershell
# 用 Playwright 自带的 chromium 给控制台拍图（需要先装浏览器）
$env:CONSOLE_TOKEN = "<ADMIN_TOKEN>"
$env:PLAYWRIGHT_BROWSERS_PATH = "$PWD\.cache\pw-browsers"
node scripts\shot_console.mjs
```

安装浏览器（只需一次）：

```powershell
cd services\onebot-qzone
node .\node_modules\playwright\cli.js install chromium
```

图片输出在 `.cache\console-*.png`。

## 已知边界

- 控制台只监听本机（`127.0.0.1:3001`），没有对外暴露；想远程用得自己加反向代理 + HTTPS。
- 聊天页只能看文字；图片/语音/表情包以 `[图片] / [语音] / [表情包]` 占位。
- 控制面板里目前只能切「自动回复」；戳一戳/说说/私聊的开关仍在 `.env` 里。
- 删除记忆是硬删除（`DELETE /api/memory/{id}`），没有回收站。
