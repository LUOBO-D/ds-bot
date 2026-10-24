"""想法流：没人说话的时候，她自己冒出来的心里话。

不发送，只落库；下一轮聊天时取最近 2~3 条注入，让她接得上「我刚才在想什么」。
"""
from __future__ import annotations

import difflib
import logging
import time
from datetime import datetime
from typing import Any

from . import personas
from .config import settings

log = logging.getLogger("qqbot.thoughts")

THOUGHT_PROMPT = """现在没有人跟你说话，你一个人待着。
用一句第一人称的心里话，写你此刻真实在想的事：手上的活、刚才聊过的一个细节、
窗外的动静、或者忽然想到的某个人。要求：
- 只写一句，40 字以内，像自言自语，不是发给谁看的。
- 不要问候、不要总结、不要解释、不要写成台词或旁白。
- 用「我」，别用「她」；别提「用户」「对话」这种词。
- 如果此刻确实没什么想说的，就只输出 NO。"""


class Thoughts:
    def __init__(
        self,
        store: Any,
        brain: Any,
        *,
        mood: Any = None,
        presence: Any = None,
        life: Any = None,
    ) -> None:
        self.store = store
        self.brain = brain
        self.mood = mood
        self.presence = presence
        self.life = life
        self.stats = {
            "generated": 0,
            "skipped": 0,
            "deduped": 0,
            "errors": 0,
            "last_at": None,
            "last_error": None,
        }

    # ------------------------------------------------------------------ 生成
    def _p(self) -> str:
        return personas.current()

    def _window_ok(self, now: datetime | None = None) -> bool:
        now = now or datetime.now()
        start = settings.thoughts_window_start
        end = settings.thoughts_window_end
        if start <= end:
            return start <= now.hour < end
        return now.hour >= start or now.hour < end

    async def tick(self, *, force: bool = False) -> dict[str, Any]:
        if not settings.thoughts_enabled:
            return {"skipped": "disabled"}
        if not getattr(self.brain, "ready", False):
            return {"skipped": "brain not ready"}
        if not force and not self._window_ok():
            return {"skipped": "outside window"}
        now = time.time()
        last = self.store.get_kv("thoughts.last_at")
        try:
            last_at = float(last) if last else 0.0
        except (TypeError, ValueError):
            last_at = 0.0
        if not force and last_at and now - last_at < settings.thoughts_interval_seconds:
            return {"skipped": "too soon"}
        stats = self.store.thought_stats(persona=self._p())
        if not force and int(stats.get("today") or 0) >= settings.thoughts_max_daily:
            return {"skipped": "daily cap"}

        payload_parts: list[str] = [f"现在：{datetime.now().strftime('%m-%d %H:%M')}"]
        try:
            if self.presence is not None:
                payload_parts.append("你此刻：" + " ".join(str(self.presence.context_block() or "").split())[:220])
        except Exception:  # noqa: BLE001
            log.debug("想法流读取在场失败", exc_info=True)
        try:
            if self.life is not None:
                payload_parts.append("今天的生活线：" + " ".join(str(self.life.context_block() or "").split())[:400])
        except Exception:  # noqa: BLE001
            log.debug("想法流读取生活线失败", exc_info=True)
        try:
            if self.mood is not None:
                snap = self.mood.snapshot()
                payload_parts.append(f"心情：{snap.get('label') or ''}（{snap.get('note') or ''}）")
        except Exception:  # noqa: BLE001
            log.debug("想法流读取心情失败", exc_info=True)
        recent = self.store.thoughts(limit=6, persona=self._p())
        if recent:
            lines = "\n".join(f"- {item.get('content')}" for item in recent)
            payload_parts.append("你最近想过（别重复）：\n" + lines)

        try:
            out = await self.brain.complete(
                [
                    {"role": "system", "content": THOUGHT_PROMPT},
                    {"role": "user", "content": "\n\n".join(payload_parts)},
                ],
                temperature=0.95,
                max_tokens=120,
            )
        except Exception as exc:  # noqa: BLE001
            self.stats["errors"] += 1
            self.stats["last_error"] = repr(exc)
            log.warning("想法流生成失败：%s", exc)
            return {"error": repr(exc)}

        text = " ".join((out.get("text") or "").split()).strip().strip('"“”')
        if not text or text.upper().startswith("NO") or len(text) < 4:
            self.stats["skipped"] += 1
            self.store.set_kv("thoughts.last_at", now)
            return {"skipped": "empty"}
        if len(text) > 60:
            text = text[:60].rstrip("，。、； ")

        for old in recent:
            ratio = difflib.SequenceMatcher(None, text, str(old.get("content") or "")).ratio()
            if ratio >= 0.75:
                self.stats["deduped"] += 1
                self.store.set_kv("thoughts.last_at", now)
                return {"skipped": "duplicate", "content": text}

        thought_id = self.store.add_thought(
            text, kind="idle", salience=0.4, source="tick", persona=self._p()
        )
        self.stats["generated"] += 1
        self.stats["last_at"] = now
        self.store.set_kv("thoughts.last_at", now)
        log.info("想法流 +1：%s", text)
        return {"ok": True, "id": thought_id, "content": text}

    # ------------------------------------------------------------------ 注入
    def block(self, limit: int = 3) -> str:
        if not settings.thoughts_enabled:
            return ""
        since = time.time() - 12 * 3600
        rows = self.store.thoughts(limit=limit, since=since, persona=self._p())
        rows = [item for item in rows if (item.get("content") or "").strip()]
        if not rows:
            return ""
        lines = "\n".join(f"- {item['content']}" for item in rows[:limit])
        return (
            "你刚才一个人待着的时候，心里冒出来这些（不用照念，接得上就行）：\n" + lines
        )

    def recent_ids(self, limit: int = 3) -> list[int]:
        since = time.time() - 12 * 3600
        rows = self.store.thoughts(limit=limit, since=since, persona=self._p(), unused_only=True)
        return [int(item["id"]) for item in rows]

    def mark_used(self, ids: list[int]) -> None:
        try:
            self.store.mark_thoughts_used(ids)
        except Exception:  # noqa: BLE001
            log.debug("标记想法已用失败", exc_info=True)

    def status(self) -> dict[str, Any]:
        return {
            "enabled": bool(settings.thoughts_enabled),
            "interval_seconds": settings.thoughts_interval_seconds,
            "window": [settings.thoughts_window_start, settings.thoughts_window_end],
            "daily_max": settings.thoughts_max_daily,
            "stats": self.stats,
            "db": self.store.thought_stats(persona=self._p()),
        }
