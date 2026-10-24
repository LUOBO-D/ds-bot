"""实时自动回复。

流程：NapCat 反向 WS 事件 → `_consume_events` 落库并广播 → 本模块收到的私聊消息
→ 合并 1.2s 内连发的几句 → 带历史上下文调大脑 → 直接回复。

只在 `AUTO_REPLY_ALLOWLIST` 里的 QQ 号会触发（默认空 = 不自动回，需在 .env 配置）。
"""

from __future__ import annotations

import asyncio
import difflib
import logging
import random
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import personas
from .brain import CONTINUITY_RULES, Brain, BrainError
from . import friends
from .config import settings
from .onebot import OneBotClient
from .love import LoveNotes, extract_note
from .context_budget import monitor as monitor_context
from .reader import RepoReader
from .roadmap import Roadmap
from .store import Store
from .tools import Actions

log = logging.getLogger("qqbot.autoreply")

MEMORY_RE = re.compile(r"(?:记住|记一下|记着|别忘)[了：:，,\s]*(.{2,200})")


EMOTION_HINTS = {
    "<|HAPPY|>": "他这条语音的语气听着挺开心",
    "<|SAD|>": "他这条语音的语气有点低落",
    "<|ANGRY|>": "他这条语音的语气有点冲/急",
    "<|NEUTRAL|>": "",
    "<|FEARFUL|>": "他这条语音的语气有点慌",
    "<|DISGUSTED|>": "他这条语音的语气有点不耐烦",
    "<|SURPRISED|>": "他这条语音的语气有点惊讶",
}


def _emotion_hint(meta: dict[str, Any]) -> str:
    """把 SenseVoice 的情绪 token 变成一句给大脑的旁白（没有就不加）。"""
    token = str(meta.get("emotion") or "")
    hint = EMOTION_HINTS.get(token, "")
    return f"（{hint}）" if hint else ""


def _too_similar(bubbles: list[str], avoid: list[str], *, threshold: float = 0.8) -> bool:
    """这一版回复是不是和她说过的某句几乎一样（复读检测）。"""
    if not bubbles or not avoid:
        return False
    newest = "".join(bubbles)
    if len(newest) < 4:
        return False
    for old in avoid:
        old = (old or "").strip()
        if len(old) < 4:
            continue
        if difflib.SequenceMatcher(None, newest, old).ratio() >= threshold:
            return True
        for bubble in bubbles:
            if len(bubble) >= 4 and difflib.SequenceMatcher(None, bubble, old).ratio() >= threshold:
                return True
    return False


def segment_text(seg: dict[str, Any]) -> str:
    """把一个 OneBot 消息段转成给大脑看的占位文本。"""
    if not isinstance(seg, dict):
        return str(seg)
    kind = seg.get("type") or ""
    data = seg.get("data") or {}
    if kind == "text":
        return str(data.get("text") or "")
    if kind == "at":
        qq = data.get("qq")
        return " @全体成员 " if qq == "all" else f" @{qq} "
    if kind == "image":
        return "[表情包]" if str(data.get("sub_type")) == "1" else "[图片]"
    if kind == "mface":
        return "[表情包]"
    if kind == "face":
        from .vision import FACE_NAMES

        name = FACE_NAMES.get(int(data.get("id") or 0))
        return f"[小黄脸：{name}]" if name else "[小黄脸]"
    if kind == "record":
        return "[语音]"
    if kind == "video":
        return "[视频]"
    if kind == "file":
        return "[文件]"
    if kind == "json":
        return "[卡片]"
    if kind == "forward":
        return "[聊天记录]"
    if kind == "poke":
        return "[戳一戳]"
    if kind == "dice":
        return "[骰子]"
    if kind == "rps":
        return "[猜拳]"
    if kind == "reply":
        return ""
    return f"[{kind}]"


_COMMAND_PREFIXES = ("切换角色", "角色列表", "当前角色", "切回", "换回")
# 主人专属：一句话让她当场翻一遍工程（只读，结果直接发回这个会话）
_SELF_REVIEW_PREFIXES = (
    "看看工程",
    "看下工程",
    "看看代码",
    "查查工程",
    "工程复盘",
    "翻翻工程",
    "/review",
    "/工程",
)


def _is_self_review_command(text: str) -> bool:
    t = (text or "").strip().lower()
    return any(t.startswith(key) for key in _SELF_REVIEW_PREFIXES)


# 说「看到了」的措辞；命中且当轮没有 [读取] 块就记一笔
_CLAIM_WORDS = (
    "看到了",
    "我看了",
    "瞄了一眼",
    "瞄了眼",
    "看过了",
    "我看见了",
    "看清了",
    "能看到",
    "能看见",
)
# 带这些否定的句子不算声称
_CLAIM_DENY_WORDS = (
    "看不到",
    "没看到",
    "看不见",
    "看不清",
    "没看清",
    "不能看",
    "没法看",
    "你看到了",
    "看到了吗",
    "看到没",
)


def _looks_like_command(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > 40:
        return False
    return any(t.startswith(key) for key in (*_COMMAND_PREFIXES, *_SELF_REVIEW_PREFIXES))


def message_text(event: dict[str, Any]) -> str:
    segments = event.get("message")
    if isinstance(segments, list):
        text = "".join(segment_text(seg) for seg in segments)
    else:
        text = str(event.get("raw_message") or "")
    return " ".join(text.split()).strip()


class AutoReply:
    # 他说「画一个/画张/帮我画」这类话，就直接走画图分支（不指望模型写标记）
    _DRAW_WORDS = (
        "画一", "画个", "画张", "画一下", "帮我画", "给我画", "画幅",
        "涂鸦", "简笔画", "手绘", "画只", "画条", "画朵", "画把",
    )
    # 她嘴上说「画好了」但没给标记时，按原话补一张
    _DRAW_CLAIM_RE = re.compile(r"(画好|画完|画了|画张|画个|画给你|画一下|涂鸦|简笔画|手绘)")

    @classmethod
    def _wants_draw(cls, text: str) -> bool:
        return any(word in (text or "") for word in cls._DRAW_WORDS)

    def __init__(
        self,
        ob: OneBotClient,
        store: Store,
        actions: Actions,
        brain: Brain,
        memory: Any | None = None,
        mood: Any | None = None,
        life: Any | None = None,
        proactive: Any | None = None,
        vision: Any | None = None,
        social: Any | None = None,
        asr: Any | None = None,
        stickers: Any | None = None,
        personality: Any | None = None,
        presence: Any | None = None,
        imagegen: Any | None = None,
        friend_profile: Any | None = None,
        world: Any | None = None,
        relationships: Any | None = None,
        self_review: Any | None = None,
        availability: Any | None = None,
        love: LoveNotes | None = None,
        thoughts: Any | None = None,
    ) -> None:
        self.ob = ob
        self.store = store
        self.actions = actions
        self.brain = brain
        self.memory = memory
        self.mood = mood
        self.relationships = relationships
        self.self_review = self_review
        self.availability = availability
        self.love = love
        self.thoughts = thoughts
        self._last_context_report: dict[str, Any] = {}
        self.reader = RepoReader()
        self.roadmap = Roadmap()
        self.personality = personality
        self.presence = presence
        self.friend_profile = friend_profile
        self.world = world
        self.life = life
        self.proactive = proactive
        self.vision = vision
        self.social = social
        self.asr = asr
        self.stickers = stickers
        self.imagegen = imagegen
        self.rng = random.Random()
        self.enabled = settings.autoreply_enabled
        raw = [str(item).strip() for item in settings.autoreply_allowlist]
        self.allowlist = {int(uid) for uid in raw if uid.isdigit()}
        self.allowlist_all_friends = any(item.lower() in ("*", "all", "friends") for item in raw)
        self._friends: set[int] = set()
        self._friends_at = 0.0
        self._friends_block = ""
        self._friends_block_at = 0.0
        self._pending: dict[int, dict[str, Any]] = {}
        self._seen: list[int] = []
        self._queue: asyncio.Queue[dict[str, Any]] | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self._locks: dict[int, asyncio.Lock] = {}
        self._reflect_tasks: set[asyncio.Task[Any]] = set()
        self.stats: dict[str, Any] = {
            "received": 0,
            "replied": 0,
            "skipped": 0,
            "errors": 0,
            "last_reply_at": None,
            "last_error": None,
            "last_latency_ms": None,
            "reads": 0,
            "claims_without_read": 0,
        }

    # ------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if not self.brain.ready:
            log.warning("未配置 DEEPSEEK_API_KEY，自动回复不可用")
        self._queue = asyncio.Queue(maxsize=500)
        from . import main  # 延迟导入避免循环

        main.subscribers.add(self._queue)
        self._tasks = [
            asyncio.create_task(self._listen(), name="autoreply-listen"),
            asyncio.create_task(self._debounce_loop(), name="autoreply-debounce"),
        ]
        scope = "所有好友" if self.allowlist_all_friends else sorted(self.allowlist)
        log.info("自动回复已启用 allowlist=%s gap=%.1fs model=%s", scope, settings.autoreply_gap, self.brain.model)

    async def stop(self) -> None:
        if self._queue is not None:
            from . import main

            main.subscribers.discard(self._queue)
        pending, self._reflect_tasks = list(self._reflect_tasks), set()
        for task in pending:
            task.cancel()
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        for task in tasks + pending:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    # ------------------------------------------------------------ 事件入口
    async def _listen(self) -> None:
        assert self._queue is not None
        while True:
            event = await self._queue.get()
            try:
                await self._on_event(event)
            except Exception:
                log.exception("autoreply 处理事件失败")

    async def _allowed(self, uid: int) -> bool:
        if uid in self.allowlist:
            return True
        if not self.allowlist_all_friends:
            return False
        return uid in await self._friend_ids()

    async def _friend_ids(self) -> set[int]:
        now = time.time()
        if self._friends and now - self._friends_at < 600:
            return self._friends
        try:
            data = await self.ob.get_friend_list()
        except Exception:
            log.exception("拉好友列表失败，沿用上次缓存")
            return self._friends
        ids: set[int] = set()
        for row in data if isinstance(data, list) else []:
            if not isinstance(row, dict):
                continue
            try:
                value = int(row.get("user_id") or row.get("uin") or 0)
            except (TypeError, ValueError):
                continue
            if value:
                ids.add(value)
        self._friends = ids
        self._friends_at = now
        log.info("好友列表已刷新：%s 人", len(ids))
        return ids

    async def _on_event(self, event: dict[str, Any]) -> None:
        if not self.enabled:
            return
        if event.get("post_type") != "message":
            return
        if event.get("message_type") != "private":
            self.stats["skipped"] += 1
            return
        uid = int(event.get("user_id") or 0)
        if not uid or uid == self.ob.self_id:
            return
        if not await self._allowed(uid):
            self.stats["skipped"] += 1
            log.info("跳过自动回复：%s 不在允许范围", uid)
            return
        message_id = event.get("message_id")
        if message_id in self._seen:
            return
        self._seen.append(message_id)
        if len(self._seen) > 500:
            del self._seen[:250]

        segments = event.get("message") if isinstance(event.get("message"), list) else []
        has_media = any(
            isinstance(seg, dict)
            and seg.get("type") in ("image", "mface")
            and bool((seg.get("data") or {}).get("url"))
            for seg in segments
        )
        text = message_text(event)
        if not text and not has_media:
            return
        if text and _looks_like_command(text):
            self.stats["received"] += 1
            log.info("收到角色指令 user=%s text=%r", uid, text[:40])
            asyncio.create_task(self._handle_command(uid, text.strip()))
            return
        self.stats["received"] += 1
        nick = ((event.get("sender") or {}).get("nickname") or str(uid)).strip()
        slot = self._pending.setdefault(uid, {"parts": [], "last": 0.0, "name": nick, "busy": False})
        slot.setdefault("events", []).append(event)
        if text:
            slot["parts"].append(text)
        slot["name"] = nick
        slot["last"] = time.time()
        # 每次新消息都重置「思考时间」：2~3 秒内如果又来一条，就并进同一次回复
        think_min = min(settings.autoreply_think_min, settings.autoreply_think_max)
        think_max = max(settings.autoreply_think_min, settings.autoreply_think_max)
        slot["think_at"] = slot["last"] + self.rng.uniform(max(0.2, think_min), max(0.3, think_max))
        log.info("收到待回复消息 user=%s mid=%s text=%r", uid, message_id, text[:80])

    async def _handle_command(self, uid: int, text: str) -> None:
        """角色切换类指令：不经过大脑，直接回执（只影响这个好友）。"""
        try:
            personas.use(personas.active(uid))
            t = text.strip()
            if _is_self_review_command(t):
                await self._chat_self_review(uid)
                return
            if t.startswith("角色列表"):
                items = personas.listing(uid)
                lines = [
                    f"{index + 1}. {item['name']}" + ("（当前）" if item["active"] else "")
                    for index, item in enumerate(items)
                ]
                await self.actions.send_text(
                    "private", uid, "角色列表：\n" + "\n".join(lines) + "\n\n说「切换角色 名字」就能换。"
                )
                return
            if t.startswith("当前角色"):
                await self.actions.send_text("private", uid, f"现在是 {personas.name(personas.active(uid))}。")
                return
            if t.startswith("切回") or t.startswith("换回"):
                slug = personas.FALLBACK_PERSONA if personas.exists(personas.FALLBACK_PERSONA) else None
            else:
                for prefix in ("切换角色", "切到", "换成", "扮演", "变身"):
                    if t.startswith(prefix):
                        raw = t[len(prefix):].strip()
                        break
                else:
                    raw = t
                slug = personas.resolve(raw)
            if not slug:
                await self.actions.send_text("private", uid, "没找到这张角色卡，说「角色列表」看看有哪些。")
                return
            personas.set_active(slug, uid=uid)
            personas.use(slug)
            self.mood.reload()
            self.stats["switches"] = int(self.stats.get("switches") or 0) + 1
            self.stats["persona"] = slug
            log.info("切换角色 -> %s (user=%s)", slug, uid)
            await self.actions.send_text(
                "private", uid, f"换好了，现在是 {personas.name(slug)}。只对你生效，别人不受影响。"
            )
        except Exception:
            log.exception("角色指令执行失败")

    async def _chat_self_review(self, uid: int) -> None:
        """聊天里点名的即时复盘：只有主人能触发，跑完把结论发回私聊。"""
        if not settings.owner_uid or int(uid) != int(settings.owner_uid):
            await self.actions.send_text("private", uid, "这个只有主人能看。")
            return
        if self.self_review is None or not settings.self_review_enabled:
            await self.actions.send_text("private", uid, "自省模块没开，现在看不了。")
            return
        await self.actions.send_text("private", uid, "行，我去翻翻工程，几十秒，看完跟你说。")
        # 复盘要跑好几次模型，不能卡住回复队列
        asyncio.create_task(self._chat_self_review_run(uid), name=f"self-review-chat-{uid}")

    async def _chat_self_review_run(self, uid: int) -> None:
        day = ""
        try:
            day = self.store.get_kv("self_review_day") or ""
        except Exception:
            day = ""
        try:
            review = await self.self_review.run(notify=False)
        except Exception as exc:
            log.exception("聊天触发自省失败")
            await self.actions.send_text("private", uid, f"翻到一半出错了：{exc}")
            return
        if review.get("skipped"):
            await self.actions.send_text("private", uid, "上一轮复盘还没跑完，等它结束再说。")
            return
        if review.get("error"):
            await self.actions.send_text("private", uid, f"这次没翻完：{review['error']}")
            return
        text = self.self_review.format_message(review)
        try:
            await self.actions.send_text("private", uid, text)
            self.store.mark_self_review_delivered(int(review["id"]))
        except Exception:
            log.exception("聊天自省结果发送失败")
        # 手动触发只是「现在看一眼」，不占用当晚的自动复盘
        today = str(review.get("day") or "")
        if today and day != today:
            try:
                if day:
                    self.store.set_kv("self_review_day", day)
                else:
                    self.store.delete_kv("self_review_day")
            except Exception:
                log.warning("恢复自省日期标记失败")

    async def _debounce_loop(self) -> None:
        while True:
            await asyncio.sleep(0.15)
            if not self._pending:
                continue
            now = time.time()
            for uid, slot in list(self._pending.items()):
                if slot["busy"]:
                    continue
                lock = self._locks.setdefault(uid, asyncio.Lock())
                if lock.locked():
                    continue
                deadline = float(slot.get("think_at") or (slot["last"] + settings.autoreply_gap))
                if now < deadline:
                    continue
                slot["busy"] = True
                asyncio.create_task(self._respond(uid, slot, lock), name=f"autoreply-{uid}")

    # ------------------------------------------------------------ 回复
    async def _respond(self, uid: int, slot: dict[str, Any], lock: asyncio.Lock) -> None:
        async with lock:
            await self._respond_locked(uid, slot)

    async def _event_text(self, event: dict[str, Any]) -> str:
        """把一条消息（含图片 / 表情包）转成给大脑看的一行文本；图片先识别再写进去。"""
        segments = event.get("message")
        if not isinstance(segments, list):
            return " ".join(str(event.get("raw_message") or "").split())
        uid = int(event.get("user_id") or 0)
        message_id = event.get("message_id")
        out: list[str] = []
        enriched = False
        for seg in segments:
            if not isinstance(seg, dict):
                out.append(str(seg))
                continue
            kind = seg.get("type") or ""
            data = seg.get("data") or {}
            if kind in ("image", "mface"):
                sticker = kind == "mface" or str(data.get("sub_type")) == "1"
                label = "表情包" if sticker else "图片"
                url = data.get("url") or ""
                desc = None
                if url and self.vision is not None:
                    try:
                        desc = await self.vision.describe_url(
                            url,
                            kind="sticker" if sticker else "image",
                            sender_id=uid,
                            message_id=message_id,
                        )
                    except Exception:
                        log.exception("识图失败 mid=%s", message_id)
                if desc:
                    from .vision import clean_summary

                    clean = clean_summary(desc)
                    out.append(f"[{label}] {clean}" if clean else f"[{label}]")
                else:
                    out.append(f"[{label}]")
                if sticker and desc and self.stickers is not None:
                    try:
                        await self.stickers.consider(
                            url=url,
                            desc=desc,
                            sender_id=uid,
                            message_id=message_id,
                        )
                    except Exception:  # noqa: BLE001
                        log.exception("表情包入库失败 mid=%s", message_id)
                enriched = enriched or bool(desc)
                continue
            if kind == "record":
                text = ""
                meta: dict[str, Any] = {}
                if self.asr is not None:
                    local = data.get("path") or ""
                    try:
                        if local and Path(local).exists():
                            text, meta = await self.asr.transcribe_file_meta(local)
                        elif data.get("url"):
                            text = await self.asr.transcribe_url(str(data["url"]))
                    except Exception:
                        log.exception("语音识别失败 mid=%s", message_id)
                hint = _emotion_hint(meta) if text else ""
                out.append(f"[语音：{text}]{hint}" if text else "[语音]")
                enriched = enriched or bool(text)
                continue
            out.append(segment_text(seg))
        joined = " ".join("".join(out).split())
        if enriched and joined:
            try:
                self.store.set_message_text(message_id, joined, direction="in")
            except Exception:
                log.exception("回写语音/图片文字失败 mid=%s", message_id)
        return joined

    async def _respond_locked(self, uid: int, slot: dict[str, Any]) -> None:
        # 这个任务只服务一个人：把角色上下文切到他自己的卡，隔离并发
        personas.use(personas.active(uid))
        name = slot["name"]
        self._pending.pop(uid, None)
        parts: list[str] = []
        for ev in slot.get("events") or []:
            piece = await self._event_text(ev)
            if piece:
                parts.append(piece)
        if not parts:
            parts = [p for p in slot["parts"] if p]
        if not parts:
            return
        user_text = "\n".join(parts)
        brain_text = user_text
        if "[语音：" in user_text:
            brain_text += "\n（这条语音已经自动转成文字给你了，你听得见他说什么。可以顺着内容接话，也可以逗他、吐槽他的声音，或者吐槽他发语音，但别装听不见。）"
        elif "[图片：" in user_text or "[表情包：" in user_text:
            brain_text += "\n（图片内容已经描述给你了，你看得到。怎么接看你当下的心情——可以聊画面细节，也可以拿它打趣，或者顺着他刚才的话说下去，别每次都同一句。）"
        # 可用性（P2）：先按状态晚回一会儿，再判断要不要软拒一次
        if self.availability is not None:
            try:
                state = self.availability.state(uid)
                if state.get("delay"):
                    delay = float(state["delay"])
                    self.stats["late_replies"] = int(self.stats.get("late_replies") or 0) + 1
                    self.stats["late_seconds"] = float(self.stats.get("late_seconds") or 0) + delay
                    log.info("晚回 %.1fs（%s）", delay, state.get("reason") or state.get("mode"))
                    await asyncio.sleep(delay)
                refuse, _why = self.availability.allow_refusal(uid)
                if refuse:
                    line = self.availability.refusal_line(uid)
                    await self.actions.send_text("private", uid, line)
                    self.availability.note_refusal(uid)
                    self.stats["refusals"] = int(self.stats.get("refusals") or 0) + 1
                    log.info("软拒一次：%r", line)
                    return
            except Exception:  # noqa: BLE001
                log.exception("可用性检查失败，按正常回复处理")
        t0 = time.perf_counter()
        try:
            self._capture_memory(uid, user_text)
            history = self._history(uid, user_text)
            social_text = ""
            if self.social is not None:
                acted = ""
                if getattr(self.social, "last_interact_tid", None) != user_text:
                    try:
                        acted = await self.social.interact(user_text)
                    except Exception:
                        log.exception("聊天时点赞/评论失败")
                        acted = ""
                seen = ""
                try:
                    seen = await self.social.chat_context(user_text)
                except Exception:
                    log.exception("聊天时刷空间失败")
                social_text = "\n\n".join(piece for piece in (acted, seen) if piece)
            if self.presence is not None:
                try:
                    await self.presence.wake_if_asleep()
                except Exception:  # noqa: BLE001
                    log.exception("叫醒在场状态失败")
            ctx = await self._context(uid, user_text, social_text=social_text)
            avoid = [
                str(item.get("content") or "")
                for item in history
                if item.get("role") == "assistant" and str(item.get("content") or "").strip()
            ][-8:]
            out = await self.brain.chat(
                user_text=brain_text,
                history=history,
                user_name=name,
                now_text=datetime.now().strftime("%Y-%m-%d %H:%M"),
                multi=settings.reply_multi,
                multi_max=settings.reply_multi_max,
                avoid_texts=avoid,
                allow_image=settings.image_reply_enabled,
                allow_state=settings.world_state_enabled,
                **ctx,
            )
            quote_index = out.get("quote_index")
            bubbles = [bubble.strip() for bubble in (out.get("bubbles") or []) if bubble.strip()]
            if bubbles and avoid and _too_similar(bubbles, avoid):
                # 和她以前说过的太像，重生成一次（换个说法）
                try:
                    retry = await self.brain.chat(
                        user_text=brain_text + "\n（你刚想好的那版和从前说过的几乎一样，换一种说法，别复读。）",
                        history=history,
                        user_name=name,
                        now_text=datetime.now().strftime("%Y-%m-%d %H:%M"),
                        multi=settings.reply_multi,
                        multi_max=settings.reply_multi_max,
                        avoid_texts=avoid,
                        allow_image=settings.image_reply_enabled,
                        **ctx,
                    )
                    fresh = [bubble.strip() for bubble in (retry.get("bubbles") or []) if bubble.strip()]
                    if fresh and not _too_similar(fresh, avoid):
                        bubbles = fresh
                        quote_index = retry.get("quote_index") or quote_index
                        self.stats["repeats_avoided"] = int(self.stats.get("repeats_avoided") or 0) + 1
                        log.info("回复与历史过于相似，已重生成一次")
                except Exception:
                    log.exception("重生成回复失败，沿用原回复")
            if not bubbles:
                raise BrainError("大脑返回空回复")
            self._check_vision_claim(uid, bubbles, ctx.get("read_text") or "", user_text)
            if self.world is not None and settings.world_state_enabled:
                claims = self.world.claims_of(out)
                conflicts = self.world.conflicts(uid, claims)
                if conflicts:
                    note = self.world.guard_note(conflicts)
                    try:
                        retry = await self.brain.chat(
                            user_text=brain_text + "\n（" + note + "）",
                            history=history,
                            user_name=name,
                            now_text=datetime.now().strftime("%Y-%m-%d %H:%M"),
                            multi=settings.reply_multi,
                            multi_max=settings.reply_multi_max,
                            avoid_texts=avoid,
                            allow_image=settings.image_reply_enabled,
                            allow_state=True,
                            **ctx,
                        )
                        fresh = [b.strip() for b in (retry.get("bubbles") or []) if b.strip()]
                        if fresh and not self.world.conflicts(uid, self.world.claims_of(retry)):
                            out = retry
                            bubbles = fresh
                            claims = self.world.claims_of(retry)
                            self.stats["world_regenerated"] = int(self.stats.get("world_regenerated") or 0) + 1
                            log.info("世界状态冲突，已按账本重说一次 user=%s", uid)
                        else:
                            bubbles = ["……等一下，我刚那句别算，我重新想一下。"]
                            claims = []
                            self.stats["world_blocked"] = int(self.stats.get("world_blocked") or 0) + 1
                            log.warning("世界状态冲突未化解，已降级 user=%s conflicts=%s", uid, conflicts)
                    except Exception:  # noqa: BLE001
                        log.exception("世界状态重说失败 user=%s", uid)
                if claims:
                    written = self.world.apply(uid, claims)
                    log.info("世界状态登记 %s 条 user=%s", written, uid)
            bubbles, written_notes = self._extract_love_notes(bubbles, uid=uid)
            if written_notes:
                self.stats["love_notes"] = int(self.stats.get("love_notes") or 0) + written_notes
            if not bubbles:
                bubbles = ["（低头在本子上写了两笔）"]
            pause = 0.0
            if self.mood is not None:
                try:
                    pause = float(self.mood.style_tags().get("pause_seconds") or 0.0)
                except Exception:  # noqa: BLE001
                    pause = 0.0
            if pause:
                # 累了就回得慢一点，不是秒回
                await asyncio.sleep(pause * self.rng.uniform(0.7, 1.3))
            # 引用回复：她可以在回复开头写 [[引用]] / [[引用:2]]，这里换成真的 reply 段
            quote_id: int | None = None
            if quote_index:
                inbound_ids = [
                    int(ev["message_id"])
                    for ev in (slot.get("events") or [])
                    if isinstance(ev.get("message_id"), int)
                ]
                if inbound_ids:
                    pick = min(max(1, int(quote_index)), len(inbound_ids))
                    quote_id = inbound_ids[-pick]
            result: dict[str, Any] = {}
            for index, bubble in enumerate(bubbles):
                if index:
                    # 分条发，像人在打字：按字数给一点间隔
                    delay = self.rng.uniform(settings.reply_bubble_delay_min, settings.reply_bubble_delay_max)
                    delay += min(1.2, len(bubble) / 60.0)
                    await asyncio.sleep(delay)
                result = await self.actions.send_text(
                    "private",
                    uid,
                    bubble,
                    reply_to=quote_id if index == 0 else None,
                )
                if index == 0 and quote_id:
                    self.stats["quotes"] = int(self.stats.get("quotes") or 0) + 1
                    log.info("引用回复 user=%s quote_msg=%s", uid, quote_id)
                self.stats["bubbles_sent"] = int(self.stats.get("bubbles_sent") or 0) + 1
            reply = "\n".join(bubbles)
            if self.availability is not None:
                try:
                    self.availability.note_reply(uid)
                except Exception:  # noqa: BLE001
                    log.debug("记录对话活跃时间失败", exc_info=True)
            self.stats["replied"] += 1
            self.stats["last_reply_at"] = time.time()
            self.stats["last_bubbles"] = len(bubbles)
            if self.thoughts is not None:
                try:
                    self.thoughts.mark_used(self.thoughts.recent_ids(3))
                except Exception:  # noqa: BLE001
                    log.debug("标记想法已用失败", exc_info=True)
            self.stats["last_latency_ms"] = round((time.perf_counter() - t0) * 1000)
            if self.mood is not None:
                try:
                    self.mood.spend()
                except Exception:  # noqa: BLE001
                    log.exception("情绪精力结算失败")
            log.info(
                "已自动回复 user=%s latency=%sms bubbles=%s mid=%s reply=%r",
                uid,
                self.stats["last_latency_ms"],
                len(bubbles),
                result.get("message_id"),
                reply[:120],
            )
            self._spawn_reflection(uid, user_text, reply, name)
            scene = out.get("image_scene") or ""
            draw = bool(out.get("image_draw")) or self._wants_draw(user_text)
            selfie = bool(out.get("image_selfie")) or (not draw and self._scene_includes_self(scene))
            if draw:
                if scene:
                    log.info("画图（按标记）：%s", scene[:40])
                    self._spawn_draw(uid, scene, bubbles=bubbles)
                else:
                    claimed = "".join(bubbles)[:300]
                    log.info("画图（按上下文补一张）：%s", claimed[:40])
                    self._spawn_draw(uid, "__derive__:" + claimed, bubbles=bubbles)
            elif scene:
                log.info("配图引擎：%s", "百炼 wan2.7（画面里有她）" if selfie else "CogView（纯场景）")
                self._spawn_image_reply(uid, scene, bubbles=bubbles, selfie=selfie)
            elif self._DRAW_CLAIM_RE.search("".join(bubbles)):
                claimed = "".join(bubbles)[:300]
                log.info("她说画好了但没写标记，按原话补一张：%s", claimed[:40])
                self._spawn_draw(uid, "__derive__:" + claimed, bubbles=bubbles)
            self._spawn_sticker(uid)
            self._spawn_followup(uid, name, bubbles, ctx, history)
            self._spawn_feed_impulse(user_text)
        except BrainError as exc:
            self.stats["errors"] += 1
            self.stats["last_error"] = str(exc)
            log.error("自动回复失败 user=%s: %s", uid, exc)
        except Exception as exc:  # noqa: BLE001
            self.stats["errors"] += 1
            self.stats["last_error"] = repr(exc)
            log.exception("自动回复异常 user=%s", uid)

    def _history(self, uid: int, current_text: str) -> list[dict[str, str]]:
        rows = self.store.messages(user_id=uid, limit=settings.autoreply_history * 3)
        # 当前这条已在入库，去掉尾部重复的入站消息
        while rows and rows[-1].get("direction") == "in":
            last_text = " ".join(
                str(rows[-1].get("text") or rows[-1].get("raw_message") or "").split()
            )
            if last_text and last_text in current_text:
                rows = rows[:-1]
                continue
            break
        out: list[dict[str, str]] = []
        for row in rows[-settings.autoreply_history :]:
            content = str(row.get("text") or "")
            segs = row.get("segments")
            if not content and isinstance(segs, list) and segs:
                content = "".join(segment_text(seg) for seg in segs)
                if content.strip() in ("[表情包]", "[图片]") and row.get("message_id"):
                    cached = self.store.image_summary(int(row["message_id"]))
                    if cached and cached.get("summary"):
                        from .vision import clean_summary

                        clean = clean_summary(str(cached["summary"]))
                        if clean:
                            kind = "表情包" if cached.get("kind") == "sticker" else "图片"
                            content = f"[{kind}] {clean}"
            content = " ".join(str(content).split()).strip()
            if not content:
                continue
            out.append({"role": "assistant" if row.get("direction") == "out" else "user", "content": content})
        return out

    def _capture_memory(self, uid: int, text: str) -> None:
        match = MEMORY_RE.search(text)
        if not match:
            return
        content = match.group(1).strip("。.!！~ ")
        if len(content) < 2:
            return
        try:
            memory_id = self.store.add_memory(
            content, kind="explicit", user_id=uid, persona=personas.current()
        )
            log.info("记住 user=%s id=%s: %s", uid, memory_id, content[:60])
        except Exception:
            log.exception("写入长期记忆失败")

    async def _friends_list_text(self) -> str:
        """她的 QQ 好友名单 + 标签（不带当前对话人，缓存 600 秒）。"""
        now = time.time()
        if self._friends_block and now - self._friends_block_at < 600:
            return self._friends_block
        try:
            data = await self.ob.get_friend_list()
        except Exception:
            log.exception("拉好友列表失败，沿用上次缓存")
            return self._friends_block
        self_id = int(getattr(self.ob, "self_id", 0) or 0)
        lines: list[str] = []
        for row in data if isinstance(data, list) else []:
            if not isinstance(row, dict):
                continue
            try:
                fid = int(row.get("user_id") or 0)
            except (TypeError, ValueError):
                continue
            if not fid or fid == self_id:
                continue
            name = str(row.get("remark") or row.get("nickname") or fid).strip()
            tag = friends.label(fid)
            lines.append(f"- {name}（QQ {fid}）· {tag}")
        if not lines:
            return self._friends_block
        self._friends_block = (
            "你的 QQ 好友（你认得他们是谁；只有你自己主动提起、或对方问起时才自然带一句，"
            "不要把别人的聊天内容和私事说出去；每行后面是你给他们的标签）：\n" + "\n".join(lines[:30])
        )
        self._friends_block_at = now
        return self._friends_block

    async def _friends_list_block(self, uid: int | None = None) -> str:
        """好友名单 + 跟当前这个人的关系（每次都按 uid 拼，不吃缓存里的旧前缀）。"""
        block = await self._friends_list_text()
        if not uid:
            return block
        partner = friends.note(uid)
        tag = friends.label(uid)
        if not partner:
            return block
        return f"现在和你说话的人（QQ {uid}）——{tag}。{partner}\n\n" + block

    async def _context(self, uid: int, text: str, social_text: str | None = None) -> dict[str, str]:
        """拼聊天时要用到的记忆 / 生活线 / 心情 / 在场感上下文。"""
        ctx = {
            "memory_text": "",
            "memo_text": "",
            "diary_text": "",
            "life_text": "",
            "presence_text": "",
            "time_text": "",
            "social_text": "",
            "mood_text": "",
            "relationship_text": "",
            "traits_text": "",
            "friends_text": "",
            "friend_time_text": "",
            "world_text": "",
            "read_text": "",
            "love_text": "",
            "thought_text": "",
            "roadmap_text": "",
        }
        # 好友关系已写进角色卡（底层认知），不再作为回复前注入的规则块；
        # `/api/brain` 仍可通过 _friends_list_block 查看名单。
        ctx["friends_text"] = ""
        try:
            if self.world is not None:
                try:
                    ctx["world_text"] = self.world.block(uid)
                except Exception:  # noqa: BLE001
                    log.exception("世界状态注入失败 uid=%s", uid)
            if self.friend_profile is not None:
                try:
                    ctx["friend_time_text"] = self.friend_profile.block(uid)
                except Exception:  # noqa: BLE001
                    log.exception("好友作息画像注入失败 uid=%s", uid)
            if self.personality is not None:
                ctx["traits_text"] = self.personality.prompt_block()
            if self.memory is not None:
                recall = await self.memory.recall(uid, text)
                ctx["memory_text"] = self.memory.format_block(recall)
                ids = [int(item["id"]) for item in recall.get("facts") or [] if item.get("id")]
                self.store.touch_memories(ids[:8])
            if self.memory is not None and getattr(self.memory, "diary_block", None):
                ctx["diary_text"] = self.memory.diary_block()
            if self.memory is not None and getattr(self.memory, "memo_block", None):
                ctx["memo_text"] = self.memory.memo_block(uid)
            if self.presence is not None:
                try:
                    if self.presence.is_stale():
                        await self.presence.tick(force=True)
                except Exception:  # noqa: BLE001
                    log.exception("聊天前补在场状态失败")
                ctx["presence_text"] = self.presence.context_block()
                try:
                    ctx["time_text"] = self.presence.time_block(int(uid))
                except Exception:  # noqa: BLE001
                    ctx["time_text"] = ""
            if self.life is not None:
                ctx["life_text"] = self.life.context_block()
            if social_text:
                ctx["social_text"] = social_text
            elif self.social is not None:
                try:
                    ctx["social_text"] = self.social.context_block()
                except Exception:
                    log.exception("拼社交上下文失败")
            if self.mood is not None:
                ctx["mood_text"] = self.mood.prompt_block()
            if self.relationships is not None:
                try:
                    ctx["relationship_text"] = self.relationships.block(int(uid))
                except Exception:  # noqa: BLE001
                    log.exception("关系块注入失败 uid=%s", uid)
            if self.love is not None:
                try:
                    ctx["love_text"] = self.love.block()
                except Exception:  # noqa: BLE001
                    log.exception("本子状态注入失败 uid=%s", uid)
            if self.thoughts is not None:
                try:
                    ctx["thought_text"] = self.thoughts.block()
                except Exception:  # noqa: BLE001
                    log.exception("想法流注入失败 uid=%s", uid)
            if self.roadmap.owner_only(uid):
                try:
                    ctx["roadmap_text"] = self.roadmap.block()
                except Exception:  # noqa: BLE001
                    log.exception("路线图注入失败 uid=%s", uid)
            if settings.owner_uid and int(uid) == int(settings.owner_uid) and text:
                try:
                    block = self.reader.handle(text)
                except Exception:  # noqa: BLE001
                    log.exception("读文件失败 uid=%s", uid)
                    block = ""
                if block:
                    ctx["read_text"] = block
                    self.stats["reads"] = int(self.stats.get("reads") or 0) + 1
                    ok = not block.startswith("[读取失败]")
                    try:
                        self.store.audit(
                            "autoreply",
                            "read",
                            {"uid": int(uid), "text": text[:120]},
                            {"ok": ok, "size": len(block)},
                            ok,
                        )
                    except Exception:  # noqa: BLE001
                        log.exception("记录读文件审计失败")
        except Exception:
            log.exception("拼上下文失败，退回无记忆模式")
        try:
            ctx, report = monitor_context(ctx)
            self._last_context_report = report
            if report.get("dropped"):
                self.store.set_kv("context.report", json.dumps(report, ensure_ascii=False))
                log.warning("上下文超限，已丢弃 %s", report["dropped"])
        except Exception:  # noqa: BLE001
            log.exception("上下文预算监控失败")
        return ctx

    def _extract_love_notes(self, bubbles: list[str], *, uid: int) -> tuple[list[str], int]:
        """把回复里的 [[love]] 块取出来写成文档，并把整块从消息里删掉。"""
        if self.love is None or not settings.love_enabled:
            return bubbles, 0
        kept: list[str] = []
        written = 0
        for bubble in bubbles:
            cleaned, note = extract_note(bubble)
            if note is None:
                kept.append(bubble)
                continue
            if cleaned.strip():
                kept.append(cleaned.strip())
            if not (note.get("body") or "").strip():
                continue
            try:
                result = self.love.write(
                    note.get("title") or "",
                    note.get("body") or "",
                    source="chat",
                )
            except Exception:  # noqa: BLE001
                log.exception("写本子失败 user=%s", uid)
                result = {"ok": False, "error": "exception"}
            if result.get("ok"):
                written += 1
            else:
                # 写不进去就把话还给他，别让内容凭空消失
                body = (note.get("body") or "").strip()[:400]
                if body:
                    kept.append(f"（想记下来但没写成：{body}）")
                log.warning("本子写入失败，内容已保留在回复里 user=%s result=%s", uid, result)
        return [item for item in kept if item.strip()], written

    def _check_vision_claim(
        self, uid: int, bubbles: list[str], read_text: str, user_text: str = ""
    ) -> None:
        """她声称「看到了」但没有读取记录，就记一笔（先只观测，不改写回复）。"""
        if read_text:
            return
        if any(mark in user_text for mark in ("[图片", "[表情包", "[语音")):
            # 消息附件本来就会被转成文字给她，说看到了不算编造
            return
        joined = "".join(bubbles)
        if any(word in joined for word in _CLAIM_DENY_WORDS):
            return
        hit = next((word for word in _CLAIM_WORDS if word in joined), "")
        if not hit:
            return
        self.stats["claims_without_read"] = int(self.stats.get("claims_without_read") or 0) + 1
        log.warning("声称看到了但没有读取记录 user=%s word=%s text=%r", uid, hit, joined[:80])

    def _spawn_reflection(self, uid: int, user_text: str, reply: str, name: str) -> None:
        if not settings.reflection_enabled or self.memory is None:
            return
        task = asyncio.create_task(self._reflect(uid, user_text, reply, name))
        self._reflect_tasks.add(task)
        task.add_done_callback(self._reflect_tasks.discard)

    async def _reflect(self, uid: int, user_text: str, reply: str, name: str) -> None:
        try:
            await self.memory.reflect(uid, user_text, reply, name=name)
            updater = getattr(self.memory, "update_memo", None)
            if updater is not None:
                await updater(uid, name=name)
        except Exception:
            log.exception("反思失败 user=%s", uid)

    # ------------------------------------------------------------ 聊天里顺手拍一张
    # 场景里出现「她本人」时自动走人物一致性引擎（百炼），否则走免费 CogView
    _SELF_SCENE_RE = re.compile(
        r"(自拍|我自己|我的样子|镜子里的我|镜头里的我|画面里的我|"
        r"^我(?![的猫书桌窗杯稿电脑手机])|" + r"^(坐|站|趴|靠|蹲|躺|抬|低|笑|穿|抱|捧|托)|"
        r"她(自己)?(坐|站|趴|靠|蹲|躺|笑|低头|抬头|看|穿|抱))"
    )

    @staticmethod
    def _scene_includes_self(scene: str) -> bool:
        text = " ".join(str(scene or "").split())
        return bool(text) and bool(AutoReply._SELF_SCENE_RE.search(text))

    _IMAGE_CLAIM_RE = re.compile(
        r"(拍好|拍好|拍了|拍张|拍给你|拍给你看|发你一张|发你张|给你看|给你发|看看这个|这张图|给你拍)"
    )

    def _spawn_image_reply(
        self,
        uid: int,
        scene: str,
        *,
        bubbles: list[str] | None = None,
        selfie: bool = False,
    ) -> None:
        scene = (scene or "").strip()
        if self.imagegen is None or not settings.image_reply_enabled:
            return
        if not scene and bubbles:
            # 模型嘴上说「拍好啦」却没写 [[IMG: ...]]：从她那句话反推一个画面
            claim = " ".join(str(item) for item in bubbles)
            if self._IMAGE_CLAIM_RE.search(claim):
                scene = "__derive__:" + claim[:300]
        if not scene:
            return
        if not selfie and self._scene_includes_self(scene):
            selfie = True
        urgent = scene.startswith("__derive__:")
        task = asyncio.create_task(
            self._send_image_reply(uid, scene, urgent=urgent, selfie=selfie)
        )
        self._reflect_tasks.add(task)
        task.add_done_callback(self._reflect_tasks.discard)

    async def _send_image_reply(
        self, uid: int, scene: str, *, urgent: bool = False, selfie: bool = False
    ) -> None:
        """先说话、再把图补上；失败就静默跳过（不能影响聊天）。"""
        try:
            if not getattr(self.imagegen, "enabled", False):
                return
            day = datetime.now().strftime("%Y-%m-%d")
            if self.store.get_kv("replyimg.day") != day:
                self.store.set_kv("replyimg.day", day)
                self.store.set_kv("replyimg.count", 0)
            count = int(self.store.get_kv("replyimg.count") or 0)
            if count >= settings.image_reply_daily_max:
                log.info("聊天配图跳过：今天额度用完了 count=%s", count)
                return
            last_key = f"replyimg.last.{uid}"
            last_at = float(self.store.get_kv(last_key) or 0)
            gap = time.time() - last_at
            if not urgent and gap < settings.image_reply_min_interval:
                log.info("聊天配图跳过：距上一张 %.0fs（冷却 %ss）", gap, settings.image_reply_min_interval)
                return
            mood_label = ""
            if self.mood is not None:
                try:
                    mood_label = str(self.mood.label())
                except Exception:  # noqa: BLE001
                    mood_label = ""
            if scene.startswith("__derive__:"):
                claim = scene[len("__derive__:") :]
                try:
                    derived = await self.brain.complete(
                        [
                            {
                                "role": "system",
                                "content": (
                                    "你负责把她说的话翻译成一句画面描述。只输出画面本身，不超过 50 字。"
                                    + (
                                        "这是她的自拍：写她在做什么、在哪、什么表情，"
                                        "不要写长相（长相由画师按设定画）。"
                                        if selfie
                                        else "不出现人、脸、手、文字。"
                                    )
                                ),
                            },
                            {
                                "role": "user",
                                "content": f"她刚对他说：{claim}\n她本来想给他看的是什么画面？",
                            },
                        ],
                        temperature=0.6,
                        max_tokens=90,
                    )
                    scene = " ".join((derived.get("text") or "").split())[:200]
                except Exception:  # noqa: BLE001
                    log.exception("推导画面失败")
                    return
                if not scene:
                    return
            started = time.perf_counter()
            out = await self.imagegen.generate(scene, mood=mood_label, selfie=selfie)
            if not out:
                log.info("聊天配图失败，跳过 scene=%r", scene[:60])
                return
            await self.actions.send_image("private", uid, out["path"])
            self.store.set_kv("replyimg.count", count + 1)
            self.store.set_kv(last_key, time.time())
            self.stats["images_sent"] = int(self.stats.get("images_sent") or 0) + 1
            log.info(
                "聊天里发了一张图 uid=%s ms=%s path=%s",
                uid,
                round((time.perf_counter() - started) * 1000),
                out.get("path"),
            )
        except Exception:  # noqa: BLE001
            log.exception("聊天配图失败 uid=%s", uid)

    # ------------------------------------------------------------ 顺手甩个表情包
    def _spawn_sticker(self, uid: int) -> None:
        if self.stickers is None:
            return
        task = asyncio.create_task(self._send_sticker(uid))
        self._reflect_tasks.add(task)
        task.add_done_callback(self._reflect_tasks.discard)

    async def _send_sticker(self, uid: int) -> None:
        try:
            await self.stickers.maybe_send(uid)
        except Exception:
            log.exception("发表情包失败 user=%s", uid)

    # ------------------------------------------------------------ 说完再补一句
    def _spawn_followup(
        self,
        uid: int,
        name: str,
        bubbles: list[str],
        ctx: dict[str, str],
        history: list[dict[str, str]] | None = None,
    ) -> None:
        if not settings.followup_enabled or self.brain is None:
            return
        if self.rng.random() >= settings.followup_probability:
            return
        task = asyncio.create_task(self._followup(uid, name, bubbles, ctx, history or []))
        self._reflect_tasks.add(task)
        task.add_done_callback(self._reflect_tasks.discard)

    async def _followup(
        self,
        uid: int,
        name: str,
        bubbles: list[str],
        ctx: dict[str, str],
        history: list[dict[str, str]] | None = None,
    ) -> None:
        started = time.time()
        delay = self.rng.uniform(settings.followup_delay_min, settings.followup_delay_max)
        await asyncio.sleep(delay)
        # 这期间他又说话了，就别自作多情补刀
        last_in = self.store.last_message_at(user_id=uid, direction="in")
        if last_in and last_in > started:
            return
        if not bubbles:
            return
        blocks = [block for block in ctx.values() if block]
        instruction = (
            "上面是你们刚聊的，最后一句是你说的。\n"
            "如果你还有一句真的想接着说（顺势的、具体的），就补一句，不超过 20 个字，口语，别重复刚才的意思；"
            "如果没什么可补的、或者补了会和他说的/你刚说的对不上，就只输出 NO。"
        )
        messages = [{"role": "system", "content": self.brain.persona()}]
        messages.append({"role": "system", "content": CONTINUITY_RULES})
        if blocks:
            messages.append({"role": "system", "content": "\n\n".join(blocks)})
        for item in (history or [])[-8:]:
            role = item.get("role")
            content = str(item.get("content") or "").strip()
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "assistant", "content": bubbles[-1]})
        messages.append({"role": "user", "content": instruction})
        try:
            out = await self.brain.complete(messages, temperature=1.0, max_tokens=80)
        except Exception:  # noqa: BLE001
            log.exception("补话生成失败")
            return
        text = (out.get("text") or "").strip().strip("「」\"'")
        if not text or text.upper().startswith("NO") or text in ("不补", "算了", "没什么"):
            return
        if len(text) > 80:
            return
        try:
            await self.actions.send_text("private", uid, text)
            self.stats["followups"] = int(self.stats.get("followups") or 0) + 1
            log.info("补一句 user=%s text=%r", uid, text)
        except Exception:  # noqa: BLE001
            log.exception("补话发送失败")

    # ------------------------------------------------------------ 聊完顺手发空间
    def _spawn_feed_impulse(self, user_text: str) -> None:
        if self.proactive is None:
            return
        summary = " ".join(user_text.split())[:40]
        task = asyncio.create_task(self.proactive.on_chat_finished(summary=summary))
        self._reflect_tasks.add(task)
        task.add_done_callback(self._reflect_tasks.discard)

    # ------------------------------------------------------------ 手动调试
    async def simulate(self, uid: int, text: str, name: str = "") -> dict[str, Any]:
        personas.use(personas.active(uid))
        """绕过 QQ 事件，直接走一遍「建上下文 → 调大脑 → 发送」。"""
        t0 = time.perf_counter()
        self._capture_memory(uid, text)
        history = self._history(uid, text)
        ctx = await self._context(uid, text)
        out = await self.brain.chat(
            user_text=text,
            history=history,
            user_name=name or str(uid),
            now_text=datetime.now().strftime("%Y-%m-%d %H:%M"),
            multi=settings.reply_multi,
            multi_max=settings.reply_multi_max,
            **ctx,
        )
        bubbles = [bubble.strip() for bubble in (out.get("bubbles") or []) if bubble.strip()]
        if not bubbles:
            bubbles = [(out.get("text") or "").strip()]
        sent: list[dict[str, Any]] = []
        for index, bubble in enumerate(bubbles):
            if index:
                await asyncio.sleep(self.rng.uniform(settings.reply_bubble_delay_min, settings.reply_bubble_delay_max))
            sent.append(await self.actions.send_text("private", uid, bubble))
        reply = "\n".join(bubbles)
        if self.stickers is not None:
            try:
                await self.stickers.maybe_send(uid)
            except Exception:  # noqa: BLE001
                log.exception("发表情包失败 uid=%s", uid)
        self._spawn_reflection(uid, text, reply, name or str(uid))
        return {
            "reply": reply,
            "bubbles": bubbles,
            "sent": sent,
            "usage": out.get("usage"),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000),
        }
