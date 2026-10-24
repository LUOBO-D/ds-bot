"""世界状态账本。

她对外说过的事实（在哪、在做什么、手边有什么道具）进入一本带有效期的账本；
之后每一轮都从账本里取「已经说出口的事实」，不允许改口。
聊天里提到的新事实由回复自带的 claims 登记。

时间轴沿用本机时钟，不做时区换算。
"""

from __future__ import annotations

import logging
import time
from typing import Any

from .config import settings
from .store import Store

log = logging.getLogger("qqbot.world")

LABELS = {
    "location": "地点",
    "activity": "正在做",
    "physical": "身体状态",
    "weather": "天气",
}


def _label(key: str) -> str:
    if key in LABELS:
        return LABELS[key]
    if key.startswith("prop:"):
        return "手边的东西"
    return key


def _compatible(old: str, new: str) -> bool:
    old, new = (old or "").strip(), (new or "").strip()
    if not old or not new:
        return True
    if old == new:
        return True
    if old in new or new in old:
        return True
    return False


class World:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.stats: dict[str, Any] = {
            "claims": 0,
            "written": 0,
            "conflicts": 0,
            "regenerations": 0,
            "last_error": None,
        }

    # ---------------------------------------------------------------- 读写
    def scope_of(self, uid: int) -> str:
        return f"friend:{int(uid)}"

    def _ttl(self, key: str) -> float:
        if key.startswith("prop:"):
            return float(settings.world_state_prop_ttl)
        return float(settings.world_state_default_ttl)

    def remember(self, uid: int, key: str, value: str, *, source: str = "chat") -> None:
        key = key.strip()[:60]
        value = str(value).strip()[:200]
        if not key or not value:
            return
        self.store.world_set(
            scope=self.scope_of(uid),
            key=key,
            value=value,
            source=source,
            ttl=self._ttl(key),
        )
        self.stats["written"] += 1

    def sync_presence(self, row: dict[str, Any] | None) -> None:
        if not row:
            return
        until = float(row.get("until") or 0)
        ttl = max(120.0, until - time.time()) if until else float(settings.world_state_default_ttl)
        place = str(row.get("place") or "").strip()
        doing = str(row.get("doing") or "").strip()
        if place:
            self.store.world_set(scope="self", key="location", value=place, source="presence", ttl=ttl)
        if doing:
            self.store.world_set(scope="self", key="activity", value=doing, source="presence", ttl=ttl)
        energy = str(row.get("energy") or "").strip()
        if energy:
            self.store.world_set(scope="self", key="physical", value=energy, source="presence", ttl=ttl)

    def claims_of(self, out: dict[str, Any] | None) -> list[dict[str, str]]:
        claims = (out or {}).get("state_claims") or []
        clean: list[dict[str, str]] = []
        for item in claims:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "").strip()
            value = str(item.get("value") or "").strip()
            if key and value:
                clean.append({"key": key, "value": value})
        return clean

    def conflicts(self, uid: int, claims: list[dict[str, str]]) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for claim in claims:
            old = self.store.world_get(self.scope_of(uid), claim["key"])
            if old and not _compatible(str(old.get("value") or ""), claim["value"]):
                out.append(
                    {
                        "key": claim["key"],
                        "old": str(old.get("value") or ""),
                        "new": claim["value"],
                        "until": time.strftime("%H:%M", time.localtime(float(old.get("valid_until") or 0))),
                    }
                )
        return out

    def apply(self, uid: int, claims: list[dict[str, str]]) -> int:
        written = 0
        for claim in claims:
            self.remember(uid, claim["key"], claim["value"], source="chat")
            written += 1
        return written

    # ---------------------------------------------------------------- 注入
    def block(self, uid: int) -> str:
        if not settings.world_state_enabled:
            return ""
        lines: list[str] = []
        self_items = self.store.world_list("self")
        if self_items:
            lines.append("你之前已经说过的事实（别改口；真变了就说明「刚变了」）：")
            for item in self_items[:8]:
                left = max(0, int((float(item.get("valid_until") or 0) - time.time()) // 60))
                tail = f"（还有 {left} 分钟）" if left else ""
                lines.append(f"- {_label(item['key'])}：{item['value']}{tail}")
        friend_items = self.store.world_list(self.scope_of(uid))
        if friend_items:
            lines.append("关于他、你已经知道的：")
            for item in friend_items[:8]:
                lines.append(f"- {_label(item['key'])}：{item['value']}")
        return "\n".join(lines)

    def guard_note(self, conflicts: list[dict[str, str]]) -> str:
        parts = [f"{_label(c['key'])}你说过是「{c['old']}」（到 {c['until']}），这轮不能改成「{c['new']}」" for c in conflicts]
        return "；".join(parts) + "。按已经说出口的版本重说，不要改口。"

    def status(self, uid: int | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "enabled": bool(settings.world_state_enabled),
            "self": self.store.world_list("self"),
            "stats": self.stats,
        }
        if uid:
            out["friend"] = self.store.world_list(self.scope_of(int(uid)))
        return out
