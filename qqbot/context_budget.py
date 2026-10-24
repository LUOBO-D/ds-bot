"""上下文预算监控：只观测、只兜底，不主动砍用户关心的记忆/历史。

优先级从高到低；只有总量超过软阈值时才从最低优先级开始丢块，并记日志。
"""
from __future__ import annotations

import logging
from typing import Any

from .config import settings

log = logging.getLogger("qqbot.context")

PRIORITY = [
    "world_text",
    "presence_text",
    "time_text",
    "mood_text",
    "thought_text",
    "life_text",
    "friend_time_text",
    "relationship_text",
    "traits_text",
    "memory_text",
    "diary_text",
    "memo_text",
    "social_text",
    "roadmap_text",
    "love_text",
    "read_text",
]


def monitor(ctx: dict[str, Any], *, soft_limit: int | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    limit = int(soft_limit or getattr(settings, "context_soft_limit", 20000))
    sizes = {key: len(value) for key, value in ctx.items() if isinstance(value, str) and value}
    total = sum(sizes.values())
    dropped: list[str] = []
    if total > limit:
        for key in reversed(PRIORITY):
            if total <= limit:
                break
            value = ctx.get(key)
            if isinstance(value, str) and value:
                total -= len(value)
                dropped.append(key)
                ctx[key] = ""
    report = {
        "total": total,
        "raw_total": sum(sizes.values()),
        "limit": limit,
        "sizes": sizes,
        "dropped": dropped,
    }
    if dropped:
        log.warning("上下文超软上限，已丢弃：%s（%s → %s）", dropped, report["raw_total"], total)
    return ctx, report
