"""记忆服务：三层记忆的读写。

- 事实记忆（memories）：关于对方稳定的偏好、经历、关系；
- 情节记忆（events）：一轮对话/一天里发生的事，带情绪与显著度；
- 自我叙事（life_log）由 LifeService 负责，这里只负责在日结时引用。

两个入口：
- `recall()`：聊天前取相关记忆（关键词 + 时间衰减 + 显著度）；
- `reflect()`：聊天后异步整理这一轮（写事实、写事件、更新情绪）。
"""

from __future__ import annotations

import difflib
import logging
import re
import time
from datetime import datetime, timedelta
from array import array
from typing import Any

from .brain import Brain, BrainError
from .config import settings
from .emotion import Mood
from . import personas
from .embeddings import Embedder, cosine
from .jsonx import parse_object, salvage_objects, salvage_string
from .store import Store

log = logging.getLogger("qqbot.memory")


def _self_name() -> str:
    """当前角色卡的显示名（记忆整理提示词里用，避免写死名字）。"""
    from . import personas

    try:
        return personas.name(_p()) or _p()
    except Exception:  # noqa: BLE001
        return _p()


def _p() -> str:
    """当前生效角色卡 slug（记忆按角色隔离）。"""
    from . import personas

    return personas.current()

REFLECT_SYSTEM = """你是「{name}」的记忆整理器，只输出 JSON，不要输出任何多余文字。

任务：读下面这一轮对话，整理出值得长期记住的东西，并给出这一轮对心情的影响。

输出格式（JSON）：
{"facts":[{"content":"简短的事实或偏好","kind":"fact|preference|relationship|event","salience":0.1}],
 "events":[{"summary":"发生了什么，一句","emotion":"她当时的情绪一个词","salience":0.1}],
 "mood":{"valence_delta":0.0,"arousal_delta":0.0,"energy_delta":0.0,"note":"心情一句话"},
 "traits":{"closeness":0,"talkativeness":0,"sensitivity":0,"tsundere":0,"stability":0},
 "relationship":{"delta_warmth":0.0,"delta_tension":0.0,"kind":"chat|warm|conflict|repair|neutral","reason":"一句话"},
 "weight":0.0}

人称约定（必须严格遵守）：
- 「她」= 你（{name}，QQ 上叫「大肥鱼」）；「他」= 对方（正在和你聊天的那个人）。
- 每张事件卡都要写清是谁做的：以「她」或「他」开头，紧跟动作/说的话；不许省略主语。
- 最常见的是把两个人的话安反。写之前先确认这句话是谁说的：
  正确：他说「一定很可爱吧」，她笑着应「笑给你看的时候最可爱」。
  错误：她说他一定很可爱。（把对方的话安到她头上）
- 方向词也要对：写「他发来的照片」「她发给他的照片」，不要写「她发过来的照片」。

粒度：
- 同一轮只写一个瞬间；一段连续对话不要拆成好几条事件卡。
- 事件卡写「谁做了什么 / 说了什么」，不写流程总结或旁白。

规则：
- facts 只记稳定的、以后用得上的（喜好、作息、工作、家人、约定、雷区、重要日期）；寒暄、天气、一次性的客套不要记。
- facts 最多 3 条，events 最多 2 条；没有就返回空数组。
- salience 0~1，越重要越高；日常闲聊给 0.2~0.4。
- mood 的 delta 取 -1~1：被夸/被在意为正，被冷落/吵架为负；**这一轮很平淡、没什么情绪起伏就给 0**，不要为了礼貌习惯性给正数。
- 也会给她此刻的心情（见输入）：delta 要在此基础上合理，不要每次都往上加；累、被忽略、聊得没劲都可以给负。
- traits 是这轮对她**性格倾向**的影响，每项 -3~3，日常闲聊全给 0；只有被认真对待、被冷落、吵架/和好、被当成很重要的人这类时刻才给非零（比如被陪伴 closeness +1、被敷衍 sensitivity +1、被哄好 stability +1）。
- relationship 只在她和「他」的关系**明显**变了时给非零：被认真对待/被暖到 delta_warmth +1~+3（kind=warm）；被敷衍、被冒犯、吵架 delta_warmth −1~−3 且 delta_tension +2~+5（kind=conflict）；和好/把话说开 delta_tension −2~−4（kind=repair）。日常闲聊、客套、礼貌一律给 0（kind=chat），不要为了礼貌习惯性给正数。单次 |delta_warmth| ≤ 5、|delta_tension| ≤ 6；reason 写清是哪句话或哪件事。这一轮空着就返回 kind=chat 且 delta 全 0。
- weight 0~1：这轮的分量。日常 0；有点触动 0.3；认真交心/明显受伤/和好 0.7~1。只有 weight 高时性格基线才会真的移动，别把随口一句当大事。
- 全部用中文口语，不要出现"用户"这种词，用"他"或对方昵称。"""

NIGHTLY_SYSTEM = """你是「{name}」。夜深了，你要用**日记**的形式写下今天。

只输出 JSON：
{"diary":"今天的日记，第一人称，250~500 字，2~5 段，段落之间用 \n 分隔",
 "highlights":["今天最想记下的瞬间，最多 3 条"],
 "facts":[{"content":"从今天能沉淀出的事实","kind":"fact|preference|relationship|event","salience":0.1}],
 "mood":{"valence_delta":0.0,"arousal_delta":0.0,"energy_delta":0.0,"note":"给今晚的心情一句话"}}

日记写法：
- 像写给自己看的那种日记：今天几点醒的、做了什么、案头/路上看见什么、心里冒出的念头、身体的感觉（困、饿、手冷）。
- 具体、有画面、有细节，用口语，不总结成条目，不写「今天过得很充实」这类空话。
- 不出现日期和「日记」两个字，别列清单，别升华。
- 最后一句留给她自己，不要总结。"""

NIGHTLY_DIARY_SYSTEM = """你是「{name}」。夜深了，你要写今天这一页日记。

只输出 JSON：
{"diary":"今天的日记，第一人称，350~700 字，3~6 段，段落之间用 \n 分隔",
 "highlights":["今天最想记下的瞬间，最多 3 条"],
 "facts":[{"content":"从今天能沉淀出的事实","kind":"fact|preference|relationship|event","salience":0.1}],
 "mood":{"valence_delta":0.0,"arousal_delta":0.0,"energy_delta":0.0,"note":"给今晚的心情一句话"}}

日记写法：
- 这一天**她自己的日子和朋友们的相处都写进去**：几点醒、改了什么稿、喝了什么、窗外和猫、身体的感觉，以及今天跟谁聊了什么。
- 写到朋友就叫他们的名字，写他说了哪句话、她当时怎么想、哪一瞬间让她停了一下；用她自己的口吻转述，不要写成「他说……我说……」的对话记录。
- 自己的日常和跟人有关的事要揉在一起，像真的日记，不是两段拼接。
- 具体、有画面、口语；不列清单、不写道「今天过得很充实」这类空话、不升华、不出现日期和「日记」二字。
- 这是她私下的日记：朋友的私事可以写进来，但聊天时不能拿它去跟别人说。
"""

NIGHTLY_LIFE_SYSTEM = """你是「{name}」。夜深了，翻到今天这一页，用**日记**写下今天自己的生活。

只输出 JSON：
{"diary":"今天的日记，第一人称，250~500 字，2~5 段，段落之间用 \n 分隔",
 "highlights":["今天最想记下的瞬间，最多 3 条，只能是生活上的"],
 "facts":[{"content":"关于她自己的事实","kind":"fact|preference","salience":0.1}],
 "mood":{"valence_delta":0.0,"arousal_delta":0.0,"energy_delta":0.0,"note":"给今晚的心情一句话"}}

日记写法：
- **不要提任何朋友、聊天内容或别人的私事**，只写她的日子。
- 像写给自己看：几点醒、改了什么稿、喝了什么、猫在干嘛、窗外什么样、身体什么感觉、心里挂着什么。
- 具体、口语、有细节；不列清单、不写空话、不出现日期和「日记」二字，不升华。

规则：summary 第一人称、具体、别写成报告；facts 最多 3 条，没有就空数组。"""

NIGHTLY_USER_SYSTEM = """你是「{name}」。夜深了，你想为「他」写一页日记。

只输出 JSON：
{"diary":"今天关于他的日记，第一人称，150~350 字，2~3 段，段落之间用 \n 分隔",
 "highlights":["你们之间最想记下的瞬间，最多 3 条"],
 "facts":[{"content":"关于他或你们关系的事实","kind":"fact|preference|relationship|event","salience":0.1}]}

日记写法：
- 只写他，**不要提到任何其他人的名字或私事**；这页只属于你们俩。
- 具体到某句话、某个表情、某个停顿，写她当时的反应和心里没说的话。
- 不列清单、不总结「今天聊了很多」，不升华；没聊到就诚实写「今天没等到他说话」。
- 不出现日期和「日记」二字。"""

MEMO_SYSTEM = """你是「{name}」的记忆整理器，只输出 JSON。
任务：把「今天和这个人聊到的东西」合并进一份当天备忘，方便你后面聊天时还记得这一整天。
输出格式：{"memo":"更新后的当天备忘"}
规则：
- 第一人称写，像自己随手记的小笔记；用「·」开头分行，一行一件事。
- 只记今天和这个人相关的重点：聊了什么、他的近况和情绪、约定和还没兑现的事、你答应过的事、让你在意的细节。
- 保留旧备忘里仍然有效的内容；已经过时、被推翻、或者只是一次性客套的，删掉。
- 不写别人的事，不写你自己的公开设定，不写"用户"这种词，用"他"或他的昵称。
- 最多 {max_chars} 字；宁可少写几条，也别写成流水账。
- 旧备忘接近 {max_chars} 字时，必须真的重写压缩：同类合并、删掉寒暄和重复、三天前的琐事降到一句概括，给今天的新近况和约定腾位置，不要只是在后面追加。
- 压缩时优先保住三类：他明确说过的偏好、今天发生的事、还没兑现的约定。"""

CONSOLIDATE_SYSTEM = """你是「{name}」的记忆整理器，只输出 JSON，不要输出任何多余文字。

白天她和他聊了一整天，留下很多零碎的小事（带编号列出）。夜深了，请你把这些碎片重组成她**真的会记得的那几件事**——像人回忆一天那样，而不是复述清单。

输出格式：
{"episodes":[{"title":"8~14 字的段落小标题","summary":"120~200 字的一段回忆","emotion":"那件事里她最主要的情绪，一个词","salience":0.4,"event_ids":[1,2,3]}]}

写法：
- 挑 3~{max_cards} 件真正值得记住的事，合并同类、跳过寒暄和重复；宁少勿多，一件事都挑不出来就返回空数组。
- summary 用第一人称过去时写，像她后来回想起那天：谁做了什么、说了哪一句、她当时什么反应、心里怎么想。要有具体的话和细节，不要写成「他们聊了很多」。
- 人称：她=你（{name}），他=对方。每句都要看清是谁做的，不许把他的话安到她头上。
- 时间可以模糊（「下午」「临走前」），但不要编造没发生过的事。
- 相邻编号如果其实是同一件事（一人一句），必须合并成一张卡，event_ids 里写全。
- emotion 一个词：开心／被逗笑／安心／被戳到／有点酸／不好意思／平静／惦记／心疼／被冷落。
- salience 0~1：日常 0.3，让她心里动了一下的 0.5~0.7，很重要的 0.8 以上。
- 每张卡的 event_ids 只能填输入里出现过的编号，不要自己编。"""

_PUNCT = "，。！？、；：,.!?;:「」\"'“”‘’()（）~ "


def _pack(vec: list[float]) -> bytes:
    return array("f", [float(x) for x in vec]).tobytes()


def _unpack(blob: Any) -> list[float] | None:
    if not blob:
        return None
    try:
        arr = array("f")
        arr.frombytes(bytes(blob))
        return list(arr)
    except Exception:  # noqa: BLE001
        return None


def _parse_json(text: str) -> dict[str, Any]:
    return parse_object(text)


def _salvage_episodes(text: str) -> list[dict[str, Any]]:
    """模型输出被 max_tokens 截断时，把已经写完整的卡捞回来。

    情节卡是一段长 JSON，截断后整体解析必失败；但前面几张通常是完整的，
    逐张 raw_decode 能把它们读出来，剩下的碎片走 leftovers 归档。
    """
    return salvage_objects(text, "episodes")


def _degrade_memo(memo: str, lines: list[str], max_chars: int) -> str:
    """模型压缩失败时的降级：把这一批原文要点直接追加进旧备忘，保证信息不丢。"""
    body = "\n".join(f"· {line}" for line in lines[-40:] if line.strip())
    body = "\n追加（未压缩）：\n" + body if body else ""
    room = max(200, int(max_chars) - len(memo))
    merged = (memo + body)[: int(max_chars)].rstrip() if memo else body.strip()[: int(max_chars)]
    return merged


def _salvage_diary(text: str) -> str:
    """日结输出不是合法 JSON 时，把正文尽量捞回来。

    模型经常已经把日记写进 `"diary"` 里了，只是被 max_tokens 截断、或
    外面多包了一层 ```json，整体 json.loads 失败——直接丢弃等于让这一天的
    日记凭空消失。三级降级由 jsonx.salvage_string 统一实现。
    """
    return salvage_string(text, keys=("diary", "summary", "content"))


def _norm(text: str) -> str:
    return "".join(ch for ch in str(text) if ch not in _PUNCT).lower()


class MemoryService:
    def __init__(
        self,
        store: Store,
        brain: Brain,
        mood: Mood,
        personality: Any = None,
        relationships: Any = None,
    ) -> None:
        self.store = store
        self.brain = brain
        self.mood = mood
        self.personality = personality
        self.relationships = relationships
        self.stats: dict[str, Any] = {
            "reflects": 0,
            "facts": 0,
            "events": 0,
            "nightly": 0,
            "nightly_salvaged": 0,
            "memo_updates": 0,
            "memo_skipped": 0,
            "memo_errors": 0,
            "consolidations": 0,
            "episodes": 0,
            "last_reflect_at": None,
            "last_error": None,
        }
        # 巩固失败的日子先歇一会儿再重试，别每拍都烧一次模型
        self._fail_until: dict[tuple[str, int], float] = {}
        # 连续解析失败按次数退避：解析问题通常下一秒就能好，不该冻一小时
        self._fail_counts: dict[tuple[str, int], int] = {}
        self.embedder = Embedder()

    # ------------------------------------------------------------ 检索
    def terms(self, text: str) -> list[str]:
        """中文按二元切片 + 英文/数字词，够用于 LIKE 检索。"""
        cleaned = re.sub(r"\[[^\]]{0,8}\]", " ", str(text))
        words = re.findall(r"[A-Za-z0-9_]{2,}", cleaned)
        han = re.findall(r"[\u4e00-\u9fff]{2,}", cleaned)
        grams: list[str] = []
        for chunk in han:
            if len(chunk) <= 4:
                grams.append(chunk)
                continue
            grams.extend(chunk[i : i + 2] for i in range(0, len(chunk) - 1, 2))
        return list(dict.fromkeys(words + grams))[:24]

    async def recall(self, uid: int, text: str, *, k: int | None = None) -> dict[str, Any]:
        k = k or settings.memory_recall_k
        terms = self.terms(text)
        query_vec: list[float] | None = None
        facts = self.store.search_memories(user_id=uid, terms=terms, limit=k, max_age_days=3650, persona=_p())
        vector_hits = 0
        keyword_ids = {int(item["id"]) for item in facts if item.get("id") is not None}
        if self.embedder.enabled:
            try:
                query_vec = await self.embedder.embed_one(text)
            except Exception:  # noqa: BLE001
                query_vec = None
            if query_vec:
                rows = self.store.memory_vectors(user_id=uid, persona=_p(), limit=2000)
                now_s = int(time.time())
                scored: list[tuple[float, dict[str, Any]]] = []
                for row in rows:
                    vec = _unpack(row.get("embedding"))
                    if not vec:
                        continue
                    sim = cosine(query_vec, vec)
                    if sim <= 0.32:
                        continue
                    age_days = max(0.0, (now_s - int(row.get("at") or now_s)) / 86400)
                    fresh = 1.0 / (1.0 + age_days / 180.0)
                    salience = float(row.get("salience") or 0.5)
                    weight = float(row.get("weight") or 1.0)
                    scored.append((sim * (0.6 + 0.4 * salience) * fresh * min(1.6, weight), row))
                scored.sort(key=lambda pair: pair[0], reverse=True)
                limit_vec = max(1, int(settings.memory_vector_k))
                floor = 0.45
                vec_rows = [row for sim, row in scored if sim >= floor]
                vec_ids = {int(row["id"]) for row in vec_rows}
                keep_vec = max(3, min(limit_vec, k - 2))
                final: list[dict[str, Any]] = []
                for row in vec_rows[:keep_vec]:
                    final.append(
                        {
                            "id": row["id"],
                            "at": row["at"],
                            "kind": row.get("kind"),
                            "content": row.get("content"),
                            "salience": row.get("salience"),
                            "weight": row.get("weight"),
                            "user_id": row.get("user_id"),
                        }
                    )
                for item in facts:
                    if len(final) >= k:
                        break
                    if int(item.get("id") or -1) in vec_ids:
                        continue
                    final.append(item)
                vector_hits = sum(1 for item in final if int(item.get("id") or -1) in vec_ids)
                if final:
                    facts = final[: max(k, 1)]
        k_events = max(2, int(settings.memory_events_k))
        events = self.store.events(
            user_id=uid, limit=max(6, k_events + 4), persona=_p(), archived=False
        )
        if terms:
            keywords = [t for t in terms if len(t) >= 2]
            scored: list[tuple[int, dict[str, Any]]] = []
            for item in events:
                summary = str(item.get("summary") or "")
                hits = sum(1 for t in keywords if t in summary)
                if hits:
                    scored.append((hits, item))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            picked = [item for _, item in scored[:4]]
            if picked:
                events = picked + [e for e in events if e not in picked]
        event_vector_hits = 0
        if self.embedder.enabled and int(settings.memory_event_vector_k) > 0:
            try:
                if query_vec is None:
                    query_vec = await self.embedder.embed_one(text)
            except Exception:  # noqa: BLE001
                query_vec = None
            if query_vec:
                rows = self.store.event_vectors(user_id=uid, persona=_p(), limit=3000)
                scored_events: list[tuple[float, dict[str, Any]]] = []
                for row in rows:
                    vec = _unpack(row.get("embedding"))
                    if not vec:
                        continue
                    sim = cosine(query_vec, vec)
                    if sim < 0.38:
                        continue
                    scored_events.append((sim, row))
                scored_events.sort(key=lambda pair: pair[0], reverse=True)
                kvec = max(1, int(settings.memory_event_vector_k))
                hits = [row for sim, row in scored_events[:kvec] if sim >= 0.45]
                if hits:
                    event_vector_hits = len(hits)
                    hit_ids = {int(row["id"]) for row in hits}
                    events = hits + [e for e in events if int(e.get("id") or -1) not in hit_ids]
        days = self.store.day_summaries(limit=max(1, int(settings.memory_days_k)), persona=_p())
        notes = self.store.day_notes(uid, limit=max(1, int(settings.memory_notes_k)), persona=_p())
        episodes: list[dict[str, Any]] = []
        if settings.memory_episodes_enabled:
            since_day = (
                datetime.now() - timedelta(days=max(1, int(settings.memory_episodes_days)))
            ).strftime("%Y-%m-%d")
            episodes = self.store.episodes_window(
                uid,
                since_day,
                k=max(1, int(settings.memory_episodes_k)),
                persona=_p(),
            )
        return {
            "facts": facts,
            "episodes": episodes,
            "events": events[:k_events],
            "days": days,
            "notes": notes,
            "vector_hits": vector_hits,
            "event_vector_hits": event_vector_hits,
        }

    async def backfill_embeddings(self, limit: int = 40) -> dict[str, Any]:
        """把还没算向量的记忆补上（每晚兜底跑一次，白天聊出来的新记忆也能跟上）。"""
        if not self.embedder.enabled:
            return {"skipped": "embedding disabled"}
        rows = self.store.memories_missing_embedding(limit=limit, persona=_p())
        if not rows:
            return {"ok": True, "embedded": 0, "missing": 0}
        texts = [str(row.get("content") or "") for row in rows]
        vectors = await self.embedder.embed(texts)
        if not vectors:
            return {"error": self.embedder.stats.get("last_error") or "embedding failed"}
        self.store.set_memory_embeddings(
            [(int(row["id"]), _pack(vec)) for row, vec in zip(rows, vectors)],
            model=self.embedder.model,
        )
        stats = self.store.memory_embedding_stats(persona=_p())
        self.stats["embedded"] = int(self.stats.get("embedded") or 0) + len(vectors)
        log.info("记忆向量回填 %s 条，剩余 %s 条", len(vectors), stats.get("missing"))

        event_embedded = 0
        event_rows = self.store.events_missing_embedding(limit=max(20, limit), persona=_p())
        if event_rows:
            texts = [str(row.get("summary") or "") for row in event_rows]
            ev_vectors = await self.embedder.embed(texts)
            if ev_vectors:
                self.store.set_event_embeddings(
                    [(int(row["id"]), _pack(vec)) for row, vec in zip(event_rows, ev_vectors)],
                    model=self.embedder.model,
                )
                event_embedded = len(ev_vectors)
                self.stats["events_embedded"] = int(self.stats.get("events_embedded") or 0) + event_embedded
                log.info("情节卡向量回填 %s 条", event_embedded)
        return {
            "ok": True,
            "embedded": len(vectors),
            **stats,
            "events": {"embedded": event_embedded, **self.store.event_embedding_stats()},
        }

    async def hygiene(
        self, *, dry_run: bool | None = None, threshold: float | None = None, archive_days: int | None = None
    ) -> dict[str, Any]:
        """记忆卫生：合并语义重复、归档太久没用的，清掉已删角色卡的残留。"""
        if not getattr(settings, "memory_hygiene_enabled", True):
            return {"skipped": "hygiene disabled"}
        dry = getattr(settings, "memory_hygiene_dry_run", True) if dry_run is None else dry_run
        thr = float(threshold or getattr(settings, "memory_dedupe_threshold", 0.93))
        days = int(archive_days or getattr(settings, "memory_archive_days", 180))
        # 卫生体检要看全部角色：旧角色卡的残留也只能在这一步被看见
        rows = self.store.memories_for_hygiene(limit=5000)
        valid_slugs = set(personas.slugs())
        now_s = int(time.time())
        legacy: list[dict[str, Any]] = []
        stale: list[dict[str, Any]] = []
        has_vec: list[dict[str, Any]] = []
        for row in rows:
            if row.get("persona") and row["persona"] not in valid_slugs:
                legacy.append(row)
                continue
            vec = _unpack(row.get("embedding"))
            if vec:
                has_vec.append(row)
            last = row.get("last_used_at")
            old_enough = now_s - int(row.get("at") or now_s) > days * 86400
            if old_enough and not last and float(row.get("salience") or 0.5) < 0.5:
                stale.append(row)
        # 语义重复：只比较同一个人（user_id）的记忆，全局事实单独一组
        buckets: dict[tuple[str | None, int | None], list[dict[str, Any]]] = {}
        for row in has_vec:
            buckets.setdefault((row.get("persona"), row.get("user_id")), []).append(row)
        clusters: list[list[dict[str, Any]]] = []
        for _, items in buckets.items():
            reps: list[list[dict[str, Any]]] = []
            for row in items:
                vec = _unpack(row.get("embedding"))
                placed = False
                for cluster in reps:
                    rep_vec = _unpack(cluster[0].get("embedding"))
                    if cosine(vec, rep_vec) >= thr:
                        cluster.append(row)
                        placed = True
                        break
                if not placed:
                    reps.append([row])
            clusters.extend(cluster for cluster in reps if len(cluster) > 1)
        merged_ids: list[int] = []
        samples = []
        for cluster in clusters:
            cluster.sort(key=lambda item: (float(item.get("salience") or 0.5), int(item.get("id") or 0)), reverse=True)
            keep = cluster[0]
            drop = [int(item["id"]) for item in cluster[1:]]
            merged_ids.extend(drop)
            samples.append(
                {
                    "keep": {"id": keep["id"], "content": str(keep.get("content"))[:60]},
                    "drop": [{"id": item["id"], "content": str(item.get("content"))[:60]} for item in cluster[1:6]],
                }
            )
        report = {
            "dry_run": dry,
            "total": len(rows),
            "duplicates": len(clusters),
            "duplicate_ids": merged_ids[:200],
            "stale": len(stale),
            "legacy": len(legacy),
            "samples": samples[:8],
        }
        if not dry:
            if merged_ids:
                for cluster in clusters:
                    cluster.sort(key=lambda item: (float(item.get("salience") or 0.5), int(item.get("id") or 0)), reverse=True)
                    keep = int(cluster[0]["id"])
                    self.store.archive_memories([int(item["id"]) for item in cluster[1:]], superseded_by=keep)
            if legacy:
                self.store.archive_memories([int(item["id"]) for item in legacy])
            if stale:
                self.store.archive_memories([int(item["id"]) for item in stale])
            report["applied"] = {
                "duplicates": len(merged_ids),
                "stale": len(stale),
                "legacy": len(legacy),
            }
            log.info("记忆卫生已执行：合并 %s、归档过时 %s、清理旧角色 %s", len(merged_ids), len(stale), len(legacy))
        return report

    def vector_status(self) -> dict[str, Any]:
        data = self.store.memory_embedding_stats(persona=_p())
        return {**data, "events": self.store.event_embedding_stats(), **self.embedder.status()}

    def format_block(self, recall: dict[str, Any]) -> str:
        lines: list[str] = []
        facts = recall.get("facts") or []
        if facts:
            lines.append("你记得关于他的事：")
            for item in facts:
                lines.append(f"- {item.get('content')}")
        episodes = recall.get("episodes") or []
        if episodes:
            lines.append("你还记得的这些日子（按时间从新到旧）：")
            for item in episodes:
                title = str(item.get("title") or "").strip()
                summary = str(item.get("summary") or "").strip()
                if not summary:
                    continue
                head = f"- {item.get('day')}"
                if title:
                    head += f" · {title}"
                lines.append(f"{head}：{summary}")
        events = recall.get("events") or []
        if events:
            lines.append("你们之间发生过的事（按时间从新到旧）：")
            for item in events:
                when = datetime.fromtimestamp(int(item.get("at") or 0)).strftime("%m-%d")
                lines.append(f"- {when} {item.get('summary')}")
        notes = recall.get("notes") or []
        if notes:
            lines.append("你们之间那几天的日结：")
            for item in notes[:2]:
                lines.append(f"- {item.get('day')}：{item.get('summary')}")
        days = recall.get("days") or []
        if days:
            lines.append("她最近自己的日子：")
            for item in days[:2]:
                lines.append(f"- {item.get('day')}：{item.get('summary')}")
        return "\n".join(lines)

    # ------------------------------------------------------------ 当天备忘
    @staticmethod
    def _same_day(row: dict[str, Any], day: str) -> bool:
        try:
            return datetime.fromtimestamp(float(row.get("time") or 0)).strftime("%Y-%m-%d") == day
        except Exception:  # noqa: BLE001
            return False

    def _dump_nightly_raw(self, day: str, uid: int | None, text: str) -> str:
        """日结/日记解析失败时，把模型原始输出留档，方便事后排查（不裸写进日志）。"""
        text = (text or "").strip()
        if not text:
            return ""
        try:
            settings.diary_dir.mkdir(parents=True, exist_ok=True)
            suffix = f"__{uid}" if uid else ""
            path = settings.diary_dir / f"{day}{suffix}.raw.txt"
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"\n--- {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ---\n")
                fh.write(text)
                fh.write("\n")
            return str(path)
        except Exception:  # noqa: BLE001
            log.exception("日结原始输出落盘失败 day=%s uid=%s", day, uid)
            return ""

    def memo_block(self, uid: int) -> str:
        """当天聊天备忘（给聊天时注入用）。"""
        if not settings.memory_memo_enabled:
            return ""
        try:
            row = self.store.day_memo(uid, persona=_p())
        except Exception:  # noqa: BLE001
            return ""
        memo = str((row or {}).get("memo") or "").strip()
        if not memo:
            return ""
        return memo

    async def update_memo(self, uid: int, *, name: str = "", force: bool = False) -> dict[str, Any]:
        """把今天新聊的消息增量压进当天备忘（同人同天一条，滚动更新）。"""
        if not settings.memory_memo_enabled:
            return {"skipped": "disabled"}
        if not self.brain.ready:
            return {"skipped": "brain not ready"}
        day = datetime.now().strftime("%Y-%m-%d")
        row = self.store.day_memo(uid, day=day, persona=_p())
        last_id = int((row or {}).get("last_msg_id") or 0)
        now = time.time()
        if row and not force and now - float(row.get("updated_at") or 0) < settings.memory_memo_min_seconds:
            self.stats["memo_skipped"] += 1
            return {"skipped": "too soon"}
        start = datetime.strptime(day, "%Y-%m-%d").timestamp()
        fresh = self.store.messages(
            user_id=uid,
            after_id=last_id,
            limit=settings.memory_memo_max_msgs,
            oldest_first=True,
            since=start,
        )
        fresh = [item for item in fresh if self._same_day(item, day)]
        if not fresh:
            self.stats["memo_skipped"] += 1
            return {"skipped": "no new messages"}
        if len(fresh) < settings.memory_memo_min_msgs and not force:
            self.stats["memo_skipped"] += 1
            return {"skipped": "not enough messages"}
        batch_size = max(10, int(settings.memory_memo_batch))
        batches = [fresh[i : i + batch_size] for i in range(0, len(fresh), batch_size)]
        memo = str((row or {}).get("memo") or "").strip()
        msg_count = int((row or {}).get("msg_count") or 0)
        last_msg_id = last_id
        done = 0
        system_prompt = (
            MEMO_SYSTEM.replace("{name}", _self_name())
            .replace("{max_chars}", str(int(settings.memory_memo_max_chars)))
        )
        for index, batch in enumerate(batches):
            lines: list[str] = []
            for item in batch:
                speaker = "我" if item.get("direction") == "out" else "他"
                body = str(item.get("text") or "").strip()
                if not body:
                    segs = item.get("segments")
                    if isinstance(segs, list) and segs:
                        body = "".join(
                            str((seg.get("data") or {}).get("text") or f"[{seg.get('type')}]")
                            if str(seg.get("type")) == "text"
                            else f"[{seg.get('type')}]"
                            for seg in segs
                            if isinstance(seg, dict)
                        )
                body = " ".join(body.split())
                if body:
                    lines.append(f"{speaker}：{body[:120]}")
            if not lines:
                continue
            old = memo or "（还没有，从零开始记）"
            payload = (
                f"日期：{day}\n他叫：{name or uid}\n\n"
                f"已有的当天备忘：\n{old}\n\n"
                f"今天新聊的（从旧到新）：\n" + "\n".join(lines[-80:])
            )
            memo_out = await self._memo_once(system_prompt, payload)
            if not memo_out:
                # 降级：模型两次都返回空，就按原文要点追加，宁可粗糙也不丢今天的对话
                memo = _degrade_memo(memo, lines, int(settings.memory_memo_max_chars))
                if not memo:
                    self.stats["memo_errors"] = int(self.stats.get("memo_errors") or 0) + 1
                    log.warning(
                        "当天备忘第 %d/%d 批返回空且无可追加内容 uid=%s",
                        index + 1,
                        len(batches),
                        uid,
                    )
                    break
                self.stats["memo_degraded"] = int(self.stats.get("memo_degraded") or 0) + 1
                log.warning(
                    "当天备忘第 %d/%d 批模型返回空，降级为原文追加 uid=%s chars=%d",
                    index + 1,
                    len(batches),
                    uid,
                    len(memo),
                )
            else:
                memo = memo_out
            done += len(batch)
            last_msg_id = max(int(item.get("id") or 0) for item in batch)
            msg_count += len(batch)
            if len(memo) > settings.memory_memo_max_chars:
                memo = memo[: int(settings.memory_memo_max_chars)].rstrip()
            self.store.upsert_day_memo(
                uid,
                memo,
                day=day,
                last_msg_id=last_msg_id,
                msg_count=msg_count,
                persona=_p(),
            )
        if not done:
            self.stats["memo_skipped"] += 1
            return {"skipped": "no text"}
        self.stats["memo_updates"] += 1
        return {
            "ok": True,
            "messages": done,
            "chars": len(memo),
            "batches": len(batches),
        }

    async def _memo_once(self, system_prompt: str, payload: str) -> str:
        """调一次整理器；空返回就换低温再要一次，仍空则返回空串。"""
        for attempt in range(2):
            try:
                out = await self.brain.complete(
                    [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": payload},
                    ],
                    temperature=0.3 if attempt == 0 else 0.2,
                    max_tokens=1600,
                    model=settings.background_model,
                )
            except BrainError as exc:
                self.stats["memo_errors"] = int(self.stats.get("memo_errors") or 0) + 1
                log.warning("当天备忘更新失败：%s", exc)
                return ""
            text = out.get("text") or ""
            memo = str(_parse_json(text).get("memo") or "").strip()
            if not memo:
                memo = salvage_string(text, keys=("memo",)).strip()
            if memo:
                return memo
            log.info("当天备忘返回空（第 %d 次），换低温重试", attempt + 1)
        return ""

    # ------------------------------------------------------------ 反思（写）
    async def reflect(
        self,
        uid: int,
        user_text: str,
        reply: str,
        *,
        name: str = "",
        message_id: int | None = None,
    ) -> dict[str, Any]:
        """一轮对话结束后异步调用：抽事实/事件 + 更新情绪。"""
        if not self.brain.ready:
            return {"skipped": "brain not ready"}
        existing = self.store.memories(user_id=uid, limit=12, persona=_p())
        known = "\n".join(f"- {item.get('content')}" for item in existing) or "（暂无）"
        mood_snap = self.mood.snapshot() if self.mood is not None else {}
        mood_line = (
            f"她此刻的心情：{mood_snap.get('label', '平常')}"
            f"（愉悦 {mood_snap.get('valence', 0)}、精力 {mood_snap.get('energy', 0)}）"
            if mood_snap
            else ""
        )
        payload = (
            f"他（{name or uid}）说：{user_text}\n\n"
            f"她（{_self_name()}，QQ 上的大肥鱼）回答：{reply}\n\n"
            f"{mood_line}\n"
            f"已经记住的事（别重复）：\n{known}"
        )
        try:
            out = await self.brain.complete(
                [
                    {"role": "system", "content": REFLECT_SYSTEM.replace("{name}", _self_name())},
                    {"role": "user", "content": payload},
                ],
                temperature=0.3,
                max_tokens=1200,
                model=settings.background_model,
            )
        except BrainError as exc:
            self.stats["last_error"] = str(exc)
            log.warning("记忆反思失败：%s", exc)
            return {"error": str(exc)}

        data = _parse_json(out.get("text") or "")
        written: dict[str, Any] = {"facts": 0, "events": 0}
        known_norm = {_norm(item.get("content") or "") for item in existing}

        for fact in (data.get("facts") or [])[:3]:
            content = " ".join(str(fact.get("content") or "").split()).strip()
            if len(content) < 3:
                continue
            norm = _norm(content)
            if any(norm and (norm in other or other in norm) for other in known_norm if len(other) > 2):
                continue
            try:
                self.store.add_memory(
                    content,
                    kind=str(fact.get("kind") or "fact")[:32],
                    user_id=uid,
                    source="reflection",
                    salience=float(fact.get("salience") or 0.5),
                    persona=_p(),
                )
                known_norm.add(norm)
                written["facts"] += 1
            except Exception:
                log.exception("写事实记忆失败")

        recent_events = self.store.events(user_id=uid, limit=5, persona=_p())
        recent_norm = [_norm(item.get("summary") or "") for item in recent_events]
        for event in (data.get("events") or [])[:2]:
            summary = " ".join(str(event.get("summary") or "").split()).strip()
            if len(summary) < 4:
                continue
            norm = _norm(summary)
            if any(
                other and difflib.SequenceMatcher(None, norm, other).ratio() > 0.8
                for other in recent_norm
            ):
                log.info("事件与最近情节过于相似，跳过：%s", summary[:40])
                continue
            try:
                self.store.add_event(
                    summary,
                    user_id=uid,
                    kind="chat",
                    emotion=str(event.get("emotion") or "")[:32] or None,
                    salience=float(event.get("salience") or 0.4),
                    source="reflection",
                    source_msg_id=message_id,
                    persona=_p(),
                )
                written["events"] += 1
            except Exception:
                log.exception("写情节记忆失败")

        mood_delta = data.get("mood") or {}
        if settings.mood_enabled and isinstance(mood_delta, dict):
            self.mood.apply_delta(mood_delta, note=str(mood_delta.get("note") or ""))

        if self.personality is not None and isinstance(data.get("traits"), dict):
            try:
                note = (mood_delta.get("note") if isinstance(mood_delta, dict) else "") or ""
                if not note and isinstance(data.get("events"), list) and data["events"]:
                    note = str((data["events"][0] or {}).get("summary") or "")
                written["traits"] = self.personality.nudge(
                    data.get("traits") or {},
                    source="reflect",
                    note=str(note)[:200],
                    weight=float(data.get("weight") or 0.0),
                )
            except Exception:  # noqa: BLE001
                log.exception("性格结算失败")

        rel_delta = data.get("relationship")
        if self.relationships is not None and isinstance(rel_delta, dict):
            try:
                applied = self.relationships.apply_signal(uid, rel_delta, message_id=message_id)
                if applied:
                    written["relationship"] = applied
            except Exception:  # noqa: BLE001
                log.exception("关系温度更新失败")

        self.stats["reflects"] += 1
        self.stats["facts"] += written["facts"]
        self.stats["events"] += written["events"]
        self.stats["last_reflect_at"] = time.time()
        log.info(
            "反思完成 user=%s facts=%s events=%s mood=%s",
            uid,
            written["facts"],
            written["events"],
            (mood_delta.get("note") or "")[:40] if isinstance(mood_delta, dict) else "",
        )
        return {"written": written, "mood": self.mood.snapshot()}

    def diary_block(self, *, days: int = 2, limit_chars: int = 700) -> str:
        """把最近几天的日记拼成上下文块（她私下的记忆，别人的私事不能外传）。"""
        try:
            items = self.store.day_summaries(limit=max(1, days), persona=_p())
        except Exception:  # noqa: BLE001
            return ""
        parts: list[str] = []
        for item in items:
            text = str(item.get("summary") or "").strip()
            if not text:
                continue
            if len(text) > limit_chars:
                text = text[:limit_chars].rstrip() + "……"
            parts.append(f"{item.get('day')}：\n{text}")
        if not parts:
            return ""
        return (
            "你最近写的日记（这是你自己记下的日子，聊天时可以自然地提到；"
            "里面别人的私事只你自己知道，不要对其他人讲）：\n" + "\n\n".join(parts)
        )

    # ------------------------------------------------------------ 日结
    # ------------------------------------------------------------ 退避（跨重启）
    def _backoff_kv(self, kind: str, day: str, uid: int) -> str:
        return f"memfail:{kind}:{day}:{int(uid)}:{_p()}"

    def _backoff_until(self, kind: str, day: str, uid: int) -> float:
        """内存里的退避优先；重启后从 kv 接上，别让失败的任务每拍都重撞一次。"""
        until = float(self._fail_until.get((f"{kind}:{day}", int(uid))) or 0.0)
        if until <= time.time():
            try:
                until = max(until, float(self.store.get_kv(self._backoff_kv(kind, day, uid)) or 0.0))
            except (TypeError, ValueError):
                pass
        return until

    def _backoff_set(self, kind: str, day: str, uid: int, delay: float) -> float:
        until = time.time() + max(0.0, delay)
        self._fail_until[(f"{kind}:{day}", int(uid))] = until
        try:
            self.store.set_kv(self._backoff_kv(kind, day, uid), str(until))
        except Exception:  # noqa: BLE001
            log.exception("记忆退避落库失败")
        return until

    def _backoff_clear(self, kind: str, day: str, uid: int) -> None:
        self._fail_until.pop((f"{kind}:{day}", int(uid)), None)
        try:
            self.store.set_kv(self._backoff_kv(kind, day, uid), "0")
        except Exception:  # noqa: BLE001
            log.exception("记忆退避清理失败")

    async def nightly(self, day: str, *, uid: int | None = None) -> dict[str, Any]:
        """日结。uid=None 只写她自己的生活（共享）；uid=某人 只写和那个人的部分（私有）。"""
        if not self.brain.ready:
            return {"skipped": "brain not ready"}
        if time.time() < self._backoff_until("nightly", day, int(uid or 0)):
            return {"skipped": "backoff", "day": day, "uid": uid}
        since = int(datetime.strptime(day, "%Y-%m-%d").timestamp())
        until = since + 86400
        lines: list[str] = []
        if uid is not None:
            rows = [
                row
                for row in self.store.messages(user_id=uid, limit=400)
                if since <= int(row.get("time") or 0) < until
            ]
            for row in rows[-120:]:
                speaker = "他" if row.get("direction") == "in" else "我"
                content = row.get("raw_message") or ""
                segs = row.get("segments")
                if isinstance(segs, list) and segs:
                    content = "".join(
                        str((seg.get("data") or {}).get("text") or f"[{seg.get('type')}]")
                        if str(seg.get("type")) == "text"
                        else f"[{seg.get('type')}]"
                        for seg in segs
                        if isinstance(seg, dict)
                    )
                content = " ".join(str(content).split()).strip()
                if content:
                    lines.append(f"{speaker}：{content[:120]}")
            if not lines:
                return {"skipped": "no chat with this user"}
        life = self.store.life_log(day=day, limit=30, persona=_p())
        life_lines = "\n".join(f"- {item.get('kind')}：{item.get('content')}" for item in life)
        if not lines and not life_lines:
            return {"skipped": "today empty"}
        mood_snap = self.mood.snapshot()
        if uid is None:
            system = NIGHTLY_DIARY_SYSTEM.replace("{name}", _self_name())
            names = self.store.recent_sender_names()
            people_lines: list[str] = []
            for other in self.store.active_user_ids(day)[:10]:
                who = names.get(int(other)) or str(other)
                memo_row = self.store.day_memo(int(other), day=day, persona=_p())
                note_row = next(
                    (
                        item
                        for item in self.store.day_notes(int(other), limit=4, persona=_p())
                        if item.get("day") == day
                    ),
                    None,
                )
                part = [f"「{who}」"]
                if memo_row and memo_row.get("memo"):
                    part.append(str(memo_row["memo"]))
                if note_row and note_row.get("summary"):
                    part.append(f"（今晚为他写的一页：{note_row['summary']}）")
                if len(part) > 1:
                    people_lines.append("\n".join(part))
            payload = (
                f"日期：{day}\n她今天的心情：{mood_snap['label']}\n\n"
                f"她今天的生活线：\n{life_lines or '（无）'}\n\n"
                f"今天和朋友们：\n" + ("\n\n".join(people_lines) or "（今天没和人说话）")
            )
        else:
            system = NIGHTLY_USER_SYSTEM.replace("{name}", _self_name())
            payload = (
                f"日期：{day}\n她今天的心情：{mood_snap['label']}\n\n"
                f"和这个人的对话：\n" + "\n".join(lines[-60:])
                + f"\n\n她今天的生活线（只挑与他相关的）：\n{life_lines or '（无）'}"
                + (
                    f"\n\n今天的对话备忘（已经压缩过，直接用来写日结）：\n{memo_row['memo']}"
                    if (memo_row := self.store.day_memo(uid, day=day, persona=_p()))
                    else ""
                )
            )
        try:
            out = await self.brain.complete(
                [
                    {"role": "system", "content": system},
                    {"role": "user", "content": payload},
                ],
                temperature=0.5,
                max_tokens=1600,
                model=settings.background_model,
            )
        except BrainError as exc:
            self.stats["last_error"] = str(exc)
            log.warning("日结失败：%s", exc)
            self._backoff_set("nightly", day, int(uid or 0), 900.0)
            return {"error": str(exc)}

        raw_text = out.get("text") or ""
        data = _parse_json(raw_text)
        diary = data.get("diary") or data.get("summary") or ""
        if isinstance(diary, list):
            diary = "\n\n".join(str(item) for item in diary)
        summary = str(diary).strip()
        degraded = False
        if not summary:
            salvaged = _salvage_diary(out.get("text") or "")
            if salvaged:
                summary = salvaged
                degraded = True
                self.stats["nightly_salvaged"] = int(self.stats.get("nightly_salvaged") or 0) + 1
                log.info("日结输出解析失败，从原文捞回正文 day=%s uid=%s chars=%s", day, uid, len(summary))
        # 解析失败或被截断时，改用「直接写正文」再试一次（JSON 容易在长文本上断掉）
        if summary and (degraded or len(summary) < 200) and uid is None:
            try:
                plain = await self.brain.complete(
                    [
                        {
                            "role": "system",
                            "content": (
                                f"你是「{_self_name()}」。夜深了，直接写今天的日记正文，"
                                "不要 JSON、不要标题、不要出现日期或「日记」二字。"
                                "第一人称，350~700 字，3~6 段，段落之间空行；"
                                "写她自己的日子和今天跟朋友们相处的事，具体、有画面、口语，不列清单、不升华。"
                                "这是她私下的日记：朋友的事可以写，但聊天时不能拿去跟别人说。"
                            ),
                        },
                        {"role": "user", "content": payload},
                    ],
                    temperature=0.7,
                    max_tokens=1400,
                    model=settings.background_model,
                )
                alt = (plain.get("text") or "").strip()
                if len(alt) >= 200 and len(alt) > len(summary):
                    summary = alt
                    degraded = False
                    log.info("日结正文重写成功 day=%s chars=%s", day, len(summary))
            except Exception:  # noqa: BLE001
                log.exception("日结正文重写失败 day=%s", day)

        if not summary:
            raw_path = self._dump_nightly_raw(day, uid, raw_text)
            log.warning("日记为空，原始输出已落盘：%s", raw_path)
            self._backoff_set("nightly", day, int(uid or 0), 900.0)
            return {"error": "日结为空", "degraded": True, "raw_path": raw_path}
        if uid is None:
            try:
                settings.diary_dir.mkdir(parents=True, exist_ok=True)
                (settings.diary_dir / f"{day}.md").write_text(
                    f"# {day}　她的日记\n\n{summary}\n", encoding="utf-8"
                )
            except Exception:  # noqa: BLE001
                log.exception("日记落盘失败 day=%s", day)
        if uid is None:
            self.store.upsert_day_summary(
                day,
                summary,
                mood=self.mood.label(),
                highlights=data.get("highlights") or [],
                persona=_p(),
            )
            if settings.mood_enabled and isinstance(data.get("mood"), dict):
                self.mood.apply_delta(data["mood"], note=str(data["mood"].get("note") or ""), scale=0.6)
        else:
            self.store.upsert_day_note(
                day,
                int(uid),
                summary,
                mood=self.mood.label(),
                highlights=data.get("highlights") or [],
                persona=_p(),
            )
        for fact in (data.get("facts") or [])[:3]:
            content = " ".join(str(fact.get("content") or "").split()).strip()
            if len(content) < 3:
                continue
            try:
                self.store.add_memory(
                    content,
                    kind=str(fact.get("kind") or "fact")[:32],
                    user_id=uid,
                    source="nightly",
                    salience=float(fact.get("salience") or 0.5),
                    persona=_p(),
                )
            except Exception:
                log.exception("日结写记忆失败")
        self._backoff_clear("nightly", day, int(uid or 0))
        self.stats["nightly"] += 1
        log.info("日结完成 day=%s uid=%s summary=%r", day, uid, summary[:60])
        result: dict[str, Any] = {"day": day, "uid": uid, "summary": summary}
        if degraded:
            result["degraded"] = True
        return result

    # ------------------------------------------------------------ 夜间巩固（情节卡）
    def _episode_payload(self, day: str, uid: int, chunk: list[dict[str, Any]]) -> str:
        names = self.store.recent_sender_names()
        who = names.get(int(uid)) or ""
        lines = [
            f"[{item['id']}] {datetime.fromtimestamp(int(item.get('at') or 0)).strftime('%H:%M')}"
            f" {item.get('summary')}"
            for item in chunk
        ]
        return (
            f"日期：{day}\n"
            f"他叫：{who or '他'}\n"
            f"她叫：{_self_name()}（QQ 上叫「大肥鱼」）\n\n"
            "白天的碎片（编号｜时间｜内容）：\n" + "\n".join(lines)
        )

    async def consolidate(
        self, day: str, uid: int, *, force: bool = False, persona: str | None = None
    ) -> dict[str, Any]:
        """把某天某人的情节碎片重组成几张情节卡。

        碎片只归档、不删除（archived=1）：巩固成功后它们不再进 prompt，
        但原文还留着，随时能翻出来。force=True 时连已归档的碎片一起重做。

        碎片多的一天按时间切块巩固（90 条一块、每块一次调用）：
        一次塞上百条进 prompt，模型只会记得开头几件事，后面的细节全被略过去。

        persona 显式传人：补跑历史数据时，那些碎片可能记在已经停用的角色卡
        名下（如换皮之前的旧 persona），不能靠当前上下文去推。
        """
        slug = persona or _p()
        if not settings.memory_episodes_enabled:
            return {"skipped": "disabled"}
        if not self.brain.ready:
            return {"skipped": "brain not ready"}
        key = (str(day), int(uid))
        if not force and time.time() < self._backoff_until("consolidate", day, uid):
            return {"skipped": "backoff", "day": day, "uid": uid}
        rows = self.store.events_of_day(
            day, user_id=uid, persona=slug, include_archived=force
        )
        if not rows:
            return {"skipped": "no events", "day": day, "uid": uid}
        min_events = max(1, int(settings.memory_episode_min_events))
        if len(rows) < min_events and not force:
            return {"skipped": "too few events", "day": day, "uid": uid, "events": len(rows)}

        max_cards = max(1, int(settings.memory_episode_max_cards))
        chunk_size = 90
        if len(rows) <= chunk_size:
            chunks = [rows]
            per_chunk = max_cards
        else:
            window = rows[-(chunk_size * 4):]
            chunks = [window[i:i + chunk_size] for i in range(0, len(window), chunk_size)]
            per_chunk = max(3, min(4, max_cards))
        old_ids: list[int] = []
        if force:
            old_ids = [
                int(item["id"])
                for item in self.store.episodes_for_day(day, uid, persona=slug)
            ]

        used: set[int] = set()
        written: list[dict[str, Any]] = []
        errors: list[str] = []
        raw_text = ""
        for chunk in chunks:
            by_id = {int(item["id"]): item for item in chunk}
            payload = self._episode_payload(day, uid, chunk)
            system = (
                CONSOLIDATE_SYSTEM.replace("{name}", _self_name())
                .replace("{max_cards}", str(min(per_chunk, len(chunk))))
            )
            data: dict[str, Any] = {}
            fatal = False
            for _ in range(2):
                try:
                    out = await self.brain.complete(
                        [
                            {"role": "system", "content": system},
                            {"role": "user", "content": payload},
                        ],
                        temperature=0.4,
                        max_tokens=4000,
                        model=settings.background_model,
                    )
                except BrainError as exc:
                    errors.append(str(exc))
                    fatal = True
                    break
                raw_text = out.get("text") or ""
                data = _parse_json(raw_text)
                if data.get("episodes"):
                    break
            if fatal:
                break
            cards = data.get("episodes") or []
            if not cards and raw_text:
                cards = _salvage_episodes(raw_text)
                if cards:
                    log.info("巩固输出被截断，捞回 %s 张完整的卡 day=%s uid=%s", len(cards), day, uid)
            if not isinstance(cards, list):
                cards = []
            for card in cards[:per_chunk]:
                if not isinstance(card, dict):
                    continue
                title = " ".join(str(card.get("title") or "").split()).strip()[:30]
                summary = " ".join(str(card.get("summary") or "").split()).strip()
                if not title or len(summary) < 40:
                    continue
                ids: list[int] = []
                for raw in card.get("event_ids") or []:
                    try:
                        event_id = int(raw)
                    except (TypeError, ValueError):
                        continue
                    if event_id in by_id and event_id not in used:
                        ids.append(event_id)
                if not ids:
                    continue
                try:
                    salience = max(0.0, min(1.0, float(card.get("salience") or 0.4)))
                except (TypeError, ValueError):
                    salience = 0.4
                episode_id = self.store.add_episode(
                    day,
                    uid,
                    title=title,
                    summary=summary,
                    emotion=str(card.get("emotion") or "")[:20] or None,
                    salience=salience,
                    source_ids=ids,
                    persona=slug,
                )
                self.store.archive_events(ids, episode_id=episode_id)
                used.update(ids)
                written.append({"id": episode_id, "title": title, "events": len(ids)})

        if not written:
            attempts = int(self._fail_counts.get(key, 0)) + 1
            self._fail_counts[key] = attempts
            if errors:
                # 调用本身失败（超时/网络/空返回），一小时后再试，别每拍都烧调用
                delay = 3600.0
            else:
                # 解析失败或模型没给卡：多半换个时点就好，短退避逐次翻倍
                delay = min(3600.0, 300.0 * (2 ** (attempts - 1)))
            self._backoff_set("consolidate", day, uid, delay)
            msg = errors[-1] if errors else "empty consolidation"
            self.stats["last_error"] = msg
            log.warning(
                "巩固没有产出情节卡 day=%s uid=%s err=%s attempts=%s retry_in=%ss raw=%r",
                day,
                uid,
                msg,
                attempts,
                int(delay),
                raw_text[:200],
            )
            return {"error": msg, "day": day, "uid": uid, "retry_in": int(delay)}

        # 模型漏掉的碎片也归档：它们进过原文，只是不值得单独成卡
        all_ids = {int(item["id"]) for item in rows}
        leftovers = [i for i in all_ids if i not in used]
        if leftovers:
            self.store.archive_events(leftovers)
        if old_ids:
            self.store.delete_episodes(old_ids)
        self.stats["consolidations"] += 1
        self.stats["episodes"] += len(written)
        self._backoff_clear("consolidate", day, uid)
        self._fail_counts.pop(key, None)
        log.info(
            "巩固完成 day=%s uid=%s chunks=%s cards=%s events=%s leftovers=%s",
            day,
            uid,
            len(chunks),
            len(written),
            len(used),
            len(leftovers),
        )
        return {
            "day": day,
            "uid": uid,
            "cards": written,
            "chunks": len(chunks),
            "events": len(used),
            "leftovers": len(leftovers),
        }

    async def consolidate_pending(
        self,
        *,
        through_day: str | None = None,
        include_day: bool = False,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        """补跑漏掉的巩固（进程没开过夜、或刚上线时把历史几天的碎片补上）。"""
        from . import personas

        if not settings.memory_episodes_enabled or not self.brain.ready:
            return []
        day = through_day or datetime.now().strftime("%Y-%m-%d")
        pairs = self.store.pending_consolidation(day, include_day=include_day, limit=limit)
        results: list[dict[str, Any]] = []
        for row in pairs:
            uid = int(row["user_id"])
            persona = str(row.get("persona") or "")
            token = personas.use(persona) if persona else None
            try:
                res = await self.consolidate(str(row["day"]), uid, persona=persona or None)
            except Exception as exc:  # noqa: BLE001
                log.exception("补巩固失败 day=%s uid=%s", row["day"], uid)
                res = {"error": repr(exc)}
            finally:
                if token is not None:
                    personas.reset(token)
            results.append({"day": str(row["day"]), "uid": uid, **res})
        return results
