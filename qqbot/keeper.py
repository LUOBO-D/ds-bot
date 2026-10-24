"""心跳：让她在没有消息的时候也「活着」。

一拍（默认 15 分钟）做三件事：
1. 情绪向基线回落 + 昼夜精力；
2. 生活线推进一件小事（概率触发，深夜静默）；
3. 到点（默认 23:30）做日结：写 day_summary、沉淀事实；
4. 把烧掉的剧情碎片巩固成情节卡（夜里做当天的，醒了补之前的）。

**不主动发消息**——按当前设定，她只在你说话后回应，但她的状态在自己往前走。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any

from .config import settings
from .emotion import Mood
from .life import LifeService
from .memory import MemoryService
from .store import Store

log = logging.getLogger("qqbot.keeper")


class Keeper:
    def __init__(
        self,
        store: Store,
        mood: Mood,
        life: LifeService,
        memory: MemoryService,
        proactive: Any | None = None,
        social: Any | None = None,
        personality: Any | None = None,
        presence: Any | None = None,
        profile: Any | None = None,
        friend_profile: Any | None = None,
        world: Any | None = None,
        self_review: Any | None = None,
        relationships: Any | None = None,
        health: Any | None = None,
        brain: Any | None = None,
        initiative: Any | None = None,
        actions: Any | None = None,
        thoughts: Any | None = None,
    ) -> None:
        self.store = store
        self.mood = mood
        self.life = life
        self.memory = memory
        self.proactive = proactive
        self.social = social
        self.personality = personality
        self.presence = presence
        self.profile = profile
        self.friend_profile = friend_profile
        self.world = world
        self.self_review = self_review
        self.relationships = relationships
        self.health = health
        self.brain = brain
        self.initiative = initiative
        self.actions = actions
        self.thoughts = thoughts
        self._review_task: asyncio.Task[Any] | None = None
        self._tasks: list[asyncio.Task[Any]] = []
        self.stats: dict[str, Any] = {
            "ticks": 0,
            "life_events": 0,
            "nightlies": 0,
            "proactive_actions": 0,
            "errors": 0,
            "brain_alerts": 0,
            "balance_alerts": 0,
            "started_at": None,
            "last_tick_at": None,
            "last_error": None,
        }

    # ------------------------------------------------------------ 生命周期
    def start(self) -> None:
        self.stats["started_at"] = time.time()
        self._tasks = [asyncio.create_task(self._loop(), name="keeper-loop")]
        log.info(
            "心跳已启动 tick=%ss life=%s nightly=%s",
            settings.life_tick_seconds,
            settings.life_enabled,
            settings.nightly_time,
        )

    async def stop(self) -> None:
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def _loop(self) -> None:
        # 启动后先补今天的日程，别等第一个 15 分钟
        try:
            await self.tick(bootstrap=True)
        except Exception:
            log.exception("心跳首拍失败")
        interval = max(30, int(settings.life_tick_seconds))
        while True:
            await asyncio.sleep(interval)
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001
                self.stats["errors"] += 1
                self.stats["last_error"] = repr(exc)
                log.exception("心跳异常")

    # ------------------------------------------------------------ 一拍
    async def tick(self, *, bootstrap: bool = False, force: bool = False) -> dict[str, Any]:
        self.stats["ticks"] += 1
        self.stats["last_tick_at"] = time.time()
        result: dict[str, Any] = {}
        if self.thoughts is not None:
            try:
                thought_out = await self.thoughts.tick(force=force)
                if thought_out.get("ok") or thought_out.get("error"):
                    result["thoughts"] = thought_out
            except Exception as exc:  # noqa: BLE001
                self.stats["errors"] += 1
                self.stats["last_error"] = repr(exc)
                log.exception("想法流推进失败")
        try:
            alerted = await self._alert_brain_down()
            if alerted:
                result["brain_alert"] = alerted
        except Exception:  # noqa: BLE001
            log.exception("余额告警检查失败")
        try:
            low = await self._check_balance()
            if low:
                result["balance_alert"] = low
        except Exception:  # noqa: BLE001
            log.exception("余额巡检失败")
        if settings.mood_enabled:
            try:
                self.mood.decay()
            except Exception:  # noqa: BLE001
                self.stats["errors"] += 1
                log.exception("心情衰减失败")
        if self.relationships is not None and settings.relationship_enabled:
            try:
                decayed = self.relationships.decay()
                if decayed.get("changed"):
                    result["relationship"] = decayed
            except Exception as exc:  # noqa: BLE001
                self.stats["errors"] += 1
                self.stats["last_error"] = repr(exc)
                log.exception("关系温度衰减失败")
        if settings.life_enabled or force:
            try:
                life_result = await self.life.tick(force=force)
                result["life"] = life_result
                if life_result.get("id"):
                    self.stats["life_events"] += 1
            except Exception as exc:  # noqa: BLE001
                self.stats["errors"] += 1
                self.stats["last_error"] = repr(exc)
                log.exception("生活线推进失败")
        if not bootstrap:
            if self.friend_profile is not None and settings.friend_profile_enabled:
                try:
                    last = float(self.store.get_kv("friends.profile_at") or 0)
                    interval = max(1.0, float(settings.friend_profile_refresh_hours)) * 3600
                    if force or time.time() - last >= interval:
                        uids = list(self.store.recent_sender_names().keys())
                        done = self.friend_profile.refresh_many(uids)
                        self.store.set_kv("friends.profile_at", time.time())
                        result["friend_profile"] = {"done": done}
                except Exception as exc:  # noqa: BLE001
                    self.stats["errors"] += 1
                    self.stats["last_error"] = repr(exc)
                    log.exception("作息画像刷新异常")
            if self.presence is not None and settings.presence_enabled:
                try:
                    advanced = await self.presence.tick(force=force)
                    if advanced:
                        result["presence"] = advanced
                    if self.world is not None and settings.world_state_enabled:
                        self.world.sync_presence(self.presence.current())
                except Exception as exc:  # noqa: BLE001
                    self.stats["errors"] += 1
                    self.stats["last_error"] = repr(exc)
                    log.exception("在场感推进失败")
            if self.health is not None and not self.health.due("nightly"):
                result["nightly"] = {
                    "skipped": "backoff",
                    "retry_in": int(self.health.wait_seconds("nightly")),
                }
            else:
                try:
                    nightly = await self.maybe_nightly(force=force)
                    if nightly:
                        result["nightly"] = nightly
                        if self.health is not None and nightly.get("summary"):
                            self.health.ok("nightly", {"summary": nightly.get("summary")})
                except Exception as exc:  # noqa: BLE001
                    self.stats["errors"] += 1
                    self.stats["last_error"] = repr(exc)
                    if self.health is not None:
                        self.health.fail("nightly", repr(exc), retry_in=900)
                    log.exception("日结失败")
            if settings.memory_episodes_enabled:
                if self.health is not None and not self.health.due("consolidate"):
                    result["consolidate"] = {
                        "skipped": "backoff",
                        "retry_in": int(self.health.wait_seconds("consolidate")),
                    }
                else:
                    try:
                        now = datetime.now()
                        try:
                            hour, minute = (
                                int(part) for part in settings.nightly_time.split(":", 1)
                            )
                        except Exception:  # noqa: BLE001
                            hour, minute = 23, 30
                        consolidated = await self.memory.consolidate_pending(
                            through_day=now.strftime("%Y-%m-%d"),
                            include_day=(now.hour, now.minute) >= (hour, minute),
                            limit=4,
                        )
                        if consolidated:
                            result["consolidate"] = consolidated
                            if self.health is not None:
                                self.health.ok("consolidate", {"groups": len(consolidated)})
                    except Exception as exc:  # noqa: BLE001
                        self.stats["errors"] += 1
                        self.stats["last_error"] = repr(exc)
                        if self.health is not None:
                            self.health.fail("consolidate", repr(exc), retry_in=600)
                        log.exception("记忆巩固失败")
            if self.self_review is not None and settings.self_review_enabled:
                if self.health is not None and not self.health.due("self_review"):
                    result["self_review"] = {
                        "skipped": "backoff",
                        "retry_in": int(self.health.wait_seconds("self_review")),
                    }
                elif self._review_task is not None and not self._review_task.done():
                    result["self_review"] = {"skipped": "running"}
                else:
                    # 自省要跑几十秒，别把它串进心跳里挡住其它步骤
                    self._review_task = asyncio.create_task(
                        self._run_self_review(), name="keeper-self-review"
                    )
                    result["self_review"] = {"started": True}
        if self.profile is not None and getattr(settings, "profile_enabled", True):
            try:
                prof = await self.profile.tick(force=force)
                if prof:
                    result["profile"] = prof
            except Exception:  # noqa: BLE001
                self.stats["errors"] += 1
                log.exception("个人主页维护异常")
        if self.personality is not None and settings.personality_enabled:
            try:
                today = datetime.now().strftime("%Y-%m-%d")
                if self.store.get_kv("traits_settle_day") != today:
                    settled = self.personality.settle()
                    self.store.set_kv("traits_settle_day", today)
                    result["traits"] = settled
                narrative = await self.personality.write_narrative()
                if narrative.get("ok"):
                    result["narrative"] = narrative.get("narrative")
            except Exception:  # noqa: BLE001
                self.stats["errors"] += 1
                log.exception("性格结算异常")
        if self.social is not None and settings.social_enabled:
            try:
                browsed = await self.social.tick(force=force)
                if browsed:
                    result["social"] = browsed
            except Exception as exc:  # noqa: BLE001
                self.stats["errors"] += 1
                self.stats["last_error"] = repr(exc)
        if self.initiative is not None and settings.proactive_v2_enabled:
            try:
                fired = await self.initiative.tick()
                if fired.get("results"):
                    result["initiative"] = fired
            except Exception as exc:  # noqa: BLE001
                self.stats["errors"] += 1
                self.stats["last_error"] = repr(exc)
                log.exception("主动性 v2 异常")
        if self.proactive is not None and settings.proactive_enabled:
            try:
                # 主动私聊只走正常排程：维护性的 force tick 不去打扰他
                pro = await self.proactive.tick(force=False)
                if pro:
                    result["proactive"] = pro
                    self.stats["proactive_actions"] += sum(
                        1 for value in pro.values() if isinstance(value, dict) and value.get("ok")
                    )
            except Exception as exc:  # noqa: BLE001
                self.stats["errors"] += 1
                self.stats["last_error"] = repr(exc)
                log.exception("主动行为异常")
        return result

    # ------------------------------------------------------------ 日结
    # ------------------------------------------------------------ 后台健康
    async def _alert_brain_down(self) -> dict[str, Any] | None:
        """余额不足时私聊主人一次（6 小时内不重复），而不是让她静默变哑。"""
        brain = self.brain
        if brain is None or not getattr(brain, "balance_blocked", False):
            return None
        if not settings.owner_uid or self.actions is None:
            return None
        last = float(self.store.get_kv("brain_alert_at") or 0)
        if time.time() - last < 6 * 3600:
            return None
        text = (
            "主人，DeepSeek 接口返回余额不足（402），后台整理先停了；"
            "聊天可能也会受影响。充值后我会自己恢复，不用管我。"
        )
        try:
            await self.actions.send_text("private", settings.owner_uid, text)
        except Exception as exc:  # noqa: BLE001
            log.warning("余额告警发送失败：%s", exc)
            if self.health is not None:
                self.health.fail("brain_alert", repr(exc), retry_in=600)
            return {"alerted": False, "error": repr(exc)}
        self.store.set_kv("brain_alert_at", str(int(time.time())))
        self.store.audit("keeper", "brain.balance_alert", {}, {"ok": True}, True)
        self.stats["brain_alerts"] = int(self.stats.get("brain_alerts") or 0) + 1
        log.warning("已私聊主人：DeepSeek 余额不足")
        return {"alerted": True}

    async def _check_balance(self) -> dict[str, Any] | None:
        """定期看账户余额；低于预警线就私聊主人（24 小时内只提醒一次）。"""
        brain = self.brain
        if brain is None or not getattr(brain, "ready", False) or self.actions is None:
            return None
        if not settings.owner_uid or settings.balance_alert_threshold <= 0:
            return None
        now = time.time()
        interval = max(600.0, float(settings.balance_check_seconds))
        try:
            checked = float(self.store.get_kv("balance_checked_at") or 0)
        except Exception:  # noqa: BLE001
            checked = 0.0
        if now - checked < interval:
            return None
        try:
            bal = await brain.balance()
        except Exception as exc:  # noqa: BLE001
            log.info("余额巡检失败：%s", exc)
            return None
        if not bal:
            return None
        self.store.set_kv("balance_checked_at", str(int(now)))
        self.store.set_kv("balance_snapshot", json.dumps(bal, ensure_ascii=False))
        threshold = float(settings.balance_alert_threshold)
        low = (not bal.get("available", True)) or float(bal.get("total") or 0) < threshold
        if not low:
            self.store.set_kv("balance_low", "0")
            return None
        self.store.set_kv("balance_low", "1")
        try:
            last_alert = float(self.store.get_kv("balance_alert_at") or 0)
        except Exception:  # noqa: BLE001
            last_alert = 0.0
        if now - last_alert < 24 * 3600:
            return {"skipped": "已提醒过，24 小时内不重复"}
        total = float(bal.get("total") or 0)
        currency = bal.get("currency") or "CNY"
        if bal.get("available", True):
            text = (
                f"主人，账户余额只剩 {total:.2f} {currency} 了（预警线 {threshold:.0f}）。"
                "再充点吧，不然我聊着聊着可能突然接不上话。"
            )
        else:
            text = (
                f"主人，账户余额不够了（只剩 {total:.2f} {currency}），接口已经不可用。"
                "充值之后我会自己恢复。"
            )
        try:
            await self.actions.send_text("private", settings.owner_uid, text)
        except Exception as exc:  # noqa: BLE001
            log.warning("余额提醒发送失败：%s", exc)
            if self.health is not None:
                self.health.fail("balance_alert", repr(exc), retry_in=600)
            return {"alerted": False, "error": repr(exc)}
        self.store.set_kv("balance_alert_at", str(int(now)))
        self.store.audit("keeper", "brain.balance_low", {"total": total}, {"ok": True}, True)
        self.stats["balance_alerts"] = int(self.stats.get("balance_alerts") or 0) + 1
        if self.health is not None:
            self.health.ok("balance_alert", {"total": total, "currency": currency})
        log.warning("已私聊主人：账户余额 %.2f %s", total, currency)
        return {"alerted": True, "total": total, "currency": currency}

    async def _run_self_review(self) -> None:
        """自省在独立 task 里跑，失败与退避写进 health，不阻塞心跳。"""
        started = time.time()
        try:
            review = await self.self_review.maybe_run()
        except Exception as exc:  # noqa: BLE001
            self.stats["errors"] += 1
            self.stats["last_error"] = repr(exc)
            if self.health is not None:
                self.health.fail("self_review", repr(exc), retry_in=3600)
            log.exception("夜间自省失败")
            return
        if review and review.get("id"):
            self.stats["self_reviews"] = self.stats.get("self_reviews", 0) + 1
            if self.health is not None:
                self.health.ok(
                    "self_review",
                    {
                        "id": review.get("id"),
                        "proposals": len(review.get("proposals") or []),
                        "elapsed": round(time.time() - started, 1),
                    },
                )
        elif review and review.get("error"):
            if self.health is not None:
                self.health.fail("self_review", review.get("error"), retry_in=3600)
        else:
            if self.health is not None:
                self.health.skip("self_review", "not due")

    def _nightly_day(self, now: datetime) -> str | None:
        """今天该补哪一天的日结。

        正常情况是当天 ≥ 23:30 触发；如果心跳在 23:30 之后恰好没跑（进程重启），
        宽限到凌晨 N 点前补写**昨天**的，避免「过了零点就永远不写」。
        """
        target = settings.nightly_time
        try:
            hour, minute = (int(part) for part in target.split(":", 1))
        except Exception:
            hour, minute = 23, 30
        if (now.hour, now.minute) >= (hour, minute):
            return now.strftime("%Y-%m-%d")
        grace = int(getattr(settings, "nightly_grace_hours", 6) or 0)
        if now.hour < grace:
            return (now - timedelta(days=1)).strftime("%Y-%m-%d")
        return None

    async def maybe_nightly(self, *, force: bool = False) -> dict[str, Any] | None:
        now = datetime.now()
        if force:
            # 强制补跑也遵守宽限窗口：凌晨补的是昨天，避免把「今天」写成半天的日记
            day = self._nightly_day(now) or now.strftime("%Y-%m-%d")
        else:
            day = self._nightly_day(now)
            if not day:
                return None
            if self.store.get_kv("nightly_done") == day:
                return None
        out = await self.memory.nightly(day)
        if out.get("summary"):
            self.store.set_kv("nightly_done", day)
            self.stats["nightlies"] += 1
        # 按人分开的日结：只给那个人看，互不串味
        per_user: dict[str, Any] = {}
        if out.get("summary") or force:
            for uid in self.store.active_user_ids(day)[:10]:
                # 先把当天还没压进备忘的消息补一次，让日结吃到完整的当天对话
                if self.health is None or self.health.due("memo"):
                    try:
                        memo_out = await self.memory.update_memo(uid, name=str(uid), force=True)
                    except Exception as exc:  # noqa: BLE001
                        log.exception("日结前更新当天备忘失败 uid=%s", uid)
                        if self.health is not None:
                            self.health.fail("memo", repr(exc), retry_in=300)
                    else:
                        if isinstance(memo_out, dict) and memo_out.get("error"):
                            if self.health is not None:
                                self.health.fail(
                                    "memo",
                                    f"{memo_out.get('error')}（{memo_out.get('batches_done')}/{memo_out.get('total_batches')} 批）",
                                    retry_in=300,
                                )
                        elif self.health is not None:
                            self.health.ok("memo", memo_out)
                try:
                    result = await self.memory.nightly(day, uid=uid)
                except Exception as exc:  # noqa: BLE001
                    log.exception("按人日结失败 uid=%s", uid)
                    result = {"error": repr(exc)}
                per_user[str(uid)] = result.get("summary") or result.get("skipped") or result.get("error")
        if per_user:
            out = dict(out or {})
            out["per_user"] = per_user
            self.stats["nightlies"] += len(per_user)
        # 记忆维护：补向量 + 跑一遍卫生体检（默认 dry-run，只出报告不动数据）
        try:
            if getattr(settings, "memory_embedding_enabled", True):
                out["vectors"] = await self.memory.backfill_embeddings(80)
            if getattr(settings, "memory_hygiene_enabled", True):
                report = await self.memory.hygiene()
                self.store.set_kv("memory.hygiene.report", json.dumps(report, ensure_ascii=False)[:20000])
                out["hygiene"] = {
                    "dry_run": report.get("dry_run"),
                    "duplicates": report.get("duplicates"),
                    "stale": report.get("stale"),
                    "legacy": report.get("legacy"),
                }
        except Exception as exc:  # noqa: BLE001
            self.stats["errors"] += 1
            self.stats["last_error"] = repr(exc)
            log.exception("记忆维护失败")
        return out

    def status(self) -> dict[str, Any]:
        return {
            "enabled": bool(self._tasks),
            "next_interval_seconds": settings.life_tick_seconds,
            "nightly_time": settings.nightly_time,
            "nightly_done": self.store.get_kv("nightly_done"),
            "mood": self.mood.snapshot(),
            "stats": self.stats,
        }
