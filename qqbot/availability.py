"""可用性行为化（P2）：晚回、软拒、话少。

设计原则：不随机作妖，所有行为都从「她此刻的状态」推出来——
- 在忙（presence 里有具体事）/ 很累 / 深夜 → 晚回一会儿；
- 情绪很低落、或关系张力高 → 有很小的概率软拒一次，
  并且必须说清楚「不是你的错，我晚点回来」，不冷战、不装消失；
- 每天最多 2 次、6 小时内不重复，避免变成拿拒绝当武器。
"""

from __future__ import annotations

import logging
import random
import time
from datetime import datetime
from typing import Any

from . import personas
from .config import settings

log = logging.getLogger("qqbot.availability")

BUSY_WORDS = ("开会", "会议", "地铁", "公交", "洗澡", "在忙", "赶车", "排队", "做核酸", "上课")
TIRED_ENERGY = ("困", "很累", "累", "低")

REFUSAL_LINES = {
    "warm": [
        "今天有点提不起劲，晚点再找你，好不好。",
        "我现在不太想说话，不是你的问题，缓过来我就来找你。",
        "让我安静一会儿吧，等下再跟你聊，别多想。",
    ],
    "plain": [
        "今天先这样吧，晚点聊。",
        "你这会儿先忙，我晚点再找你。",
    ],
}


def _kv(uid: int) -> str:
    return f"availability.refusal.{uid}"


class Availability:
    def __init__(self, store, *, presence=None, mood=None, relationship=None):
        self.store = store
        self.presence = presence
        self.mood = mood
        self.relationship = relationship
        self._last_reply: dict[int, float] = {}
        self.stats = {"refusals": 0, "late_replies": 0, "late_seconds": 0.0, "last_reason": ""}

    # ------------------------------------------------------------------ 状态
    def _presence(self) -> dict[str, Any]:
        if self.presence is None:
            return {}
        try:
            row = self.presence.current()
            return dict(row) if row else {}
        except Exception:  # noqa: BLE001
            log.debug("读取在场状态失败", exc_info=True)
            return {}

    def _mood_energy(self) -> float:
        if self.mood is None:
            return 0.6
        try:
            return float(self.mood.snapshot().get("energy") or 0.6)
        except Exception:  # noqa: BLE001
            return 0.6

    def _mood_valence(self) -> float:
        if self.mood is None:
            return 0.5
        try:
            return float(self.mood.snapshot().get("valence") or 0.5)
        except Exception:  # noqa: BLE001
            return 0.5

    def _tension(self, uid: int) -> float:
        if self.relationship is None:
            return 0.0
        try:
            row = self.relationship(uid)
            return float((row or {}).get("tension") or 0.0)
        except Exception:  # noqa: BLE001
            return 0.0

    def state(self, uid: int) -> dict[str, Any]:
        """返回此刻的可用性：mode ∈ ok/busy/low/night/asleep，delay 秒。"""
        now = datetime.now()
        pres = self._presence()
        doing = str(pres.get("doing") or "")
        energy_word = str(pres.get("energy") or "")
        energy = self._mood_energy()
        hour = now.hour

        if pres.get("source") in ("night", "wake") or "睡" in doing:
            return {"mode": "asleep", "delay": 0, "reason": "在睡"}

        busy = any(word in doing for word in BUSY_WORDS)
        if busy:
            delay = random.uniform(60, max(120, settings.availability_busy_max_seconds))
            return {"mode": "busy", "delay": delay, "reason": f"在{doing.lstrip('在')[:14]}"}

        low = energy < 0.3 or any(word in energy_word for word in TIRED_ENERGY)
        if low:
            delay = random.uniform(20, max(40, settings.availability_low_max_seconds))
            return {"mode": "low", "delay": delay, "reason": f"精力{energy_word or '低'}"}

        if hour >= settings.availability_night_start or hour < settings.availability_night_end:
            if self.conversation_active(uid):
                return {"mode": "night", "delay": 0, "reason": "深夜，正接着聊"}
            delay = random.uniform(60, max(120, settings.availability_night_max_seconds))
            return {"mode": "night", "delay": delay, "reason": "深夜"}

        return {"mode": "ok", "delay": 0, "reason": ""}

    # -------------------------------------------------------- 深夜对话续答
    def _conv_key(self, uid: int) -> str:
        return f"availability.conversation.{int(uid)}"

    def note_reply(self, uid: int, *, at: float | None = None) -> None:
        """记下「她刚刚回过这个人」：深夜同一段对话里，后续消息不再晚回。"""
        ts = time.time() if at is None else float(at)
        self._last_reply[int(uid)] = ts
        try:
            self.store.set_kv(self._conv_key(uid), str(ts))
        except Exception:  # noqa: BLE001
            log.debug("记录对话活跃时间失败", exc_info=True)

    def conversation_active(self, uid: int) -> bool:
        uid = int(uid)
        ts = self._last_reply.get(uid)
        if ts is None:
            try:
                raw = self.store.get_kv(self._conv_key(uid))
                ts = float(raw) if raw else 0.0
            except Exception:  # noqa: BLE001
                ts = 0.0
            if ts:
                self._last_reply[uid] = ts
        if not ts:
            return False
        return (time.time() - ts) <= settings.availability_conversation_idle

    # ------------------------------------------------------------------ 软拒
    def allow_refusal(self, uid: int) -> tuple[bool, str]:
        if not settings.availability_enabled:
            return False, "开关未打开"
        today = datetime.now().strftime("%Y-%m-%d")
        row = self.store.get_kv(_kv(uid)) if hasattr(self.store, "get_kv") else None
        count, last_at, day = 0, 0.0, ""
        if isinstance(row, str) and row:
            try:
                import json

                data = json.loads(row)
                day = str(data.get("day") or "")
                count = int(data.get("count") or 0)
                last_at = float(data.get("last_at") or 0)
            except Exception:  # noqa: BLE001
                pass
        if day != today:
            count = 0
        if count >= settings.availability_refusal_daily_max:
            return False, "今天已经说过不想聊了"
        if time.time() - last_at < settings.availability_refusal_cooldown:
            return False, "冷却中"
        valence = self._mood_valence()
        tension = self._tension(uid)
        if valence >= settings.availability_refusal_valence or tension < settings.availability_refusal_tension:
            return False, "状态还行，不拒绝"
        return True, ""

    def note_refusal(self, uid: int) -> None:
        import json

        today = datetime.now().strftime("%Y-%m-%d")
        row = self.store.get_kv(_kv(uid))
        count = 0
        if isinstance(row, str) and row:
            try:
                data = json.loads(row)
                if str(data.get("day") or "") == today:
                    count = int(data.get("count") or 0)
            except Exception:  # noqa: BLE001
                count = 0
        self.store.set_kv(_kv(uid), json.dumps({"day": today, "count": count + 1, "last_at": time.time()}))
        self.stats["refusals"] += 1
        log.info("软拒一次 uid=%s，今天第 %s 次", uid, count + 1)

    def refusal_line(self, uid: int) -> str:
        stage = ""
        if self.relationship is not None:
            try:
                stage = str((self.relationship(uid) or {}).get("stage") or "")
            except Exception:  # noqa: BLE001
                stage = ""
        warm = stage in ("亲近", "黏人", "熟络")
        return random.choice(REFUSAL_LINES["warm" if warm else "plain"])

    # ------------------------------------------------------------------ 注入
    def block(self) -> str:
        if not settings.availability_enabled:
            return ""
        st = self.state(0)
        if st["mode"] == "ok":
            return ""
        hints = {
            "busy": "你现在手上有事，回得会比平时慢一点，句子也更短；不要解释“我刚刚在忙”。",
            "low": "你现在精力很低，回得慢、话少，别硬撑着活泼；可以只说一两个字。",
            "night": "已经是深夜了，你有点困，回得慢、容易说错半句，记得别把自己说成白天。",
            "asleep": "你刚被吵醒，人还是迷糊的，句子短，不要编自己刚才在吃饭/洗澡。",
        }
        return "此刻的状态：" + hints.get(st["mode"], "")

    def status(self) -> dict[str, Any]:
        return {
            "enabled": bool(settings.availability_enabled),
            "state": self.state(0),
            "stats": self.stats,
        }
