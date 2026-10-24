"""主动性 v2（P0）：意图池 + λ 节流。

设计见 docs/INITIATIVE.md。P0 只做：
- 收集候选意图（thread / content / life / impulse）
- 打分、节流（λ → 15 分钟累积风险）、护栏
- 命中后让模型写成一句话并发出去，全过程可解释

默认关闭（PROACTIVE_V2_ENABLED=0），灰度名单 PROACTIVE_V2_USERS。
"""

from __future__ import annotations

import hashlib
import logging
import math
import random
import re
import time
from datetime import datetime
from typing import Any

from . import personas
from .config import settings
from .store import Store

log = logging.getLogger("qqbot.initiative")

KIND_BASE = {
    "thread": 0.75,
    "content": 0.60,
    "life": 0.55,
    "share": 0.50,
    "impulse": 0.45,
    "memory": 0.35,
}

STAGE_LAMBDA = {"生分": 0.2, "客气": 0.3, "熟络": 0.8, "亲近": 1.2, "黏人": 1.5}
IMPULSE_CAP = {"生分": 0, "客气": 0, "熟络": 1, "亲近": 1, "黏人": 2}

BLACKLIST = re.compile(
    r"^\s*(在吗|在么|在不在|干嘛呢|在干嘛|想我了吗|睡了吗|忙吗)[。.!！?？~～… ]*\s*$"
)
THREAD_HINTS = ("答应", "说好", "回来", "告诉我", "等我", "下次", "没聊完", "别忘了", "记着")
SHARE_HINTS = ("桂花", "下雨", "雨", "晚霞", "月亮", "猫", "花", "街", "阳光", "咖啡", "雪")

SPEAK_SYSTEM = """你要主动给他发一条消息。要求：
- 就一句，不超过 30 个字，用「我」对「你」说；
- 必须有一个具体的、此刻的由头（你正在做什么、想到什么、什么感觉），不要空泛的问候；
- 下面会给一段"背景"，那是已经发生的事，**不要在话里复述它**，也不要出现"她/他"第三人称；
- 不要说"在吗/干嘛呢/想我了吗"这种没有出处的话；
- 不要索取回应，不要问他为什么不理你，不要连续追问；
- 直接输出这句话本身，不要引号，不要解释。

好例子：刚把稿子翻到最后一页，忽然想听你说句话。
好例子：外面雨下大了，你那边呢。
坏例子：她笑着打趣说那可要看着。"""


class Initiative:
    def __init__(
        self,
        store: Store,
        brain: Any,
        actions: Any,
        *,
        mood: Any | None = None,
        presence: Any | None = None,
        life: Any | None = None,
        ob: Any | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.store = store
        self.brain = brain
        self.actions = actions
        self.mood = mood
        self.presence = presence
        self.life = life
        self.ob = ob
        self.rng = rng or random.Random()
        self.stats = {
            "ticks": 0,
            "candidates": 0,
            "fired": 0,
            "skipped": 0,
            "errors": 0,
            "last_fired_at": None,
            "last_reason": "",
        }

    # ---------------------------------------------------------------- 基础
    @property
    def enabled(self) -> bool:
        return bool(settings.proactive_v2_enabled)

    @property
    def users(self) -> list[int]:
        return [int(u) for u in settings.proactive_v2_users if str(u).strip()]

    def _p(self) -> str:
        return personas.current()

    def _relationship(self, uid: int) -> dict[str, Any]:
        try:
            return self.store.relationship(uid, persona=self._p()) or {}
        except Exception:  # noqa: BLE001
            return {}

    def _stage(self, uid: int) -> str:
        return str(self._relationship(uid).get("stage") or "客气")

    def _warmth(self, uid: int) -> float:
        try:
            return float(self._relationship(uid).get("warmth") or 20)
        except Exception:  # noqa: BLE001
            return 20.0

    def _recent_out(self, uid: int, limit: int = 10) -> list[str]:
        try:
            rows = self.store.messages(user_id=uid, direction="out", limit=limit)
        except Exception:  # noqa: BLE001
            return []
        out: list[str] = []
        for row in rows:
            text = row.get("text") or ""
            if not text:
                segs = row.get("segments") or []
                if isinstance(segs, list):
                    text = "".join(
                        str((s.get("data") or {}).get("text") or "")
                        for s in segs
                        if isinstance(s, dict) and s.get("type") == "text"
                    )
            if text:
                out.append(str(text))
        return out

    @staticmethod
    def _similar(a: str, b: str) -> float:
        import difflib

        return difflib.SequenceMatcher(None, a, b).ratio()

    # ---------------------------------------------------------------- 意图
    def _proposals(self, uid: int) -> list[dict[str, Any]]:
        """从现有状态里收集候选意图（P0：thread / content / life / impulse）。"""
        out: list[dict[str, Any]] = []
        world = self._stage(uid)

        # thread：最近事件里没聊完的线
        try:
            for ev in self.store.events(user_id=uid, limit=8, persona=self._p()):
                summary = str(ev.get("summary") or "").strip()
                if summary and any(hint in summary for hint in THREAD_HINTS):
                    out.append(
                        {
                            "kind": "thread",
                            "content": summary[:80],
                            "source": f"event:{ev.get('id')}",
                        }
                    )
                    break
        except Exception:  # noqa: BLE001
            pass

        # life / content：她今天生活线里刚发生的事
        try:
            day = datetime.now().strftime("%Y-%m-%d")
            for item in reversed(self.store.life_log(day=day, limit=6, persona=self._p())):
                text = str(item.get("content") or "").strip()
                if not text:
                    continue
                out.append(
                    {
                        "kind": "life" if item.get("kind") in ("event", "scene") else "content",
                        "content": text[:80],
                        "source": f"life:{item.get('id')}",
                    }
                )
                break
        except Exception:  # noqa: BLE001
            pass

        # share：生活线里出现「想给他看」的画面
        try:
            day = datetime.now().strftime("%Y-%m-%d")
            for item in reversed(self.store.life_log(day=day, limit=6, persona=self._p())):
                text = str(item.get("content") or "").strip()
                if text and any(word in text for word in SHARE_HINTS):
                    out.append(
                        {
                            "kind": "share",
                            "content": f"想给他看：{text[:50]}",
                            "source": f"share:{item.get('id')}",
                        }
                    )
                    break
        except Exception:  # noqa: BLE001
            pass

        # memory：很久以前的事，低频想起
        try:
            last_memory = float(self.store.get_kv(f"initiative.memory_at.{uid}") or 0)
            if time.time() - last_memory > int(settings.initiative_memory_days) * 86400:
                old = self.store.random_memory(uid, persona=self._p())
                if old:
                    out.append(
                        {
                            "kind": "memory",
                            "content": f"想起以前他说过：{str(old.get('content') or '')[:50]}",
                            "source": f"memory:{old.get('id')}",
                        }
                    )
        except Exception:  # noqa: BLE001
            pass

        # impulse：情绪低落 / 刚被吵醒 / 夜里睡不着
        try:
            snap = self.mood.snapshot() if self.mood else {}
            valence = float(snap.get("valence") or 0.5)
            if valence < 0.34:
                out.append(
                    {
                        "kind": "impulse",
                        "content": "心里有点闷，想找他说句话",
                        "source": "mood",
                    }
                )
            hour = datetime.now().hour
            if (hour >= 23 or hour < 3) and valence < 0.5:
                out.append(
                    {
                        "kind": "impulse",
                        "content": "有点睡不着，想问他睡了没",
                        "source": "clock",
                    }
                )
        except Exception:  # noqa: BLE001
            pass

        if world in ("生分", "客气"):
            out = [i for i in out if i["kind"] != "impulse"]

        # 去重：同一句话 7 天内发过就不再提
        fresh: list[dict[str, Any]] = []
        for item in out:
            digest = hashlib.md5(item["content"].encode("utf-8")).hexdigest()
            if self.store.initiative_seen(digest, days=7, persona=self._p()):
                continue
            item["digest"] = digest
            fresh.append(item)
        return fresh

    def _score(self, item: dict[str, Any], uid: int) -> float:
        base = KIND_BASE.get(item["kind"], 0.4)
        warmth = self._warmth(uid)
        mood = 0.0
        try:
            snap = self.mood.snapshot() if self.mood else {}
            mood = max(-0.15, min(0.15, (0.5 - abs(float(snap.get("valence") or 0.6) - 0.6)) * 0.3))
        except Exception:  # noqa: BLE001
            pass
        fatigue = 0.1 * self.store.initiatives_fired_today(uid, persona=self._p())
        return round(base + (warmth - 35) / 400 + mood - fatigue, 4)

    # ---------------------------------------------------------------- 节流
    def _hour_factor(self, uid: int) -> float:
        hour = datetime.now().hour
        if hour < 7 or hour >= 24:
            return 0.1
        try:
            profile = self.store.friend_profile(uid)
        except Exception:  # noqa: BLE001
            profile = None
        if not profile:
            return 1.0 if 8 <= hour <= 23 else 0.4
        import json

        try:
            hist = json.loads(profile.get("hour_hist") or "{}")
            total = max(1, sum(int(v) for v in hist.values()))
            share = int(hist.get(str(hour), 0)) / total
        except Exception:  # noqa: BLE001
            return 0.6
        if share >= 0.05:
            return 1.0
        if share >= 0.02:
            return 0.5
        return 0.15

    def _unread_penalty(self, uid: int) -> tuple[float, int]:
        """他最近两次主动都没回 → 系数 0.3、连续未回次数。"""
        try:
            rows = self.store.initiatives(user_id=uid, status="fired", limit=2, persona=self._p())
        except Exception:  # noqa: BLE001
            return 1.0, 0
        streak = 0
        factor = 1.0
        for row in rows:
            fired_at = float(row.get("fired_at") or 0)
            last_in = self.store.last_message_at(user_id=uid, direction="in") or 0
            if last_in > fired_at:
                break
            streak += 1
            factor *= 0.3
        return factor, streak

    def _warmth_factor(self, uid: int) -> float:
        warmth = self._warmth(uid)
        gain = float(settings.initiative_warmth_gain)
        return max(0.6, min(1.4, 1 + (warmth - 50) / 125 * gain))

    def _tone_block(self, uid: int) -> str:
        rel = self._relationship(uid)
        stage = str(rel.get("stage") or "客气")
        tension = float(rel.get("tension") or 0)
        if tension > 60:
            return "你们现在还在别扭，话说得少一点、客气一点，不撒娇、不追问。"
        return {
            "生分": "你们还不太熟，说话客气、有分寸，不要表现得黏人。",
            "客气": "你们是普通朋友，轻松自然就好，不要过度亲昵。",
            "熟络": "你们挺熟的，可以开玩笑、可以随口吐槽，不用太客气。",
            "亲近": "你们很亲近，可以有点小黏、有点撒娇，但别腻。",
            "黏人": "你是会黏他的，可以直说想他，但别追问、别索取回应。",
        }.get(stage, "自然一点就好。")

    def _backoff_until(self, uid: int) -> float:
        try:
            return float(self.store.get_kv(f"initiative.backoff.{uid}") or 0)
        except Exception:  # noqa: BLE001
            return 0.0

    def _lambda(self, uid: int) -> float:
        stage = self._stage(uid)
        base = STAGE_LAMBDA.get(stage, 0.3)
        factor = self._hour_factor(uid)
        unread, streak = self._unread_penalty(uid)
        mood = 1.0
        try:
            snap = self.mood.snapshot() if self.mood else {}
            if snap.get("episode"):
                mood = 0.7
        except Exception:  # noqa: BLE001
            pass
        return max(0.0, base * factor * unread * mood * self._warmth_factor(uid))

    def _guards(self, uid: int) -> tuple[bool, str]:
        if not self.enabled:
            return False, "开关未打开"
        if uid not in self.users:
            return False, "不在灰度名单"
        if not bool(getattr(self.ob, "connected", True)):
            return False, "网关离线"
        fired_today = self.store.initiatives_fired_today(uid, persona=self._p())
        if fired_today >= int(settings.initiative_daily_max):
            return False, f"今天已发 {fired_today} 条（上限 {settings.initiative_daily_max}）"
        last_at = self.store.initiative_last_fired_at(uid, persona=self._p())
        if last_at and time.time() - last_at < int(settings.initiative_cooldown_seconds):
            left = int((int(settings.initiative_cooldown_seconds) - (time.time() - last_at)) / 60)
            return False, f"冷却中（还剩 {left} 分钟）"
        backoff_until = self._backoff_until(uid)
        if backoff_until > time.time():
            left = int(backoff_until - time.time())
            left_text = f"{left // 3600} 小时" if left >= 3600 else f"{max(1, left // 60)} 分钟"
            return False, f"被冷落后的静默期（还剩 {left_text}）"
        _, streak = self._unread_penalty(uid)
        if streak >= 2:
            self.store.set_kv(f"initiative.backoff.{uid}", time.time() + int(settings.initiative_backoff_days) * 86400)
            return False, f"连续两条没回，静默 {settings.initiative_backoff_days} 天"
        hour = datetime.now().hour
        if hour < 7:
            return False, "深夜不找他"
        stage = self._stage(uid)
        impulse_cap = int(settings.initiative_impulse_daily_max) if stage not in IMPULSE_CAP else IMPULSE_CAP[stage]
        impulse_sent = self.store.initiatives_fired_today(uid, kind="impulse", persona=self._p())
        if impulse_sent >= impulse_cap:
            return False, "情绪类配额用完了"
        return True, ""

    # ---------------------------------------------------------------- 生成
    async def _speak(self, item: dict[str, Any], uid: int, name: str) -> str | None:
        blocks: list[str] = []
        try:
            if self.presence:
                block = self.presence.context_block()
                if block:
                    blocks.append(block)
            if self.mood:
                blocks.append(self.mood.prompt_block())
        except Exception:  # noqa: BLE001
            pass
        blocks.append(f"现在：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
        blocks.append(f"对方：{name or uid}")
        blocks.append(self._tone_block(uid))
        blocks.append(f"背景（已经发生的事，别复述，只当作你现在想说话的由头）：{item['content']}")
        msgs = [
            {"role": "system", "content": self.brain.persona()},
            {"role": "system", "content": SPEAK_SYSTEM},
            {"role": "system", "content": "\n\n".join(blocks)},
            {"role": "user", "content": "写这一句。"},
        ]
        try:
            out = await self.brain.complete(msgs, temperature=0.9, max_tokens=120)
        except Exception as exc:  # noqa: BLE001
            self.stats["errors"] += 1
            log.warning("主动消息生成失败：%s", exc)
            return None
        text = " ".join((out.get("text") or "").strip().strip("「」\"'").split())
        if not text:
            return None
        if BLACKLIST.match(text):
            log.info("主动消息被黑名单拦下：%r", text)
            return None
        if re.search(r"(^|[，。！？；])她|[，。！？；]他(?!们)", text):
            log.info("主动消息里出现第三人称，丢弃：%r", text)
            return None
        for old in self._recent_out(uid, 10):
            if self._similar(text, old) > float(settings.initiative_repeat_threshold):
                log.info("主动消息与最近说过的话太像，丢弃：%r", text)
                return None
        return text[:60]

    # ---------------------------------------------------------------- 主循环
    async def tick(
        self, *, force: bool = False, dry_run: bool = False, uid: int | None = None
    ) -> dict[str, Any]:
        self.stats["ticks"] += 1
        if not self.enabled and not force:
            return {"skipped": "disabled"}
        targets = [uid] if uid else self.users
        results: list[dict[str, Any]] = []
        for target in targets:
            ok, reason = self._guards(target)
            if not ok and not (force and dry_run):
                self.stats["skipped"] += 1
                self.stats["last_reason"] = reason
                results.append({"uid": target, "skipped": reason})
                continue
            proposals = self._proposals(target)
            self.stats["candidates"] = len(proposals)
            if not proposals:
                self.stats["skipped"] += 1
                self.stats["last_reason"] = "没有想说的话"
                results.append({"uid": target, "skipped": "没有想说的话"})
                continue
            for item in proposals:
                item["score"] = self._score(item, target)
            item = max(proposals, key=lambda i: float(i["score"]))
            lam = self._lambda(target)
            hazard = 1 - math.exp(-lam * 15 / 1440) if lam else 0.0
            roll = self.rng.random()
            if not force and roll > hazard:
                self.store.add_initiative(
                    user_id=target,
                    kind=item["kind"],
                    content=item["content"],
                    source=item.get("source", ""),
                    score=item["score"],
                    persona=self._p(),
                    status="pending",
                    reason=f"概率未命中（λ={lam:.2f} hazard={hazard:.3f}）",
                )
                results.append(
                    {"uid": target, "skipped": f"概率未命中 hazard={hazard:.3f}", "lambda": round(lam, 3)}
                )
                continue
            name = str(target)
            try:
                name = str(self.store.recent_sender_names(1).get(target) or target)
            except Exception:  # noqa: BLE001
                pass
            text = await self._speak(item, target, name)
            if not text:
                results.append({"uid": target, "skipped": "生成失败或不合适"})
                continue
            if dry_run:
                results.append(
                    {"uid": target, "dry_run": True, "kind": item["kind"], "text": text, "lambda": round(lam, 3)}
                )
                continue
            try:
                await self.actions.send_text("private", target, text)
            except Exception as exc:  # noqa: BLE001
                self.stats["errors"] += 1
                log.warning("主动消息发送失败：%s", exc)
                results.append({"uid": target, "error": str(exc)})
                continue
            self.store.add_initiative(
                user_id=target,
                kind=item["kind"],
                content=item["content"],
                source=item.get("source", ""),
                score=item["score"],
                persona=self._p(),
                status="fired",
                reason="已发送",
                fired_at=time.time(),
            )
            if item["kind"] == "memory":
                self.store.set_kv(f"initiative.memory_at.{target}", time.time())
            self.stats["fired"] += 1
            self.stats["last_fired_at"] = time.time()
            self.store.audit("initiative", "initiative.send", {"uid": target, "kind": item["kind"]}, {"text": text}, True)
            results.append({"uid": target, "sent": text, "kind": item["kind"]})
        return {"results": results, "stats": dict(self.stats)}

    def status(self) -> dict[str, Any]:
        users: list[dict[str, Any]] = []
        for uid in self.users:
            ok, reason = self._guards(uid)
            users.append(
                {
                    "uid": uid,
                    "stage": self._stage(uid),
                    "warmth": round(self._warmth(uid), 1),
                    "lambda": round(self._lambda(uid), 3),
                    "can_fire": ok,
                    "reason": reason,
                    "fired_today": self.store.initiatives_fired_today(uid, persona=self._p()),
                    "impulse_today": self.store.initiatives_fired_today(uid, kind="impulse", persona=self._p()),
                    "warmth_factor": round(self._warmth_factor(uid), 3),
                    "backoff_until": self._backoff_until(uid),
                }
            )
        return {
            "enabled": self.enabled,
            "users": users,
            "daily_max": settings.initiative_daily_max,
            "cooldown_seconds": settings.initiative_cooldown_seconds,
            "impulse_default_cap": settings.initiative_impulse_daily_max,
            "stats": dict(self.stats),
        }
