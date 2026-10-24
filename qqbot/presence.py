"""在场感：她此刻在哪里、在做什么。

生活线回答「今天」，presence 回答「现在」：
- keeper 每 15 分钟推进一次（到点 / 过期 / 强制）；
- 生成时只用「今天的日程 + 最近的生活事件 + 心情 + 现在时间」，禁止编造人名地名；
- 聊天时注入两段：她此刻的状态、以及和他的时间距离。
"""

from __future__ import annotations

import json
import logging
import random
import re
import time
from datetime import datetime
from typing import Any

from .config import settings

log = logging.getLogger("qqbot.presence")

PRESENCE_SYSTEM = """你是「{name}」这一刻状态的生成器，只输出 JSON，不要多余文字。

依据：她今天的日程、最近发生的日常小事、现在的时间、她此刻的心情。

输出格式：
{{"place":"具体到房间/街区，如 书房 / 厨房 / 地铁上 / 楼下便利店",
 "doing":"进行时的一句话，带手头进度，如 在改第二版的序，改到第三段",
 "progress":0-100 的整数（只在做有进度的事时给，如改稿/校对/做饭；闲散、休息、睡觉给 0~15）,
 "energy":"专注|闲散|忙|困|累 其中一个",
 "interrupt":"被人突然叫住时说的第一句话，20 字以内，口语",
 "minutes_left":5-90 的整数}}

规则：
- 只能用到她日程/生活事件里出现过的东西和通用常识，不编具体人名、路名、店名。
- 地点和时间要合理：上个状态在书房，不会十分钟后就在外地。
- 晚上 23 点后偏安静；夜里 0-7 点默认在睡。
- 语气是她的口吻，不要写「作为一个 AI」。"""


def _parse_json(text: str) -> dict[str, Any]:
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        return {}
    try:
        data = json.loads(match.group(0))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


class Presence:
    def __init__(self, store: Any, *, brain: Any, mood: Any | None = None, life: Any | None = None) -> None:
        self.store = store
        self.brain = brain
        self.mood = mood
        self.life = life
        self.stats = {"ticks": 0, "generated": 0, "stayed": 0, "fallbacks": 0, "errors": 0, "last_error": None}

    @property
    def enabled(self) -> bool:
        return bool(settings.presence_enabled)

    def _persona(self) -> str:
        from . import personas

        return personas.current()

    @staticmethod
    def _today() -> str:
        return datetime.now().strftime("%Y-%m-%d")

    def current(self) -> dict[str, Any] | None:
        return self.store.current_presence(persona=self._persona(), day=self._today())

    # ------------------------------------------------------------------ 推进
    async def tick(self, *, force: bool = False) -> dict[str, Any]:
        if not self.enabled:
            return {"skipped": "disabled"}
        now = time.time()
        cur = self.current()
        if cur and not force and now < float(cur.get("until") or 0):
            # 睡觉/被吵醒是粘性状态：只要没过期就保持，别让 15 分钟一次的心跳把它改成「洗碗/收拾」
            sticky = str(cur.get("source") or "") in ("night", "wake")
            if sticky or random.random() < float(settings.presence_stay_probability):
                self.stats["stayed"] += 1
                return {"stayed": True, "place": cur.get("place"), "doing": cur.get("doing")}

        day = self._today()
        hour = datetime.now().hour
        if settings.presence_night_sleep and 0 <= hour < 7:
            data = {
                "place": "卧室",
                "doing": "睡得正沉，手机放在床头",
                "progress": 0,
                "energy": "困",
                "interrupt": "……嗯？（迷迷糊糊）",
                "minutes_left": 60,
            }
            return self._save(data, source="night")

        payload = self._payload(day, cur)
        try:
            out = await self.brain.complete(
                [
                    {"role": "system", "content": PRESENCE_SYSTEM.replace("{name}", self._name())},
                    {"role": "user", "content": payload},
                ],
                temperature=0.8,
                max_tokens=260,
                model=settings.background_model or None,
            )
            data = _parse_json(out.get("text") or "")
        except Exception as exc:  # noqa: BLE001
            self.stats["errors"] += 1
            self.stats["last_error"] = repr(exc)
            log.warning("在场状态生成失败，用兜底：%s", exc)
            data = {}

        if not str(data.get("doing") or "").strip():
            data = self._fallback(day, cur)
            self.stats["fallbacks"] += 1
            source = "fallback"
        else:
            source = "life"
        self.stats["ticks"] += 1
        return self._save(data, source=source)

    def _name(self) -> str:
        from . import personas

        return personas.name(self._persona()) or "她"

    def _payload(self, day: str, cur: dict[str, Any] | None) -> str:
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        plan = ""
        events = ""
        mood = ""
        if self.life is not None:
            try:
                plan = json.dumps(self.life.plan_of(day) or {}, ensure_ascii=False)[:900]
            except Exception:  # noqa: BLE001
                plan = ""
            try:
                rows = self.store.life_log(day=day, kind="event", limit=4, persona=self._persona())
                events = "\n".join(f"- {row.get('content') or ''}" for row in rows)[:900]
            except Exception:  # noqa: BLE001
                events = ""
        if self.mood is not None:
            try:
                snap = self.mood.snapshot()
                mood = f"{snap.get('label')}（{snap.get('note') or ''}）"
            except Exception:  # noqa: BLE001
                mood = ""
        last = ""
        if cur:
            last = (
                f"上一个状态：{cur.get('place')}，{cur.get('doing')}，"
                f"进度 {cur.get('progress')}%，精力 {cur.get('energy')}"
            )
        return (
            f"现在：{now}\n她今天的日程：{plan or '（还没安排）'}\n"
            f"最近发生过的小事：\n{events or '- 无'}\n"
            f"此刻心情：{mood or '平静'}\n{last}\n\n请生成她此刻的状态。"
        )

    def _fallback(self, day: str, cur: dict[str, Any] | None) -> dict[str, Any]:
        plan: list[str] = []
        try:
            plan = list((self.life.plan_of(day) or {}).get("plan") or [])
        except Exception:  # noqa: BLE001
            plan = []
        doing = random.choice(plan) if plan else "在发着呆，手边放着一杯放凉的水"
        place = "书房"
        for room in ("厨房", "阳台", "卧室", "客厅"):
            if room in doing:
                place = room
                break
        return {
            "place": place,
            "doing": str(doing)[:60],
            "progress": random.randint(20, 80),
            "energy": "闲散",
            "interrupt": random.choice(["嗯？", "等一下", "怎么啦"]),
            "minutes_left": random.randint(15, 45),
        }

    def _save(self, data: dict[str, Any], *, source: str) -> dict[str, Any]:
        now = time.time()
        try:
            minutes = int(data.get("minutes_left") or 0)
        except Exception:  # noqa: BLE001
            minutes = 0
        minutes = max(int(settings.presence_min_minutes), min(int(settings.presence_max_minutes), minutes or 30))
        progress = 0
        try:
            progress = max(0, min(100, int(float(data.get("progress") or 0))))
        except Exception:  # noqa: BLE001
            progress = 0
        pid = self.store.add_presence(
            day=self._today(),
            place=str(data.get("place") or "").strip()[:24],
            doing=str(data.get("doing") or "").strip()[:120],
            progress=progress,
            energy=str(data.get("energy") or "").strip()[:12],
            interrupt=str(data.get("interrupt") or "").strip()[:40],
            until=int(now + minutes * 60),
            source=source,
            persona=self._persona(),
        )
        self.stats["generated"] += 1
        row = {"id": pid, "place": data.get("place"), "doing": data.get("doing"), "progress": progress,
               "energy": data.get("energy"), "interrupt": data.get("interrupt"),
               "until": int(now + minutes * 60), "minutes_left": minutes, "source": source}
        log.info("在场状态：%s / %s（%s%% · %s，约 %s 分钟）", row["place"], row["doing"], progress, row["energy"], minutes)
        return row

    # ------------------------------------------------------------------ 注入
    def is_stale(self) -> bool:
        """当前状态是否已过期（超过 until）。"""
        cur = self.current()
        if not cur:
            return True
        return float(cur.get("until") or 0) <= time.time()

    def context_block(self) -> str:
        cur = self.current()
        if not cur:
            return ""
        left = int((float(cur.get("until") or 0) - time.time()) // 60)
        left_text = f"，大概还要 {left} 分钟" if left > 0 else ""
        interrupt = str(cur.get("interrupt") or "").strip()
        energy = str(cur.get("energy") or "").strip()
        progress = int(cur.get("progress") or 0)
        busy = energy in ("专注", "忙") or (progress >= 20 and energy not in ("闲散", "困", "累"))
        progress_text = f"，做到 {progress}%" if busy and progress else ""
        stale_note = ""
        if float(cur.get("until") or 0) <= time.time():
            stale_note = "（这条记于刚才，已经过了一阵；真被问起，就按眼下的时辰自然接着说。）"
        lines = [
            f"现在 {datetime.now().strftime('%H:%M')}。",
            f"你此刻：在{cur.get('place') or '家里'}，{cur.get('doing') or '闲着'}"
            f"{progress_text}，精力{energy or '一般'}{left_text}。",
        ]
        if interrupt:
            lines.append(f"要是突然被人叫住，你第一句大概是「{interrupt}」这种感觉，别每次都用同一句。")
        if str(cur.get("source") or "") == "wake":
            lines.append(
                "（你刚才真的睡着了，是被这条消息震醒的。他要是问「睡了吗」，就照实说刚被吵醒；"
                "不要回答「没睡」，也不要编自己刚才在吃饭、洗碗之类的事。"
                "承认被吵醒时可以带情绪：嫌他挑这个点来、迷迷糊糊、舍不得睡、想让人哄都行。）"
            )
        lines.append("（这是你真实的状态：他问起时自然带出来，不用每条都主动报。）")
        return "\n".join(lines)

    def time_block(self, uid: int) -> str:
        if not uid:
            return ""
        start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        try:
            row = self.store.chat_presence_stats(int(uid), since=start)
        except Exception:  # noqa: BLE001
            return ""
        if not row:
            return ""
        now = time.time()
        parts = []
        last_in = row.get("last_in")
        last_out = row.get("last_out")
        if last_in:
            minutes = int((now - float(last_in)) // 60)
            parts.append("他刚发来消息" if minutes <= 1 else f"距他上一条消息 {minutes} 分钟")
        if last_out:
            minutes = int((now - float(last_out)) // 60)
            parts.append("你刚回完" if minutes <= 1 else f"距你上一条回复 {minutes} 分钟")
        count = int(row.get("n") or 0)
        if count:
            parts.append(f"今天你们聊了 {count} 条（他 {int(row.get('n_in') or 0)} / 你 {int(row.get('n_out') or 0)}）")
        if not parts:
            return ""
        return "；".join(parts) + "。\n（时间间隔可以自然利用：他隔得久，可以调侃；刚聊完，别急着问在吗。）"

    def status(self) -> dict[str, Any]:
        cur = self.current()
        return {
            "enabled": self.enabled,
            "current": cur,
            "recent": self.store.presences(limit=int(settings.presence_history), persona=self._persona()),
            "stats": self.stats,
        }

    def is_asleep(self) -> bool:
        """她现在是不是睡着（夜间状态或描述里明确在睡）。"""
        cur = self.current()
        if not cur:
            return False
        if str(cur.get("source") or "") == "night":
            return True
        doing = str(cur.get("doing") or "")
        return any(word in doing for word in ("睡得", "睡着", "熟睡", "睡得很沉", "睡梦"))

    async def wake_if_asleep(self) -> dict[str, Any] | None:
        """半夜有人发消息：把她从睡眠状态叫醒，别出现「显示睡着却在聊」的矛盾。"""
        if not self.enabled or not self.is_asleep():
            return None
        data = {
            "place": "卧室",
            "doing": "被消息吵醒，手机举到脸前，眼睛还没完全睁开",
            "progress": 0,
            "energy": "困",
            "interrupt": "……嗯？几点了",
            "minutes_left": 15,
        }
        out = self._save(data, source="wake")
        log.info("在场状态：她被消息叫醒了")
        return out

    async def disturb(self, *, place: str = "", doing: str = "") -> dict[str, Any]:
        """聊天打断：把当前状态顺延 10 分钟，表示她先应一声。"""
        cur = self.current()
        if not cur:
            return {"skipped": "none"}
        data = {
            "place": place or cur.get("place"),
            "doing": doing or cur.get("doing"),
            "progress": cur.get("progress") or 0,
            "energy": cur.get("energy") or "",
            "interrupt": "刚被人叫住，先回一下",
            "minutes_left": max(int(settings.presence_min_minutes), 10),
        }
        return self._save(data, source="chat")
