"""好友作息画像。

只做一件事：从聊天记录里统计「他在哪些小时出现过」，并**明确标注这只是记录**，
既不是他的真实作息，也不允许据此断言「他在睡 / 在半夜 / 该睡了」。

时间轴始终是本机时钟（与她的时钟同一条），不做任何时区换算。
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Any

from .config import settings
from .store import Store

log = logging.getLogger("qqbot.friend_profile")

HOURS = 24


def _pct(part: int, total: int) -> float:
    return round(part / total * 100, 1) if total else 0.0


def _fmt_hours(pairs: list[tuple[int, int]]) -> str:
    return "、".join(f"{hour} 点" for hour, _ in pairs)


class FriendProfile:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.stats: dict[str, Any] = {"computed": 0, "skipped": 0, "last_error": None}

    # ---------------------------------------------------------------- 计算
    def _hist(self, uid: int, days: float) -> tuple[dict[str, int], int]:
        since = time.time() - days * 86400
        rows = self.store.messages(user_id=int(uid), direction="in", since=since, limit=5000)
        hist = {str(h): 0 for h in range(HOURS)}
        for row in rows:
            try:
                hour = datetime.fromtimestamp(float(row.get("time") or 0)).hour
            except (TypeError, ValueError, OSError):
                continue
            hist[str(hour)] = hist.get(str(hour), 0) + 1
        return hist, len(rows)

    def compute(self, uid: int) -> dict[str, Any] | None:
        days = max(1, int(settings.friend_profile_days))
        recent_days = max(1, min(days, int(settings.friend_profile_recent_days)))
        hist, total = self._hist(uid, days)
        recent, recent_total = self._hist(uid, recent_days)
        if total <= 0:
            self.stats["skipped"] += 1
            return None
        self.store.upsert_friend_profile(
            int(uid),
            total=total,
            hour_hist=hist,
            recent_total=recent_total,
            recent_hist=recent,
            window_days=days,
        )
        self.stats["computed"] += 1
        return self.store.friend_profile(int(uid))

    def refresh_many(self, uids: list[int]) -> int:
        done = 0
        for uid in {int(u) for u in uids if u}:
            try:
                if self.compute(uid) is not None:
                    done += 1
            except Exception as exc:  # noqa: BLE001
                self.stats["last_error"] = repr(exc)
                log.exception("作息画像计算失败 uid=%s", uid)
        return done

    def stale(self, profile: dict[str, Any] | None) -> bool:
        if not profile:
            return True
        age = time.time() - float(profile.get("computed_at") or 0)
        return age > max(1.0, float(settings.friend_profile_refresh_hours)) * 3600

    # ---------------------------------------------------------------- 注入
    def _weights(self, profile: dict[str, Any]) -> dict[int, float]:
        """7 天基线 0.4 + 最近 3 天 0.6，按各自占比，再归一。"""
        days = max(1, int(profile.get("window_days") or settings.friend_profile_days))
        recent_days = max(1, int(settings.friend_profile_recent_days))
        total = max(1, int(profile.get("total") or 0))
        recent_total = max(0, int(profile.get("recent_total") or 0))
        hist = profile.get("hour_hist") or {}
        recent = profile.get("recent_hist") or {}
        recent_share = min(0.95, recent_total / max(total, recent_total))
        out: dict[int, float] = {}
        for hour in range(HOURS):
            base = float(hist.get(str(hour), 0)) / total
            if recent_total:
                rec = float(recent.get(str(hour), 0)) / recent_total
            else:
                rec = base
            w = (1 - recent_share) * base + recent_share * rec
            # 样本很小的格子不当作结论
            if int(hist.get(str(hour), 0)) < 5 and int(recent.get(str(hour), 0)) < 5:
                w *= 0.5
            out[hour] = w
        s = sum(out.values()) or 1.0
        return {hour: value / s for hour, value in out.items()}

    def block(self, uid: int, now: datetime | None = None) -> str:
        if not settings.friend_profile_enabled:
            return ""
        now = now or datetime.now()
        profile = self.store.friend_profile(int(uid))
        if profile is None or int(profile.get("total") or 0) <= 0:
            return ""
        total = int(profile.get("total") or 0)
        if total < int(settings.friend_profile_min_samples):
            return (
                f"关于他的作息，你还只有 {total} 条聊天记录，样本太少。"
                "不要猜他几点睡、几点起，也不要替他定作息。"
            )
        weights = self._weights(profile)
        top = sorted(weights.items(), key=lambda pair: pair[1], reverse=True)[:4]
        hour = now.hour
        hist = profile.get("hour_hist") or {}
        seen = int(hist.get(str(hour), 0))
        pct = _pct(seen, total)
        night = sum(float(hist.get(str(h), 0)) for h in (22, 23, 0, 1))
        morning = sum(float(hist.get(str(h), 0)) for h in range(7, 10))
        lines = [
            "时间：你们用的是同一条时间线（本机时钟），不要假设他在别的时区。",
            f"他的聊天记录（近 {int(profile.get('window_days') or 7)} 天，{total} 条）："
            f"最常出现的是 {_fmt_hours(top[:3])}。",
            f"分布：22–01 点占 {_pct(int(night), total)}%，07–09 点占 {_pct(int(morning), total)}%。",
            f"此刻 {hour:02d} 点：在这些记录里他出现过 {seen} 次（{pct}%）。"
            f"{'几乎没出现过' if pct < 2 else '有一定出现' if pct < 15 else '常出现'}。",
            "注意：这只是聊天记录，不代表他的作息。"
            "不要据此断言他在睡、在半夜、该睡了；可以问，或者只说你自己在做什么。",
        ]
        return "\n".join(lines)

    def status(self, uid: int | None = None) -> dict[str, Any]:
        if uid:
            profile = self.store.friend_profile(int(uid))
            return {
                "enabled": bool(settings.friend_profile_enabled),
                "profile": profile,
                "stale": self.stale(profile),
                "block": self.block(int(uid)),
                "stats": self.stats,
            }
        return {
            "enabled": bool(settings.friend_profile_enabled),
            "profiles": self.store.friend_profiles(),
            "stats": self.stats,
        }
