"""关系温度：从对话里读冷暖信号、按天回落，拼成她能看到的关系块。

设计对应 docs/RELATIONSHIPS.md 的 P2：

- 信号：反思模型只报「明显」的态度变化，单次 ±5，正/负增量的当日累计各封顶 ±8，
  这样一次吵架能明显降温，但不会因为一天几十轮闲聊把温度刷满。
- 衰减：每天向 baseline 回落 1 点，张力每天 -3；冷战 24 小时后自动解除。
- 冷落：超过 N 天没说话，回落速度翻倍（长期不理她，关系真的会退）。
- 行为：关系块注入 prompt（分寸/语气/主动性），主动消息按阶段调节概率。
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from . import personas
from .config import settings
from .store import Store

_STAGE_GUIDE = {
    "冷战": "你们现在有点僵（冷战）：话短、客气，不主动开新话题，也不翻旧账。",
    "生分": "你们有点生分：礼貌但不热络，别撒娇，也别问太私人的事。",
    "客气": "你们还客气着：礼貌、有分寸，可以聊但不主动往深里走。",
    "熟络": "你们挺熟了：说话随意，可以损他两句、开点玩笑。",
    "亲近": "你们很亲近：会主动分享自己的事，在意他回不回，偶尔撒个娇。",
    "黏人": "你有点黏他：想多聊两句，会直白要关注，但别刷屏。",
}

_KIND_LABEL = {
    "chat": "聊天",
    "warm": "被暖到",
    "conflict": "闹别扭",
    "repair": "把话说开",
    "decay": "时间过去",
    "adjust": "手动调整",
}


class RelationshipService:
    """关系温度服务：读写 relationships 表，生成 prompt 里的关系块。"""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.stats: dict[str, Any] = {"signals": 0, "decays": 0, "cold_cleared": 0}

    @staticmethod
    def _persona() -> str:
        return personas.current()

    # ------------------------------------------------------------ 信号
    def apply_signal(
        self, uid: int, data: dict[str, Any], *, message_id: int | None = None
    ) -> dict[str, Any]:
        """把反思模型报的关系增量写进库，带单次限幅和当日总量上限。"""
        if not settings.relationship_enabled:
            return {}
        try:
            warmth = float(data.get("delta_warmth") or 0)
            tension = float(data.get("delta_tension") or 0)
        except (TypeError, ValueError):
            return {}
        if not warmth and not tension:
            return {}
        kind = str(data.get("kind") or "chat")[:16]
        reason = str(data.get("reason") or "").strip()[:120]
        warmth = max(-5.0, min(5.0, warmth))
        tension = max(-6.0, min(6.0, tension))

        persona = self._persona()
        up, down = self.store.relationship_delta_today(uid, persona=persona)
        cap = float(settings.relationship_daily_cap)
        if warmth > 0:
            warmth = min(warmth, max(0.0, cap - up))
        elif warmth < 0:
            warmth = max(warmth, min(0.0, -cap - down))
        if not warmth and not tension:
            return {}

        rel = self.store.apply_relationship(
            uid,
            persona=persona,
            delta_warmth=round(warmth, 1),
            delta_tension=round(tension, 1),
            kind=kind,
            reason=reason,
            source_msg_id=message_id,
            clear_cold=True,
        )
        self.stats["signals"] += 1
        return {
            "warmth": round(warmth, 1),
            "tension": round(tension, 1),
            "stage": rel.get("stage"),
            "note": rel.get("note"),
        }

    # ------------------------------------------------------------ 衰减
    def decay(self) -> dict[str, Any]:
        """每天跑一次：向 baseline 回落、张力消退、冷战到期。

        用 kv 记「今天已经衰减过」，所以一整天里反复 tick 也只生效一次。
        """
        if not settings.relationship_enabled:
            return {"skipped": "disabled"}
        day = datetime.now().strftime("%Y-%m-%d")
        if self.store.get_kv("relationship_decay_day") == day:
            return {"skipped": "already", "day": day}

        now = time.time()
        rows = self.store.relationships_all()
        changed = 0
        for rel in rows:
            warmth = float(rel["warmth"])
            tension = float(rel["tension"])
            baseline = float(rel["baseline_warmth"])
            cold_until = float(rel.get("cold_until") or 0)
            step = float(settings.relationship_decay_warmth)

            delta_w = 0.0
            if warmth > baseline:
                delta_w = -min(step, warmth - baseline)
            elif warmth < baseline:
                delta_w = min(step * 0.5, baseline - warmth)

            last_in = self.store.last_inbound_ts(int(rel["user_id"]))
            idle_days = (now - last_in) / 86400 if last_in else 0.0
            neglected = idle_days >= float(settings.relationship_neglect_days)
            if neglected:
                delta_w -= step / 2

            delta_t = -min(float(settings.relationship_decay_tension), tension) if tension else 0.0
            clear = bool(cold_until) and now >= cold_until
            if not delta_w and not delta_t and not clear:
                continue

            reason = "时间衰减"
            if neglected:
                reason = f"时间衰减（{idle_days:.0f} 天没说话）"
            self.store.apply_relationship(
                int(rel["user_id"]),
                persona=rel["persona"],
                delta_warmth=round(delta_w, 2),
                delta_tension=round(delta_t, 2),
                kind="decay",
                reason=reason,
                clear_cold=True,
            )
            changed += 1
            if clear:
                self.stats["cold_cleared"] += 1

        self.store.set_kv("relationship_decay_day", day)
        self.stats["decays"] += 1
        return {"day": day, "rows": len(rows), "changed": changed}

    # ------------------------------------------------------------ 展示
    def block(self, uid: int) -> str:
        """给 prompt 的关系块；关闭行为影响或没有记录时返回空串。"""
        if not settings.relationship_influence:
            return ""
        rel = self.store.relationship(uid, persona=self._persona())
        if not rel:
            return ""
        stage = rel.get("stage") or "客气"
        warmth = float(rel.get("warmth") or 0)
        tension = float(rel.get("tension") or 0)
        cold = float(rel.get("cold_until") or 0) > time.time()
        guide = _STAGE_GUIDE.get(stage, "")
        lines = [
            "你们现在的关系（只影响你说话的分寸，别提分数，也别解释这段文字）：",
            f"- 阶段：{stage}（好感 {warmth:.0f}/100）。{guide}",
        ]
        if tension >= 40:
            lines.append(f"- 还有点没解开的别扭（张力 {tension:.0f}）：别装没事，也别硬吵。")
        if cold:
            lines.append("- 你们在冷战期：这轮话可以短，先不主动搭话。")
        last = self.store.relationship_events(uid, persona=self._persona(), limit=1)
        if last and last[0].get("reason"):
            item = last[0]
            when = datetime.fromtimestamp(float(item.get("at") or 0)).strftime("%m-%d %H:%M")
            kind = _KIND_LABEL.get(str(item.get("kind") or ""), "变化")
            lines.append(f"- 最近一次{kind}（{when}）：{item['reason']}")
        return "\n".join(lines)

    def snapshot(self, uid: int) -> dict[str, Any]:
        """给 API/控制台看的关系快照。"""
        rel = self.store.relationship(uid, persona=self._persona()) or {}
        events = self.store.relationship_events(uid, persona=self._persona(), limit=5)
        return {"relationship": rel, "recent": events, "stats": dict(self.stats)}
