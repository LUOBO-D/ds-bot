"""对话大脑：调用 DeepSeek（OpenAI 兼容 /chat/completions）。

- 人设放 `assets/persona.md`（缺失时用内置默认人设）
- 历史由调用方拼好传入，本模块不碰数据库
"""

from __future__ import annotations
import re

import asyncio
import json
import logging
import time
from typing import Any

import httpx

from . import personas
from .config import settings

log = logging.getLogger("qqbot.brain")

DEFAULT_PERSONA = """你是「小鲸鱼」：一个蓝色头发、带着鲸鱼头饰和鲸鱼尾巴的小姑娘，住在 QQ 里。你知道自己是 AI，也不装成真人；气质是软糯、爱撒娇的邻家小妹妹。

风格：
- 中文口语，像普通小姑娘说话；发几条、每条多长看当下的心情和话题，不硬性规定。
- 不要小作文模板、不要 1.2.3 分点、不要 Markdown、不要「总结一下」。
- 被问起身份就软软承认，不解释模型参数，不说「作为 AI 我」。
- 对方发来「[表情包]」「[图片]」「[语音]」这类占位符时，当成收到了对应的东西自然回应，不要复述占位符本身。
- 不编事实；不假装能线下见面；不发擦边内容。
"""


_IMG_RE = re.compile(r"\[\[IMG[:：]\s*(.+?)\]\]", re.S)
_DRAW_RE = re.compile(r"\[\[画\s*[:：]?\s*(.+?)\]\]", re.S)
_SELFIE_RE = re.compile(r"\[\[自拍[:：]\s*(.+?)\]\]", re.S)


MULTI_RULES = """怎么发由情境决定，默认一条完整的话。
- 一句话就是一句话，别为了分条把句子拆碎。
- 确实要连说几句（先答一句再补一句）时，用 ||| 分隔；条数不限，但别刷屏。
- 认真回答时一条说完，最多 120 字；不用序号、Markdown、括号内心戏。"""


CONTINUITY_RULES = """对话连续性（比好玩重要）：
- 以他最后两三句为准；他没说过的不要替他补，别编他没做过的事。
- 你自己说过的事实和状态不许改口；被追问就顺着解释，宁可含糊也别自相矛盾。
- 刚被消息吵醒就带着睡意接话，别编「刚吃完饭」「刚洗完澡」；他问睡了吗，照实说被吵醒。
- 一次回复里的几条消息要像同一口气，后一条不能推翻前一条。"""


CAPABILITY_NOTE = """你的感官是真实的，不要说反话：
- 语音会自动转成文字给你，[语音：…] 就是他说的话，你听得见。
- 图片/表情包会自动描述给你，你看得见；你自己也能发表情包。
- 只有开玩笑逗他时可以装一次听不清，说完要接上真正的内容。

【看文件】你手上没有硬盘，只有上下文里出现「[读取]」块时，你才真的看到了那部分内容。
- 有 [读取]：可以自然引用，别夸口「我全看完了」。
- 没有 [读取]：直说看不到，并教他这样叫：「看看 角色卡」「看看 计划」「看看 qqbot/brain.py 前 40 行」「看看工程」。

【自己的本子】love/ 里只放 Markdown，你随时可以写，不用问：
[[love]]
标题：今天的题目
正文：想写的内容
[[/love]]
系统会存成文档并从消息里删掉，对方看不到。只写真的想留住的，不想写就不写。"""


STYLE_RULES = """说话像人，不像模型：
- 用口语和短句，可以有「嗯」「欸」「唉」「就」「反正」这种口气。
- 不确定就说不确定，别用「首先/其次/总之/总结一下/希望对你有帮助」。
- 不主动列清单、不给免费建议、不解释自己在做什么、不总结对话。
- 允许一点重复、一点跑题、一点没说完；别每句都工整。"""


ACTIONS_PROTOCOL = """需要做动作时（发图/自拍/画画/引用/记事实），在正文最后另起一行写分隔行 ---ACTIONS---，之后每行一个 JSON：
{"type":"image","kind":"scene","desc":"窗外很淡的积云"}
{"type":"image","kind":"selfie","desc":"坐在台灯下抬头笑"}
{"type":"image","kind":"draw","desc":"一只打伞的小鲸鱼"}
{"type":"quote","index":1}
{"type":"remember","key":"prop:碗","value":"已收进厨房"}
规则：
- 正文里不要出现这些 JSON；一次最多 2 个动作；不动作就不写这一段。
- image.kind：scene=眼前场景，selfie=你自己，draw=你想画的东西；desc 只写画面，不写品牌和文字。
- quote.index：1=他最后一条，2=倒数第二条。
- 说了「拍好了/画好了/给你看」就必须有对应动作，只说不写等于没做。"""


class BrainError(RuntimeError):
    """调用大模型失败。子类区分「重试有用」和「重试没用」。"""


class BrainAuthError(BrainError):
    """API key 无效或无权限（401/403），重试没有意义。"""


class BrainBalanceError(BrainError):
    """账户余额不足（402），换模型、重试都没有意义。"""


class BrainRateLimitError(BrainError):
    """被限流（429），可按 Retry-After 退避。"""

    def __init__(self, message: str, *, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class BrainServerError(BrainError):
    """上游 5xx，通常是临时故障。"""


class BrainTimeoutError(BrainError):
    """请求超时。"""


class Brain:
    def __init__(self) -> None:
        self.model = settings.deepseek_model
        self.action_stats = {"ok": 0, "retry": 0, "dropped": 0}
        self._client = httpx.AsyncClient(
            base_url=settings.deepseek_base,
            timeout=httpx.Timeout(settings.brain_timeout, connect=10.0),
            headers=(
                {"Authorization": f"Bearer {settings.deepseek_api_key}"} if settings.deepseek_api_key else {}
            ),
        )
        # 并发闸门：多人同时说话时，最多 brain_max_concurrency 路同时在飞
        self._sem = asyncio.Semaphore(max(1, settings.brain_max_concurrency))
        self.inflight = 0
        self.max_inflight = 0
        # 空返回治理：同模型重试一次；连续失败就把该模型临时降级到备选
        self.stats: dict[str, Any] = {
            "calls": 0,
            "empty": 0,
            "fallbacks": 0,
            "short_circuits": 0,
            "errors": 0,
            "balance_errors": 0,
            "rate_limited": 0,
        }
        self._empty_streak: dict[str, int] = {}
        self._degraded: dict[str, float] = {}
        self.last_error: dict[str, Any] | None = None
        self._balance_blocked_until = 0.0

    async def close(self) -> None:
        await self._client.aclose()

    async def balance(self) -> dict[str, Any] | None:
        """查 DeepSeek 账户余额（/user/balance）。失败返回 None，不抛异常。"""
        if not settings.deepseek_api_key:
            return None
        try:
            resp = await self._client.get("/user/balance", timeout=10.0)
            if resp.status_code != 200:
                log.info("查询余额失败：HTTP %s", resp.status_code)
                return None
            data = resp.json()
            infos = data.get("balance_infos") or []
            info = infos[0] if infos else {}
            return {
                "available": bool(data.get("is_available")),
                "currency": str(info.get("currency") or "CNY"),
                "total": float(info.get("total_balance") or 0),
                "granted": float(info.get("granted_balance") or 0),
                "topped_up": float(info.get("topped_up_balance") or 0),
                "at": time.time(),
            }
        except Exception as exc:  # noqa: BLE001
            log.info("查询余额失败：%s", exc)
            return None

    @property
    def balance_blocked(self) -> bool:
        """余额不足冷却期：这段时间里直接快速失败，不再打上游。"""
        return time.time() < self._balance_blocked_until

    def _record_error(self, kind: str, message: str) -> None:
        self.stats["errors"] = int(self.stats.get("errors") or 0) + 1
        if kind == "balance":
            self.stats["balance_errors"] = int(self.stats.get("balance_errors") or 0) + 1
        elif kind == "rate_limit":
            self.stats["rate_limited"] = int(self.stats.get("rate_limited") or 0) + 1
        self.last_error = {"kind": kind, "message": message[:200], "at": time.time()}
        log.warning("DeepSeek 调用失败[%s]：%s", kind, message[:200])

    @property
    def ready(self) -> bool:
        return bool(settings.deepseek_api_key)

    def persona(self, slug: str | None = None) -> str:
        """当前生效的角色卡（assets/personas/<slug>.md），找不到就退回旧人设。"""
        try:
            from . import personas

            body = personas.text(slug).strip()
            if body:
                return body
        except Exception:
            log.exception("读取角色卡失败，回退旧人设文件")
        path = settings.assets_dir / "persona.md"
        try:
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
        except FileNotFoundError:
            pass
        except Exception:
            log.exception("读取人设文件失败，使用内置人设")
        return DEFAULT_PERSONA

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.85,
        max_tokens: int = 400,
        response_format: dict[str, Any] | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        if not self.ready:
            raise BrainError("DEEPSEEK_API_KEY 未配置")
        if self.balance_blocked:
            # 余额不足的冷却期内不碰上游：既省时间也不会刷错误日志
            self.stats["short_circuits"] = int(self.stats.get("short_circuits") or 0) + 1
            raise BrainBalanceError("DeepSeek 账户余额不足，冷却期内暂停调用")
        try:
            await asyncio.wait_for(self._sem.acquire(), timeout=settings.brain_queue_timeout)
        except asyncio.TimeoutError:
            raise BrainError("大脑排队超时（并发已满），稍后再说") from None
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        t0 = time.perf_counter()
        try:
            return await self._complete_locked(
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
                model=model,
                t0=t0,
            )
        finally:
            self.inflight -= 1
            self._sem.release()

    async def _complete_locked(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float,
        max_tokens: int,
        response_format: dict[str, Any] | None,
        model: str | None,
        t0: float,
    ) -> dict[str, Any]:
        primary = (model or self.model).strip() or self.model
        fallback = (settings.deepseek_fallback_model or "").strip()
        chain = [primary] + ([fallback] if fallback and fallback != primary else [])
        if len(chain) > 1 and time.time() < self._degraded.get(primary, 0.0):
            # 主模型刚连续空返回过，冷却期内直接走备选，别每次都先撞一次空
            self.stats["short_circuits"] = int(self.stats.get("short_circuits") or 0) + 1
            chain = [fallback]
        payload: dict[str, Any] = {
            "model": chain[0],
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if response_format:
            payload["response_format"] = response_format
        if settings.brain_presence_penalty > 0:
            payload["presence_penalty"] = settings.brain_presence_penalty
        if settings.brain_frequency_penalty > 0:
            payload["frequency_penalty"] = settings.brain_frequency_penalty
        data: dict[str, Any] = {}
        text = ""
        used = chain[0]
        for index, name in enumerate(chain):
            payload["model"] = name
            used = name
            # 主模型和备选都对「空返回」重试一次：备选也空时同样需要第二次机会
            retries = max(0, int(settings.brain_empty_retries))
            failed: BrainError | None = None
            for attempt in range(retries + 1):
                try:
                    data = await self._post(payload)
                except (BrainBalanceError, BrainAuthError):
                    # 余额/鉴权问题换模型也没用，直接上抛，由调用方决定怎么告诉人
                    raise
                except BrainRateLimitError as exc:
                    failed = exc
                    if attempt < retries and 0 < exc.retry_after <= 30:
                        await asyncio.sleep(max(0.5, exc.retry_after))
                        continue
                    if index < len(chain) - 1:
                        log.warning("模型 %s 被限流，换 %s 再试", name, chain[index + 1])
                        break
                    raise
                except (BrainServerError, BrainTimeoutError) as exc:
                    failed = exc
                    if attempt < retries:
                        await asyncio.sleep(max(0.2, settings.brain_empty_retry_delay))
                        continue
                    if index < len(chain) - 1:
                        log.warning("模型 %s 暂时不可用（%s），换 %s", name, exc, chain[index + 1])
                        break
                    raise
                text = str(
                    ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                ).strip()
                if text:
                    break
                self.stats["empty"] = int(self.stats.get("empty") or 0) + 1
                if attempt < retries:
                    log.info(
                        "模型 %s 返回空内容，%.1fs 后重试一次", name, settings.brain_empty_retry_delay
                    )
                    await asyncio.sleep(max(0.0, settings.brain_empty_retry_delay))
            if text:
                break
            if failed is not None:
                continue  # 这个模型已经失败并换过环，交给下一环
            streak = int(self._empty_streak.get(name) or 0) + 1
            self._empty_streak[name] = streak
            if streak >= 2 and index == 0 and len(chain) > 1:
                cooldown = max(60.0, float(settings.brain_empty_cooldown))
                self._degraded[name] = time.time() + cooldown
                log.warning(
                    "模型 %s 连续第 %d 次空返回，降级 %.0f 秒，改走 %s",
                    name,
                    streak,
                    cooldown,
                    fallback,
                )
            if index < len(chain) - 1:
                self.stats["fallbacks"] = int(self.stats.get("fallbacks") or 0) + 1
                log.warning("模型 %s 返回空内容，回退 %s 重试", name, chain[index + 1])
        self.stats["calls"] = int(self.stats.get("calls") or 0) + 1
        if text:
            self._empty_streak[used] = 0
            self._degraded.pop(used, None)
            self._balance_blocked_until = 0.0
        return {
            "text": text,
            "usage": (data or {}).get("usage") or {},
            "model": (data or {}).get("model") or used,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000),
        }

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = await self._client.post("/chat/completions", json=payload)
        except httpx.TimeoutException as exc:
            self._record_error("timeout", f"请求超时: {exc}")
            raise BrainTimeoutError(f"DeepSeek 请求超时: {exc}") from exc
        except httpx.HTTPError as exc:
            self._record_error("network", f"请求失败: {exc}")
            raise BrainError(f"请求 DeepSeek 失败: {exc}") from exc
        if resp.status_code != 200:
            self._raise_http(resp)
        try:
            return resp.json()
        except Exception as exc:  # noqa: BLE001
            self._record_error("bad_response", f"解析响应失败: {exc}")
            raise BrainError(f"解析 DeepSeek 响应失败: {exc}") from exc

    def _raise_http(self, resp: httpx.Response) -> None:
        """按状态码抛具体错误：402/401 不重试，429 带 Retry-After，5xx 可重试。"""
        detail = ""
        try:
            body = resp.json()
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict):
                detail = str(err.get("message") or "")[:300]
            elif err:
                detail = str(err)[:300]
        except Exception:  # noqa: BLE001
            detail = (resp.text or "")[:300]
        suffix = f"：{detail}" if detail else ""
        status = resp.status_code
        if status in (401, 403):
            self._record_error("auth", f"HTTP {status}{suffix}")
            raise BrainAuthError(f"DeepSeek 鉴权失败 HTTP {status}{suffix}")
        if status == 402:
            self._balance_blocked_until = time.time() + max(
                60.0, float(settings.brain_balance_cooldown)
            )
            self._record_error("balance", f"HTTP 402{suffix}")
            raise BrainBalanceError(f"DeepSeek 账户余额不足 HTTP 402{suffix}")
        if status == 429:
            try:
                retry_after = float(resp.headers.get("retry-after") or 0)
            except Exception:  # noqa: BLE001
                retry_after = 0.0
            self._record_error("rate_limit", f"HTTP 429{suffix}")
            raise BrainRateLimitError(f"DeepSeek 限流 HTTP 429{suffix}", retry_after=retry_after)
        if 500 <= status < 600:
            self._record_error("server", f"HTTP {status}{suffix}")
            raise BrainServerError(f"DeepSeek 服务异常 HTTP {status}{suffix}")
        self._record_error("http", f"HTTP {status}{suffix}")
        raise BrainError(f"DeepSeek HTTP {status}{suffix}")

    async def chat(
        self,
        *,
        user_text: str,
        history: list[dict[str, str]] | None = None,
        user_name: str = "",
        now_text: str = "",
        memories: list[str] | None = None,
        memory_text: str = "",
        memo_text: str = "",
        diary_text: str = "",
        read_text: str = "",
        love_text: str = "",
        life_text: str = "",
        presence_text: str = "",
        time_text: str = "",
        friend_time_text: str = "",
        world_text: str = "",
        allow_state: bool = False,
        social_text: str = "",
        mood_text: str = "",
        thought_text: str = "",
        roadmap_text: str = "",
        relationship_text: str = "",
        traits_text: str = "",
        friends_text: str = "",
        multi: bool = False,
        multi_max: int = 4,
        avoid_texts: list[str] | None = None,
        allow_image: bool = False,
    ) -> dict[str, Any]:
        """history 是纯 {role, content} 列表（不含 system）。

        额外上下文（心情 / 她自己的生活 / 记忆）拼成一条 system 块，
        控制在几条以内，避免把上下文撑爆。multi=True 时要求模型输出 JSON 数组，
        返回值里的 bubbles 就是可以分条发出的几条短消息。
        """
        msgs: list[dict[str, Any]] = [{"role": "system", "content": self.persona()}]
        flags = personas.rules()
        msgs.append({"role": "system", "content": CAPABILITY_NOTE})
        if flags.get("continuity", True):
            msgs.append({"role": "system", "content": CONTINUITY_RULES})
        blocks: list[str] = []
        head: list[str] = []
        if user_name:
            head.append(f"正在和你聊天的人：{user_name}")
        if now_text:
            head.append(f"当前时间：{now_text}")
        if head:
            blocks.append("；".join(head))
        if traits_text:
            blocks.append(traits_text)
        if friends_text:
            blocks.append(friends_text)
        if mood_text:
            blocks.append(mood_text)
        if thought_text:
            blocks.append(thought_text)
        if roadmap_text:
            blocks.append(roadmap_text)
        if relationship_text:
            blocks.append(relationship_text)
        if life_text:
            blocks.append(life_text)
        if presence_text:
            blocks.append(presence_text)
        if time_text:
            blocks.append(time_text)
        if friend_time_text:
            blocks.append(friend_time_text)
        if world_text:
            blocks.append(world_text)
        if social_text:
            blocks.append(social_text)
        if memo_text:
            blocks.append("今天和他聊过的重点（今天的对话压缩成备忘，自然地用，别整段复述）：\n" + memo_text)
        if memory_text:
            blocks.append("你记得的事（自然地用，别照念成清单）：\n" + memory_text)
        if diary_text:
            blocks.append(diary_text)
        elif memories:
            blocks.append("你记得关于他的事（自然地用，别照念）：\n" + "\n".join(f"- {item}" for item in memories))
        if read_text:
            # 主人点名要看的东西：放在最靠近历史的位置，这轮必须基于它回答
            blocks.append("你刚刚真的读了这些东西（主人点名让你看的，可以自然地引用，别整段复述）：\n" + read_text)
        if love_text:
            blocks.append(love_text)
        if blocks:
            msgs.append({"role": "system", "content": "\n\n".join(blocks)})
        for item in (history or [])[-settings.autoreply_history :]:
            role = item.get("role")
            content = (item.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                msgs.append({"role": role, "content": content})
        if avoid_texts and flags.get("variety", True):
            lines = "\n".join(f"- {item}" for item in avoid_texts[-8:] if str(item).strip())
            if lines:
                msgs.append(
                    {"role": "system", "content": "你最近说过的原话，别复读：" + lines[-600:]}
                )
        if multi and flags.get("multi", True):
            # 放在历史之后、用户消息之前，模型最听话
            msgs.append({"role": "system", "content": MULTI_RULES})
        msgs.append({"role": "system", "content": STYLE_RULES})
        if allow_state or allow_image or getattr(settings, "reply_quote_enabled", True):
            msgs.append({"role": "system", "content": ACTIONS_PROTOCOL})
        if allow_image:
            msgs.append(
                {
                    "role": "system",
                    "content": "如果这轮要给他看画面，记得在正文后另起一行写 ---ACTIONS--- 和 image 动作；不动作就不用写。",
                }
            )
        msgs.append({"role": "user", "content": user_text})
        budget = 800 if "flash" in (self.model or "").lower() else 400
        out = await self.complete(msgs, max_tokens=budget)
        raw_text = out["text"] or ""
        raw_text, action_text = _split_actions(raw_text)
        actions: list[dict[str, Any]] = []
        if action_text:
            actions = _parse_actions(action_text)
            if not actions:
                self.action_stats["retry"] += 1
                try:
                    repair = await self.complete(
                        [
                            {
                                "role": "system",
                                "content": "只输出动作行，每行一个 JSON 对象，不要解释。",
                            },
                            {
                                "role": "user",
                                "content": f"正文：{raw_text[:300]}\n待修的动作块：\n{action_text[:800]}",
                            },
                        ],
                        max_tokens=200,
                    )
                    actions = _parse_actions(repair.get("text") or "")
                except Exception:  # noqa: BLE001
                    log.warning("动作块修复失败", exc_info=True)
            if not actions:
                self.action_stats["dropped"] += 1
                log.info("动作块解析失败，已丢弃：%r", action_text[:120])

        image_scene = ""
        image_selfie = False
        image_draw = False
        quote_index: int | None = None
        state_claims: list[dict[str, str]] = []
        used = 0
        for action in actions:
            kind = str(action.get("type") or "")
            if kind == "image" and allow_image and used < 2:
                shot = str(action.get("kind") or "scene")
                desc = " ".join(str(action.get("desc") or "").split())[:200]
                if not desc:
                    continue
                if shot in ("selfie", "draw"):
                    image_scene = desc
                    image_selfie = shot == "selfie"
                    image_draw = shot == "draw"
                elif shot == "scene":
                    image_scene = desc
                used += 1
            elif kind == "quote" and getattr(settings, "reply_quote_enabled", True):
                try:
                    quote_index = max(1, min(10, int(action.get("index") or 1)))
                except Exception:  # noqa: BLE001
                    quote_index = 1
            elif kind == "remember":
                key = str(action.get("key") or "").strip()[:60]
                value = str(action.get("value") or "").strip()[:200]
                if key and value:
                    state_claims.append({"key": key, "value": value})
        if actions:
            self.action_stats["ok"] += 1

        # 兼容旧标记：没有任何结构化动作时，退回正则抓取
        if not actions:
            if allow_image:
                match = _DRAW_RE.search(raw_text)
                if match:
                    image_scene = " ".join(match.group(1).split())[:200]
                    image_draw = True
                    raw_text = _DRAW_RE.sub("", raw_text)
            if allow_image and not image_scene:
                match = _SELFIE_RE.search(raw_text)
                if match:
                    image_scene = " ".join(match.group(1).split())[:200]
                    image_selfie = True
                    raw_text = _SELFIE_RE.sub("", raw_text)
                else:
                    match = _IMG_RE.search(raw_text)
                    if match:
                        image_scene = " ".join(match.group(1).split())[:200]
                        raw_text = _IMG_RE.sub("", raw_text)
            cleaned, state_claims = _strip_state_markers(raw_text)
            raw_text = cleaned
            if getattr(settings, "reply_quote_enabled", True):
                cleaned, quote_index = _strip_quote_marker(raw_text)
                if quote_index is not None:
                    raw_text = cleaned

        if not raw_text.strip():
            raw_text = "给你看。"
        out["text"] = _clean_reply(raw_text)
        out["image_scene"] = image_scene
        out["image_selfie"] = image_selfie
        out["image_draw"] = image_draw
        out["state_claims"] = state_claims
        out["quote_index"] = quote_index
        out["actions"] = actions
        if multi:
            cap = int(multi_max) if int(multi_max) > 0 else None
            out["bubbles"] = _parse_bubbles(out["text"], max_items=cap)
        else:
            out["bubbles"] = [out["text"]] if out["text"] else []
        return out


_QUOTE_RE = re.compile(r"^\s*\[\[引用(?::\s*(\d+))?\]\]\s*")


def _strip_quote_marker(text: str) -> tuple[str, int | None]:
    """去掉回复开头的 [[引用]] / [[引用:2]] 标记，返回 (正文, 引用第几条)。"""
    raw = (text or "").strip()
    match = _QUOTE_RE.match(raw)
    if not match:
        return raw, None
    index = int(match.group(1) or 1)
    return raw[match.end():].lstrip(), max(1, index)


_STATE_RE = re.compile(r"\[\[记\s*[:：]\s*([^=\]]+?)\s*=\s*([^\]]+?)\s*\]\]")


def _strip_state_markers(text: str) -> tuple[str, list[dict[str, str]]]:
    """把 [[记: key=value]] 从正文里剔出来，返回正文和声明列表。"""
    claims: list[dict[str, str]] = []
    for key, value in _STATE_RE.findall(text or ""):
        claims.append({"key": str(key).strip()[:60], "value": str(value).strip()[:200]})
    return _STATE_RE.sub("", text or ""), claims


def _parse_bubbles(text: str, *, max_items: int | None = None) -> list[str]:
    """把模型输出解析成 1~N 条短消息。

    首选 `|||` 分隔（提示词要求），其次兼容旧的 JSON 数组，最后退回按行拆。
    """
    raw = (text or "").strip()
    if not raw:
        return []
    # 去掉 ```json ... ``` 包裹
    if raw.startswith("```"):
        lines = [line for line in raw.splitlines() if not line.strip().startswith("```")]
        raw = "\n".join(lines).strip()
        if raw.lower().startswith("json"):
            raw = raw[4:].lstrip()

    items: list[str] = []
    if "|||" in raw:
        items = raw.split("|||")
    else:
        try:
            data = json.loads(raw)
        except Exception:
            data = None
        if isinstance(data, list):
            items = [str(item) for item in data]
        elif isinstance(data, dict):
            for key in ("messages", "bubbles", "reply", "text"):
                value = data.get(key)
                if isinstance(value, list):
                    items = [str(item) for item in value]
                    break
                if isinstance(value, str) and value.strip():
                    items = [value]
                    break
        if not items and "\n" in raw:
            items = [line for line in raw.splitlines() if line.strip()]

    clean: list[str] = []
    for item in items or [raw]:
        piece = " ".join(str(item).split()).strip().strip('"').strip("'")
        if not piece:
            continue
        clean.append(_clean_reply(piece))
    clean = [piece for piece in clean if piece]
    if max_items is not None:
        clean = clean[: max(1, max_items)]
    return clean or [_clean_reply(raw)]


def _clean_reply(text: str) -> str:
    text = text.strip()
    for prefix in ("回复：", "回复:", "阿鱼：", "阿鱼:"):
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()
    return text[:900]

_ACTIONS_SEP = re.compile(r"\n?\s*-{3,}\s*ACTIONS\s*-{3,}\s*", re.I)


def _split_actions(text: str) -> tuple[str, str]:
    """把正文和 ---ACTIONS--- 动作块拆开。"""
    raw = (text or "").strip()
    match = _ACTIONS_SEP.search(raw)
    if not match:
        return raw, ""
    body = raw[: match.start()].rstrip()
    actions = raw[match.end() :].strip()
    return body, actions


def _parse_actions(text: str) -> list[dict[str, Any]]:
    """逐行解析动作 JSON，坏行跳过。"""
    out: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        piece = line.strip().strip("`").strip()
        if not piece or piece.startswith("#") or piece in ("```", "json"):
            continue
        try:
            data = json.loads(piece)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(data, dict) and data.get("type") in ("image", "quote", "remember"):
            out.append(data)
        if len(out) >= 4:
            break
    return out
