"""SQLite 持久化：消息流水 + 审计日志 + 键值状态。

同步 sqlite3 + 线程锁。调用方在事件循环里直接调（单次操作微秒级），
量大时再考虑丢线程池。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    time        INTEGER NOT NULL,
    message_id  INTEGER,
    message_type TEXT,
    sub_type    TEXT,
    group_id    INTEGER,
    user_id     INTEGER,
    sender_name TEXT,
    sender_card TEXT,
    direction   TEXT NOT NULL DEFAULT 'in',
    raw_message TEXT,
    segments    TEXT,
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_group_time ON messages(group_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_messages_user_time  ON messages(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_messages_mid        ON messages(message_id);

CREATE TABLE IF NOT EXISTS audit (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      INTEGER NOT NULL,
    actor   TEXT,
    action  TEXT NOT NULL,
    params  TEXT,
    result  TEXT,
    ok      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit(id DESC);

CREATE TABLE IF NOT EXISTS kv (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memories (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      INTEGER NOT NULL,
    kind    TEXT NOT NULL DEFAULT 'fact',
    user_id INTEGER,
    content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_memories_at ON memories(id DESC);

-- 情节记忆：一轮对话/一天里发生过什么，带情绪与显著度
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          INTEGER NOT NULL,
    user_id     INTEGER,
    kind        TEXT NOT NULL DEFAULT 'chat',
    summary     TEXT NOT NULL,
    emotion     TEXT,
    salience    REAL NOT NULL DEFAULT 0.5,
    source      TEXT,
    source_msg_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_events_at     ON events(id DESC);
CREATE INDEX IF NOT EXISTS idx_events_user   ON events(user_id, id DESC);

-- 情节卡：夜里把当天的事件碎片重组成「她真的记得的几件事」。
-- 原始 events 保留但不进 prompt，随时可以还原（archived 置回 0）。
CREATE TABLE IF NOT EXISTS episodes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         INTEGER NOT NULL,
    day        TEXT NOT NULL,
    user_id    INTEGER NOT NULL,
    persona    TEXT NOT NULL DEFAULT 'shenzhiwei',
    title      TEXT NOT NULL,
    summary    TEXT NOT NULL,
    emotion    TEXT,
    salience   REAL NOT NULL DEFAULT 0.5,
    source_ids TEXT,
    source     TEXT
);
CREATE INDEX IF NOT EXISTS idx_episodes_user ON episodes(persona, user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_episodes_day  ON episodes(day DESC, user_id);

-- 自我叙事：她自己的时间线（日程、发生的小事、念头）
CREATE TABLE IF NOT EXISTS life_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      INTEGER NOT NULL,
    day     TEXT NOT NULL,
    kind    TEXT NOT NULL DEFAULT 'event',
    content TEXT NOT NULL,
    mood    TEXT,
    tags    TEXT
);
CREATE INDEX IF NOT EXISTS idx_life_day ON life_log(day, id DESC);

-- 每日小结
CREATE TABLE IF NOT EXISTS day_summary (
    day        TEXT PRIMARY KEY,
    at         INTEGER NOT NULL,
    summary    TEXT NOT NULL,
    mood       TEXT,
    highlights TEXT
);

CREATE TABLE IF NOT EXISTS images (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         INTEGER NOT NULL,
    digest     TEXT UNIQUE,
    path       TEXT,
    kind       TEXT,
    summary    TEXT,
    sender_id  INTEGER,
    message_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_images_at ON images(id DESC);


CREATE TABLE IF NOT EXISTS stickers (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           INTEGER NOT NULL,
    digest       TEXT UNIQUE,
    path         TEXT,
    summary      TEXT,
    tags         TEXT,
    note         TEXT,
    sender_id    INTEGER,
    message_id   INTEGER,
    rating       REAL NOT NULL DEFAULT 0,
    used_count   INTEGER NOT NULL DEFAULT 0,
    last_used_at INTEGER,
    persona      TEXT
);
CREATE INDEX IF NOT EXISTS idx_stickers_at ON stickers(id DESC);


CREATE TABLE IF NOT EXISTS qzone_feeds (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            INTEGER NOT NULL,
    tid           TEXT UNIQUE,
    uin           INTEGER,
    nickname      TEXT,
    content       TEXT,
    created_time  INTEGER,
    comment_count INTEGER,
    like_count    INTEGER,
    pic_count     INTEGER,
    persona       TEXT
);
CREATE INDEX IF NOT EXISTS idx_qzone_feeds_at ON qzone_feeds(id DESC);


CREATE TABLE IF NOT EXISTS day_notes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         INTEGER NOT NULL,
    day        TEXT NOT NULL,
    user_id    INTEGER NOT NULL,
    summary    TEXT,
    mood       TEXT,
    highlights TEXT,
    persona    TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_day_notes_day_user ON day_notes(day, user_id);

CREATE TABLE IF NOT EXISTS presence (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    at       INTEGER NOT NULL,
    day      TEXT NOT NULL,
    persona  TEXT NOT NULL DEFAULT 'xiaojingyu',
    place    TEXT,
    doing    TEXT,
    progress INTEGER NOT NULL DEFAULT 0,
    energy   TEXT,
    interrupt TEXT,
    until    INTEGER,
    source   TEXT
);
CREATE INDEX IF NOT EXISTS idx_presence_persona ON presence(persona, id DESC);

CREATE TABLE IF NOT EXISTS thoughts (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        REAL NOT NULL,
    persona   TEXT NOT NULL DEFAULT 'xiaojingyu',
    user_id   INTEGER,
    kind      TEXT NOT NULL DEFAULT 'idle',
    content   TEXT NOT NULL,
    salience  REAL NOT NULL DEFAULT 0.4,
    used_at   REAL,
    source    TEXT
);
CREATE INDEX IF NOT EXISTS idx_thoughts_at ON thoughts(id DESC);
CREATE INDEX IF NOT EXISTS idx_thoughts_persona ON thoughts(persona, id DESC);

CREATE TABLE IF NOT EXISTS day_memo (
    day          TEXT NOT NULL,
    user_id      INTEGER NOT NULL,
    persona      TEXT NOT NULL DEFAULT 'shenzhiwei',
    memo         TEXT NOT NULL DEFAULT '',
    last_msg_id  INTEGER NOT NULL DEFAULT 0,
    msg_count    INTEGER NOT NULL DEFAULT 0,
    updated_at   REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (day, user_id, persona)
);

CREATE TABLE IF NOT EXISTS trait_marks (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      INTEGER NOT NULL,
    persona TEXT NOT NULL DEFAULT 'xiaojingyu',
    kind    TEXT NOT NULL DEFAULT 'event',
    source  TEXT,
    note    TEXT,
    dims    TEXT,
    before  TEXT,
    after   TEXT
);
CREATE INDEX IF NOT EXISTS idx_trait_marks_at ON trait_marks(id DESC);

CREATE TABLE IF NOT EXISTS relationships (
    persona         TEXT NOT NULL,
    user_id         INTEGER NOT NULL,
    stage           TEXT NOT NULL DEFAULT '客气',
    warmth          REAL NOT NULL DEFAULT 20,
    tension         REAL NOT NULL DEFAULT 0,
    trust           REAL NOT NULL DEFAULT 50,
    baseline_warmth REAL NOT NULL DEFAULT 20,
    note            TEXT DEFAULT '',
    last_event_at   REAL,
    last_conflict_at REAL,
    cold_until      REAL,
    updated_at      REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (persona, user_id)
);

CREATE TABLE IF NOT EXISTS relationship_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           REAL NOT NULL,
    persona      TEXT NOT NULL,
    user_id      INTEGER NOT NULL,
    kind         TEXT NOT NULL,
    delta_warmth REAL NOT NULL DEFAULT 0,
    delta_tension REAL NOT NULL DEFAULT 0,
    reason       TEXT,
    source_msg_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_relationship_events_user ON relationship_events(persona, user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_day_notes_user ON day_notes(user_id, id DESC);

-- 世界状态账本：她对外说过的事实（地点/在做什么/道具），带有效期。
CREATE TABLE IF NOT EXISTS world_state (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    persona     TEXT NOT NULL DEFAULT 'xiaojingyu',
    scope       TEXT NOT NULL,
    key         TEXT NOT NULL,
    value       TEXT NOT NULL,
    source      TEXT,
    confidence  REAL NOT NULL DEFAULT 0.8,
    valid_from  REAL,
    valid_until REAL,
    updated_at  REAL NOT NULL,
    UNIQUE(persona, scope, key)
);
CREATE INDEX IF NOT EXISTS idx_world_scope ON world_state(scope, updated_at DESC);

-- 好友作息画像：只描述「聊天记录里他什么时候出现过」，不是他的真实作息。
CREATE TABLE IF NOT EXISTS initiatives (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         REAL NOT NULL,
    persona    TEXT NOT NULL DEFAULT '',
    user_id    INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    content    TEXT NOT NULL,
    source     TEXT,
    digest     TEXT,
    score      REAL NOT NULL DEFAULT 0,
    status     TEXT NOT NULL DEFAULT 'pending',
    reason     TEXT,
    expires_at REAL,
    fired_at   REAL
);
CREATE INDEX IF NOT EXISTS idx_initiatives_user ON initiatives(user_id, status, id DESC);
CREATE INDEX IF NOT EXISTS idx_initiatives_digest ON initiatives(digest, at DESC);

CREATE TABLE IF NOT EXISTS friend_profile (
    user_id       INTEGER PRIMARY KEY,
    total         INTEGER NOT NULL DEFAULT 0,
    hour_hist     TEXT,
    recent_total  INTEGER NOT NULL DEFAULT 0,
    recent_hist   TEXT,
    window_days   INTEGER NOT NULL DEFAULT 7,
    computed_at   REAL NOT NULL DEFAULT 0
);

-- 夜间自省：她自己翻工程后的复盘报告与优化提案（只读阅读，不落任何写操作）。
CREATE TABLE IF NOT EXISTS self_reviews (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        REAL NOT NULL,
    day       TEXT NOT NULL,
    model     TEXT,
    message   TEXT,
    proposals TEXT,
    error     TEXT,
    delivered INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_self_reviews_day ON self_reviews(day DESC, id DESC);

"""


def _json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return json.dumps(str(value), ensure_ascii=False)


def _stage_of(warmth: float, tension: float, cold_until: float | None) -> str:
    """把温度/张力映射成关系阶段。"""
    now = time.time()
    if cold_until and cold_until > now:
        return "冷战"
    if tension > 60:
        return "生分"
    if warmth < 20:
        return "生分"
    if warmth < 35:
        return "客气"
    if warmth < 55:
        return "熟络"
    if warmth < 75:
        return "亲近"
    return "黏人"



class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        try:
            self._db.execute("PRAGMA busy_timeout = 8000")
            self._db.execute("PRAGMA journal_mode = WAL")
            self._db.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.OperationalError:
            pass
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)
            self._migrate()
            self._db.commit()

    def _migrate(self) -> None:
        """老库平滑升级：后加的列。"""
        cols = {row["name"] for row in self._db.execute("PRAGMA table_info(memories)")}
        for name, ddl in (
            ("source", "TEXT"),
            ("salience", "REAL NOT NULL DEFAULT 0.5"),
            ("last_used_at", "INTEGER"),
            ("weight", "REAL NOT NULL DEFAULT 1.0"),
            ("embedding", "BLOB"),
            ("embedding_model", "TEXT"),
            ("archived", "INTEGER NOT NULL DEFAULT 0"),
            ("superseded_by", "INTEGER"),
        ):
            if name not in cols:
                self._db.execute(f"ALTER TABLE memories ADD COLUMN {name} {ddl}")
        cols = {row["name"] for row in self._db.execute("PRAGMA table_info(events)")}
        for name, ddl in (
            ("mood_delta", "TEXT"),
            # 夜间巩固后：碎片归档，不再进 prompt；episode_id 指回它被并进的那张情节卡
            ("archived", "INTEGER NOT NULL DEFAULT 0"),
            ("episode_id", "INTEGER"),
            ("embedding", "BLOB"),
            ("embedding_model", "TEXT"),
        ):
            if name not in cols:
                self._db.execute(f"ALTER TABLE events ADD COLUMN {name} {ddl}")
        # 语音转写 / 识图描述：存一份「人话」版本，重建历史时优先用它
        cols = {row["name"] for row in self._db.execute("PRAGMA table_info(messages)")}
        if "text" not in cols:
            self._db.execute("ALTER TABLE messages ADD COLUMN text TEXT")
        # 多角色：记忆 / 情节 / 生活线 按角色隔离，老数据归到第一张卡
        cols = {row["name"] for row in self._db.execute("PRAGMA table_info(qzone_feeds)")}
        for name, ddl in (
            ("liked", "INTEGER NOT NULL DEFAULT 0"),
            ("comment_text", "TEXT"),
            ("interacted_at", "INTEGER"),
            ("interest", "REAL"),
            ("verdict_reason", "TEXT"),
            ("verdict_at", "INTEGER"),
        ):
            if name not in cols:
                self._db.execute(f"ALTER TABLE qzone_feeds ADD COLUMN {name} {ddl}")
        cols = {row["name"] for row in self._db.execute("PRAGMA table_info(images)")}
        if "summary_version" not in cols:
            self._db.execute(
                "ALTER TABLE images ADD COLUMN summary_version INTEGER NOT NULL DEFAULT 0"
            )
        for table in ("memories", "events", "life_log", "day_summary"):
            cols = {row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")}
            if "persona" not in cols:
                self._db.execute(
                    f"ALTER TABLE {table} ADD COLUMN persona TEXT NOT NULL DEFAULT 'shenzhiwei'"
                )

    # ---------- 消息 ----------

    def add_message(
        self,
        *,
        time_: int,
        message_id: int | None,
        message_type: str | None,
        sub_type: str | None = None,
        group_id: int | None = None,
        user_id: int | None = None,
        sender_name: str | None = None,
        sender_card: str | None = None,
        direction: str = "in",
        raw_message: str | None = None,
        segments: Any = None,
    ) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO messages (time, message_id, message_type, sub_type, group_id,"
                " user_id, sender_name, sender_card, direction, raw_message, segments, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    time_,
                    message_id,
                    message_type,
                    sub_type,
                    group_id,
                    user_id,
                    sender_name,
                    sender_card,
                    direction,
                    raw_message,
                    _json(segments) if segments is not None else None,
                    int(time.time()),
                ),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def set_message_text(self, message_id: int | None, text: str, *, direction: str = "in") -> None:
        """把语音转写 / 图片描述回写到消息上，重建历史时就不用再看 [语音]/[表情包]。"""
        if not message_id or not text:
            return
        with self._lock:
            self._db.execute(
                "UPDATE messages SET text = ? WHERE message_id = ? AND direction = ?",
                (text, int(message_id), direction),
            )
            self._db.commit()

    def messages(
        self,
        *,
        group_id: int | None = None,
        user_id: int | None = None,
        direction: str | None = None,
        limit: int = 50,
        before_id: int | None = None,
        after_id: int | None = None,
        keyword: str | None = None,
        oldest_first: bool = False,
        since: float | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        clauses: list[str] = []
        args: list[Any] = []
        if group_id is not None:
            clauses.append("group_id = ?")
            args.append(group_id)
        if user_id is not None:
            clauses.append("user_id = ?")
            args.append(user_id)
        if direction:
            clauses.append("direction = ?")
            args.append(direction)
        if before_id:
            clauses.append("id < ?")
            args.append(before_id)
        if after_id:
            clauses.append("id > ?")
            args.append(after_id)
        if since is not None:
            clauses.append("CAST(time AS REAL) >= ?")
            args.append(float(since))
        if keyword:
            clauses.append("raw_message LIKE ?")
            args.append(f"%{keyword}%")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order = "ASC" if oldest_first else "DESC"
        sql = f"SELECT * FROM messages {where} ORDER BY id {order} LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            if item.get("segments"):
                try:
                    item["segments"] = json.loads(item["segments"])
                except Exception:
                    pass
            out.append(item)
        if not oldest_first:
            out.reverse()
        return out

    def last_message_at(self, *, user_id: int | None = None, direction: str | None = None) -> float | None:
        """最近一条消息的时间戳（用于判断「他多久没说话了」）。"""
        clauses: list[str] = []
        args: list[Any] = []
        if user_id is not None:
            clauses.append("user_id = ?")
            args.append(user_id)
        if direction:
            clauses.append("direction = ?")
            args.append(direction)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            row = self._db.execute(
                f"SELECT time FROM messages {where} ORDER BY id DESC LIMIT 1", args
            ).fetchone()
        if row is None:
            return None
        try:
            return float(row["time"])
        except (TypeError, ValueError):
            return None

    # ---------- 审计 ----------

    def audit(self, actor: str, action: str, params: Any, result: Any, ok: bool) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO audit (at, actor, action, params, result, ok) VALUES (?,?,?,?,?,?)",
                (int(time.time()), actor, action, _json(params), _json(result), 1 if ok else 0),
            )
            self._db.commit()

    def audits(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    # ---------- 夜间自省 ----------

    def add_self_review(
        self,
        day: str,
        *,
        model: str | None = None,
        message: str = "",
        proposals: list[dict[str, Any]] | None = None,
        error: str | None = None,
    ) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO self_reviews (at, day, model, message, proposals, error) VALUES (?,?,?,?,?,?)",
                (int(time.time()), day, model, message, _json(proposals or []), error),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def self_reviews(self, *, limit: int = 10, day: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        sql = "SELECT * FROM self_reviews"
        args: list[Any] = []
        if day:
            sql += " WHERE day = ?"
            args.append(day)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [self._self_review_row(row) for row in rows]

    def latest_self_review(self, *, delivered: bool | None = None) -> dict[str, Any] | None:
        sql = "SELECT * FROM self_reviews"
        args: list[Any] = []
        if delivered is not None:
            sql += " WHERE delivered = ?"
            args.append(1 if delivered else 0)
        sql += " ORDER BY id DESC LIMIT 1"
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
        return self._self_review_row(row) if row is not None else None

    def mark_self_review_delivered(self, review_id: int) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE self_reviews SET delivered = 1 WHERE id = ?", (int(review_id),)
            )
            self._db.commit()

    @staticmethod
    def _self_review_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        try:
            item["proposals"] = json.loads(item.get("proposals") or "[]")
        except Exception:
            item["proposals"] = []
        return item

    # ---------- kv ----------

    def set_kv(self, key: str, value: Any) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (key, _json(value)),
            )
            self._db.commit()

    def get_kv(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._db.execute("SELECT v FROM kv WHERE k = ?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["v"])
        except Exception:
            return default

    def delete_kv(self, key: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM kv WHERE k = ?", (key,))
            self._db.commit()

    # ---------- 长期记忆 ----------

    def add_memory(
        self,
        content: str,
        *,
        kind: str = "fact",
        user_id: int | None = None,
        source: str = "chat",
        salience: float = 0.5,
        persona: str | None = None,
    ) -> int:
        content = " ".join(str(content).split()).strip()
        if not content:
            raise ValueError("记忆内容不能为空")
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO memories (at, kind, user_id, content, source, salience, persona)"
                " VALUES (?,?,?,?,?,?,COALESCE(?, 'shenzhiwei'))",
                (
                    int(time.time()),
                    kind,
                    user_id,
                    content[:1000],
                    source,
                    float(salience),
                    persona,
                ),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def memories(
        self,
        *,
        limit: int = 50,
        user_id: int | None = None,
        persona: str | None = None,
        kind: str | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        clauses = ["1=1"]
        args: list[Any] = []
        if user_id is not None:
            clauses.append("(user_id = ? OR user_id IS NULL)")
            args.append(user_id)
        if persona:
            clauses.append("persona = ?")
            args.append(persona)
        if kind:
            clauses.append("kind = ?")
            args.append(kind)
        sql = f"SELECT * FROM memories WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def search_memories(
        self,
        *,
        user_id: int | None = None,
        terms: list[str] | None = None,
        limit: int = 12,
        max_age_days: int = 365,
        persona: str | None = None,
    ) -> list[dict[str, Any]]:
        """关键词 + 时间衰减 + 显著度的粗检索（无向量库时的够用版）。"""
        limit = max(1, min(int(limit), 100))
        since = int(time.time()) - max_age_days * 86400
        sql = "SELECT * FROM memories WHERE at >= ? AND archived = 0"
        args: list[Any] = [since]
        if user_id is not None:
            sql += " AND (user_id = ? OR user_id IS NULL)"
            args.append(user_id)
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        terms = [t.lower() for t in (terms or []) if len(t) >= 1]

        def score(row: dict[str, Any]) -> float:
            text = str(row.get("content") or "").lower()
            hit = sum(1.0 for t in terms if t in text)
            age_days = max(0.0, (time.time() - (row.get("at") or 0)) / 86400)
            recency = 0.5 ** (age_days / 30.0)
            salience = float(row.get("salience") or 0.5)
            return hit * 2.0 + recency * 1.0 + salience * 0.5

        items = [dict(row) for row in rows]
        items.sort(key=score, reverse=True)
        return items[:limit]

    def touch_memories(self, ids: list[int]) -> None:
        if not ids:
            return
        now = int(time.time())
        with self._lock:
            self._db.executemany(
                "UPDATE memories SET last_used_at = ? WHERE id = ?",
                [(now, int(i)) for i in ids],
            )
            self._db.commit()

    def delete_memory(self, memory_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM memories WHERE id = ?", (int(memory_id),))
            self._db.commit()
            return cur.rowcount > 0

    # ---------- 记忆向量 ----------

    def set_memory_embedding(self, memory_id: int, blob: bytes, model: str = "") -> None:
        self.set_memory_embeddings([(int(memory_id), blob)], model=model)

    def set_memory_embeddings(self, items: list[tuple[int, bytes]], model: str = "") -> None:
        """一次事务写一批向量，避免和常驻桥接抢锁。"""
        if not items:
            return
        with self._lock:
            self._db.executemany(
                "UPDATE memories SET embedding = ?, embedding_model = ? WHERE id = ?",
                [(blob, model or None, int(memory_id)) for memory_id, blob in items],
            )
            self._db.commit()

    def memories_missing_embedding(self, *, limit: int = 40, persona: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT id, content FROM memories WHERE embedding IS NULL AND archived = 0"
        args: list[Any] = []
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY id ASC LIMIT ?"
        args.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def memory_vectors(self, *, user_id: int | None = None, persona: str | None = None, limit: int = 4000) -> list[dict[str, Any]]:
        sql = (
            "SELECT id, at, kind, content, salience, weight, last_used_at, user_id, embedding "
            "FROM memories WHERE embedding IS NOT NULL AND archived = 0"
        )
        args: list[Any] = []
        if user_id is not None:
            sql += " AND (user_id = ? OR user_id IS NULL)"
            args.append(int(user_id))
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(int(limit), 20000)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def memory_embedding_stats(self, *, persona: str | None = None) -> dict[str, Any]:
        sql = "SELECT COUNT(*) AS total, SUM(CASE WHEN embedding IS NOT NULL THEN 1 ELSE 0 END) AS embedded,"               " SUM(CASE WHEN archived = 1 THEN 1 ELSE 0 END) AS archived FROM memories"
        args: list[Any] = []
        if persona:
            sql += " WHERE persona = ?"
            args.append(persona)
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
        data = dict(row) if row else {}
        total = int(data.get("total") or 0)
        embedded = int(data.get("embedded") or 0)
        return {
            "total": total,
            "embedded": embedded,
            "missing": max(0, total - embedded),
            "archived": int(data.get("archived") or 0),
        }

    def archive_memories(self, ids: list[int], *, superseded_by: int | None = None) -> int:
        if not ids:
            return 0
        with self._lock:
            self._db.executemany(
                "UPDATE memories SET archived = 1, superseded_by = ? WHERE id = ?",
                [(superseded_by, int(i)) for i in ids],
            )
            self._db.commit()
        return len(ids)

    def memories_for_hygiene(self, *, persona: str | None = None, limit: int = 3000) -> list[dict[str, Any]]:
        sql = (
            "SELECT id, at, kind, content, salience, weight, last_used_at, user_id, persona, embedding "
            "FROM memories WHERE archived = 0"
        )
        args: list[Any] = []
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(int(limit), 20000)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    # ---------- 情节记忆 ----------

    def add_event(
        self,
        summary: str,
        *,
        user_id: int | None = None,
        kind: str = "chat",
        emotion: str | None = None,
        salience: float = 0.5,
        source: str | None = None,
        source_msg_id: int | None = None,
        mood_delta: Any = None,
        persona: str | None = None,
    ) -> int:
        summary = " ".join(str(summary).split()).strip()
        if not summary:
            raise ValueError("事件内容不能为空")
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO events (at, user_id, kind, summary, emotion, salience, source,"
                " source_msg_id, mood_delta, persona) VALUES (?,?,?,?,?,?,?,?,?,COALESCE(?, 'shenzhiwei'))",
                (
                    int(time.time()),
                    user_id,
                    kind,
                    summary[:1200],
                    emotion,
                    float(salience),
                    source,
                    source_msg_id,
                    _json(mood_delta) if mood_delta is not None else None,
                    persona,
                ),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def events(
        self,
        *,
        user_id: int | None = None,
        limit: int = 20,
        kind: str | None = None,
        since: int | None = None,
        persona: str | None = None,
        archived: bool | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        clauses = ["1=1"]
        args: list[Any] = []
        if user_id is not None:
            clauses.append("user_id = ?")
            args.append(user_id)
        if kind:
            clauses.append("kind = ?")
            args.append(kind)
        if since:
            clauses.append("at >= ?")
            args.append(int(since))
        if persona:
            clauses.append("persona = ?")
            args.append(persona)
        if archived is not None:
            clauses.append("archived = ?")
            args.append(1 if archived else 0)
        sql = f"SELECT * FROM events WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def set_event_embeddings(self, items: list[tuple[int, bytes]], model: str = "") -> None:
        if not items:
            return
        with self._lock:
            self._db.executemany(
                "UPDATE events SET embedding = ?, embedding_model = ? WHERE id = ?",
                [(blob, model or None, int(event_id)) for event_id, blob in items],
            )
            self._db.commit()

    def events_missing_embedding(self, *, limit: int = 40, persona: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT id, summary FROM events WHERE embedding IS NULL AND archived = 0"
        args: list[Any] = []
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY id ASC LIMIT ?"
        args.append(max(1, min(int(limit), 500)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def event_vectors(
        self,
        *,
        user_id: int | None = None,
        persona: str | None = None,
        limit: int = 3000,
    ) -> list[dict[str, Any]]:
        sql = (
            "SELECT id, at, summary, emotion, salience, user_id, embedding FROM events"
            " WHERE embedding IS NOT NULL AND archived = 0"
        )
        args: list[Any] = []
        if user_id is not None:
            sql += " AND (user_id = ? OR user_id IS NULL)"
            args.append(int(user_id))
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(int(limit), 20000)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def event_embedding_stats(self) -> dict[str, Any]:
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS total,"
                " SUM(CASE WHEN embedding IS NOT NULL THEN 1 ELSE 0 END) AS embedded"
                " FROM events WHERE archived = 0"
            ).fetchone()
        data = dict(row) if row else {}
        total = int(data.get("total") or 0)
        embedded = int(data.get("embedded") or 0)
        return {"total": total, "embedded": embedded, "missing": max(0, total - embedded)}

    def events_of_day(
        self,
        day: str,
        *,
        user_id: int | None = None,
        persona: str | None = None,
        include_archived: bool = False,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """某一天的情节碎片（按发生的先后，从旧到新）。"""
        since = int(datetime.strptime(day, "%Y-%m-%d").timestamp())
        until = since + 86400
        clauses = ["at >= ?", "at < ?"]
        args: list[Any] = [since, until]
        if user_id is not None:
            clauses.append("user_id = ?")
            args.append(int(user_id))
        if persona:
            clauses.append("persona = ?")
            args.append(persona)
        if not include_archived:
            clauses.append("archived = 0")
        sql = f"SELECT * FROM events WHERE {' AND '.join(clauses)} ORDER BY id ASC LIMIT ?"
        args.append(max(1, min(int(limit), 2000)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def delete_event(self, event_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM events WHERE id = ?", (int(event_id),))
            self._db.commit()
            return cur.rowcount > 0

    # ---------- 情节卡（夜间巩固的产物） ----------

    def add_episode(
        self,
        day: str,
        user_id: int,
        *,
        title: str,
        summary: str,
        emotion: str | None = None,
        salience: float = 0.5,
        source_ids: list[int] | None = None,
        persona: str | None = None,
        source: str = "consolidation",
    ) -> int:
        title = " ".join(str(title).split()).strip()
        summary = " ".join(str(summary).split()).strip()
        if not title or not summary:
            raise ValueError("情节卡不能为空")
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO episodes (at, day, user_id, persona, title, summary, emotion,"
                " salience, source_ids, source) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    int(time.time()),
                    day,
                    int(user_id),
                    persona or "shenzhiwei",
                    title[:60],
                    summary[:1200],
                    (emotion or None),
                    float(salience),
                    _json(source_ids or []),
                    source,
                ),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def episodes(
        self,
        *,
        user_id: int | None = None,
        limit: int = 20,
        persona: str | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        clauses = ["1=1"]
        args: list[Any] = []
        if user_id is not None:
            clauses.append("user_id = ?")
            args.append(int(user_id))
        if persona:
            clauses.append("persona = ?")
            args.append(persona)
        sql = f"SELECT * FROM episodes WHERE {' AND '.join(clauses)} ORDER BY day DESC, id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def episodes_window(
        self,
        user_id: int,
        since_day: str,
        *,
        k: int = 6,
        persona: str | None = None,
    ) -> list[dict[str, Any]]:
        """最近若干天里最值得回想的情节卡：先按显著度挑，再按时间从新到旧排。"""
        k = max(1, min(int(k), 50))
        sql = "SELECT * FROM episodes WHERE user_id = ? AND day >= ?"
        args: list[Any] = [int(user_id), since_day]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY salience DESC, day DESC, id DESC LIMIT ?"
        args.append(k)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        picked = [dict(row) for row in rows]
        picked.sort(key=lambda item: (str(item.get("day") or ""), int(item.get("id") or 0)), reverse=True)
        return picked

    def delete_episodes(self, ids: list[int]) -> int:
        ids = [int(i) for i in ids if i]
        if not ids:
            return 0
        with self._lock:
            cur = self._db.executemany("DELETE FROM episodes WHERE id = ?", [(i,) for i in ids])
            self._db.commit()
            return len(ids)

    def episodes_for_day(
        self, day: str, user_id: int, *, persona: str | None = None
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM episodes WHERE day = ? AND user_id = ?"
        args: list[Any] = [day, int(user_id)]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY id ASC"
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def archive_events(self, ids: list[int], *, episode_id: int | None = None) -> int:
        """把碎片标成「已巩固」：不再进 prompt，但一条都不删。"""
        ids = [int(i) for i in ids if i]
        if not ids:
            return 0
        with self._lock:
            cur = self._db.executemany(
                "UPDATE events SET archived = 1, episode_id = ? WHERE id = ?",
                [(episode_id, i) for i in ids],
            )
            self._db.commit()
            return len(ids)

    def unarchive_events(self, ids: list[int]) -> int:
        """把碎片退回「未巩固」（重跑某天时用）。"""
        ids = [int(i) for i in ids if i]
        if not ids:
            return 0
        with self._lock:
            self._db.executemany(
                "UPDATE events SET archived = 0, episode_id = NULL WHERE id = ?",
                [(i,) for i in ids],
            )
            self._db.commit()
            return len(ids)

    def pending_consolidation(
        self,
        until_day: str,
        *,
        include_day: bool = False,
        persona: str | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        """还没巩固的（日子 × 人 × 角色），给夜间巩固和补跑用。"""
        until = int(datetime.strptime(until_day, "%Y-%m-%d").timestamp())
        if include_day:
            until += 86400
        sql = (
            "SELECT date(at, 'unixepoch', 'localtime') AS day, user_id, persona, COUNT(*) AS n"
            " FROM events WHERE archived = 0 AND at < ? AND user_id IS NOT NULL"
        )
        args: list[Any] = [until]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " GROUP BY day, user_id, persona ORDER BY day ASC, n DESC LIMIT ?"
        args.append(max(1, min(int(limit), 50)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]


    # ---------- 自我叙事 ----------

    def add_life(
        self,
        content: str,
        *,
        day: str,
        kind: str = "event",
        mood: str | None = None,
        tags: list[str] | None = None,
        persona: str | None = None,
    ) -> int:
        content = " ".join(str(content).split()).strip()
        if not content:
            raise ValueError("生活线内容不能为空")
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO life_log (at, day, kind, content, mood, tags, persona)"
                " VALUES (?,?,?,?,?,?,COALESCE(?, 'shenzhiwei'))",
                (
                    int(time.time()),
                    day,
                    kind,
                    content[:1200],
                    mood,
                    _json(tags or []),
                    persona,
                ),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def life_log(
        self,
        *,
        day: str | None = None,
        kind: str | None = None,
        limit: int = 20,
        persona: str | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        clauses = ["1=1"]
        args: list[Any] = []
        if day:
            clauses.append("day = ?")
            args.append(day)
        if kind:
            clauses.append("kind = ?")
            args.append(kind)
        if persona:
            clauses.append("persona = ?")
            args.append(persona)
        sql = f"SELECT * FROM life_log WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        out = [dict(row) for row in rows]
        for item in out:
            if item.get("tags"):
                try:
                    item["tags"] = json.loads(item["tags"])
                except Exception:
                    pass
        out.reverse()
        return out

    def latest_life_of_kind(
        self, day: str, kind: str, *, persona: str | None = None
    ) -> dict[str, Any] | None:
        sql = "SELECT * FROM life_log WHERE day = ? AND kind = ?"
        args: list[Any] = [day, kind]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY id DESC LIMIT 1"
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def upsert_day_summary(
        self,
        day: str,
        summary: str,
        *,
        mood: str | None = None,
        highlights: Any = None,
        persona: str | None = None,
    ) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO day_summary (day, at, summary, mood, highlights, persona)"
                " VALUES (?,?,?,?,?,COALESCE(?, 'shenzhiwei'))"
                " ON CONFLICT(day) DO UPDATE SET at=excluded.at, summary=excluded.summary,"
                " mood=excluded.mood, highlights=excluded.highlights, persona=excluded.persona",
                (day, int(time.time()), summary, mood, _json(highlights or []), persona),
            )
            self._db.commit()

    def day_summaries(self, limit: int = 30, *, persona: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 365))
        sql = "SELECT * FROM day_summary"
        args: list[Any] = []
        if persona:
            sql += " WHERE persona = ?"
            args.append(persona)
        sql += " ORDER BY day DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def get_day_summary(self, day: str, *, persona: str | None = None) -> dict[str, Any] | None:
        sql = "SELECT * FROM day_summary WHERE day = ?"
        args: list[Any] = [day]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
        return dict(row) if row else None

    # ---------- 统计 ----------

    def add_image(
        self,
        *,
        digest: str,
        path: str,
        kind: str,
        summary: str,
        sender_id: int | None = None,
        message_id: int | None = None,
        version: int = 0,
    ) -> int:
        now = int(time.time())
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO images (at, digest, path, kind, summary, sender_id, message_id, summary_version) "
                "VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(digest) DO UPDATE SET summary = excluded.summary, path = excluded.path, "
                "summary_version = excluded.summary_version",
                (now, digest, path, kind, summary, sender_id, message_id, int(version)),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def image_by_digest(self, digest: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM images WHERE digest = ?", (digest,)).fetchone()
        return dict(row) if row else None

    def image_summary(self, message_id: int) -> dict[str, Any] | None:
        """按消息 ID 找识图缓存（历史重建、表情包识别用）。"""
        with self._lock:
            row = self._db.execute(
                "SELECT id, at, digest, path, kind, summary FROM images WHERE message_id = ?"
                " ORDER BY id DESC LIMIT 1",
                (int(message_id),),
            ).fetchone()
        return dict(row) if row else None

    def images(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM images ORDER BY id DESC LIMIT ?", (int(limit),)
            ).fetchall()
        return [dict(row) for row in rows]

    # ---------- 她收藏的表情包 ----------
    def add_sticker(
        self,
        *,
        digest: str,
        path: str,
        summary: str,
        tags: str = "",
        note: str = "",
        rating: float = 0.0,
        sender_id: int | None = None,
        message_id: int | None = None,
        persona: str | None = None,
    ) -> int:
        now = int(time.time())
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO stickers (at, digest, path, summary, tags, note, sender_id, message_id, rating, persona) "
                "VALUES (?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(digest) DO UPDATE SET summary = excluded.summary, path = excluded.path, "
                "tags = excluded.tags, note = excluded.note, rating = excluded.rating",
                (
                    now,
                    digest,
                    path,
                    summary,
                    tags,
                    note,
                    sender_id,
                    message_id,
                    float(rating),
                    persona,
                ),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def sticker_by_digest(self, digest: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM stickers WHERE digest = ?", (digest,)).fetchone()
        return dict(row) if row else None

    def stickers(self, limit: int = 100, persona: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM stickers"
        args: list[Any] = []
        if persona is not None:
            sql += " WHERE persona IS NULL OR persona = ?"
            args.append(persona)
        sql += " ORDER BY rating DESC, id DESC LIMIT ?"
        args.append(int(limit))
        with self._lock:
            rows = self._db.execute(sql, tuple(args)).fetchall()
        return [dict(row) for row in rows]

    def touch_sticker(self, sticker_id: int) -> None:
        now = int(time.time())
        with self._lock:
            self._db.execute(
                "UPDATE stickers SET used_count = used_count + 1, last_used_at = ? WHERE id = ?",
                (now, int(sticker_id)),
            )
            self._db.commit()

    def delete_sticker(self, sticker_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM stickers WHERE id = ?", (int(sticker_id),))
            self._db.commit()
            return cur.rowcount > 0

    def sticker_stats(self) -> dict[str, Any]:
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS total, "
                "COALESCE(SUM(used_count), 0) AS used, "
                "MAX(last_used_at) AS last_used_at FROM stickers"
            ).fetchone()
        return dict(row) if row else {"total": 0, "used": 0, "last_used_at": None}

    # ---------- 空间动态（她刷到的东西） ----------
    def add_feed(
        self,
        *,
        tid: str,
        uin: int | None = None,
        nickname: str = "",
        content: str = "",
        created_time: int | None = None,
        comment_count: int = 0,
        like_count: int = 0,
        pic_count: int = 0,
        persona: str | None = None,
    ) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO qzone_feeds"
                " (at, tid, uin, nickname, content, created_time, comment_count, like_count, pic_count, persona)"
                " VALUES (?,?,?,?,?,?,?,?,?,COALESCE(?, 'shenzhiwei'))",
                (
                    int(time.time()),
                    tid,
                    uin,
                    (nickname or "")[:40],
                    (content or "")[:500],
                    created_time,
                    int(comment_count or 0),
                    int(like_count or 0),
                    int(pic_count or 0),
                    persona,
                ),
            )
            self._db.commit()
            if cur.rowcount:
                return int(cur.lastrowid or 0)
            row = self._db.execute("SELECT id FROM qzone_feeds WHERE tid = ?", (tid,)).fetchone()
            return int(row["id"]) if row else 0

    def set_verdict(
        self,
        tid: str,
        *,
        interest: float,
        like: bool,
        comment_text: str = "",
        reason: str = "",
    ) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE qzone_feeds SET interest = ?, verdict_reason = ?, verdict_at = ? WHERE tid = ?",
                (float(interest), (reason or "")[:200], int(time.time()), tid),
            )
            if comment_text:
                self._db.execute(
                    "UPDATE qzone_feeds SET comment_text = ? WHERE tid = ?",
                    (comment_text[:300], tid),
                )
            self._db.commit()

    def mark_feed(self, tid: str, *, liked: bool | None = None, comment_text: str | None = None) -> None:
        sets: list[str] = []
        args: list[Any] = []
        if liked is not None:
            sets.append("liked = ?")
            args.append(1 if liked else 0)
        if comment_text is not None:
            sets.append("comment_text = ?")
            args.append(comment_text[:300])
        if not sets:
            return
        sets.append("interacted_at = ?")
        args.append(int(time.time()))
        args.append(tid)
        with self._lock:
            self._db.execute(f"UPDATE qzone_feeds SET {', '.join(sets)} WHERE tid = ?", args)
            self._db.commit()

    def feed_by_tid(self, tid: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM qzone_feeds WHERE tid = ?", (tid,)).fetchone()
        return dict(row) if row else None

    def feeds(self, limit: int = 20, persona: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        sql = "SELECT * FROM qzone_feeds"
        args: list[Any] = []
        if persona:
            sql += " WHERE persona = ?"
            args.append(persona)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def upsert_day_note(
        self,
        day: str,
        user_id: int,
        summary: str,
        *,
        mood: str = "",
        highlights: Any = None,
        persona: str | None = None,
    ) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO day_notes (at, day, user_id, summary, mood, highlights, persona)"
                " VALUES (?,?,?,?,?,?,COALESCE(?, 'shenzhiwei'))"
                " ON CONFLICT(day, user_id) DO UPDATE SET"
                " at = excluded.at, summary = excluded.summary,"
                " mood = excluded.mood, highlights = excluded.highlights",
                (
                    int(time.time()),
                    day,
                    int(user_id),
                    (summary or "")[:2000],
                    (mood or "")[:20],
                    _json(highlights or []),
                    persona,
                ),
            )
            self._db.commit()

    # ------------------------------------------------------------ 性格年轮
    def add_trait_mark(
        self,
        *,
        persona: str | None,
        kind: str,
        source: str,
        note: str,
        dims: dict[str, float],
        before: dict[str, float],
        after: dict[str, float],
    ) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO trait_marks (at, persona, kind, source, note, dims, before, after)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (
                    int(time.time()),
                    persona or "xiaojingyu",
                    kind,
                    source,
                    note,
                    json.dumps(dims, ensure_ascii=False),
                    json.dumps(before, ensure_ascii=False),
                    json.dumps(after, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)

    def trait_marks(self, *, limit: int = 20, persona: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        sql = "SELECT * FROM trait_marks"
        args: list[Any] = []
        if persona:
            sql += " WHERE persona = ?"
            args.append(persona)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            for key in ("dims", "before", "after"):
                try:
                    item[key] = json.loads(item.get(key) or "{}")
                except Exception:
                    item[key] = {}
            out.append(item)
        return out

    def get_trait_mark(self, mark_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM trait_marks WHERE id = ?", (int(mark_id),)).fetchone()
        if row is None:
            return None
        item = dict(row)
        for key in ("dims", "before", "after"):
            try:
                item[key] = json.loads(item.get(key) or "{}")
            except Exception:
                item[key] = {}
        return item

    def delete_trait_mark(self, mark_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM trait_marks WHERE id = ?", (int(mark_id),))
            return cur.rowcount > 0

    def add_presence(
        self,
        *,
        day: str,
        place: str,
        doing: str,
        progress: int = 0,
        energy: str = "",
        interrupt: str = "",
        until: int = 0,
        source: str = "life",
        persona: str | None = None,
    ) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO presence (at, day, persona, place, doing, progress, energy, interrupt, until, source)"
                " VALUES (?,?,COALESCE(?, 'xiaojingyu'),?,?,?,?,?,?,?)",
                (
                    int(time.time()),
                    day,
                    persona,
                    place,
                    doing,
                    int(progress),
                    energy,
                    interrupt,
                    int(until),
                    source,
                ),
            )
            self._db.commit()
            return int(cur.lastrowid)

    def current_presence(self, *, persona: str | None = None, day: str | None = None) -> dict[str, Any] | None:
        sql = "SELECT * FROM presence WHERE 1=1"
        args: list[Any] = []
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        if day:
            sql += " AND day = ?"
            args.append(day)
        sql += " ORDER BY id DESC LIMIT 1"
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def presences(self, *, limit: int = 20, persona: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM presence"
        args: list[Any] = []
        if persona:
            sql += " WHERE persona = ?"
            args.append(persona)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(int(limit), 100)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def chat_presence_stats(self, uid: int, *, since: float) -> dict[str, Any]:
        """某个人今天的聊天节奏：条数、最后来/去时间、总跨度。"""
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) AS n,"
                " SUM(CASE WHEN direction='in' THEN 1 ELSE 0 END) AS n_in,"
                " SUM(CASE WHEN direction='out' THEN 1 ELSE 0 END) AS n_out,"
                " MAX(CASE WHEN direction='in' THEN CAST(time AS REAL) END) AS last_in,"
                " MAX(CASE WHEN direction='out' THEN CAST(time AS REAL) END) AS last_out,"
                " MIN(CAST(time AS REAL)) AS first_at,"
                " MAX(CAST(time AS REAL)) AS last_at"
                " FROM messages WHERE user_id = ? AND CAST(time AS REAL) >= ?",
                (int(uid), float(since)),
            ).fetchone()
        return dict(row) if row else {}

    # ---------------------------------------------------------------- 想法流
    def add_thought(
        self,
        content: str,
        *,
        kind: str = "idle",
        user_id: int | None = None,
        salience: float = 0.4,
        source: str = "tick",
        persona: str | None = None,
    ) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO thoughts (at, persona, user_id, kind, content, salience, source)"
                " VALUES (?,?,?,?,?,?,?)",
                (time.time(), persona or "xiaojingyu", user_id, kind, content, float(salience), source),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def thoughts(
        self,
        *,
        limit: int = 10,
        user_id: int | None = None,
        persona: str | None = None,
        since: float | None = None,
        unused_only: bool = False,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        clauses: list[str] = []
        args: list[Any] = []
        if user_id is not None:
            clauses.append("(user_id IS NULL OR user_id = ?)")
            args.append(int(user_id))
        if persona:
            clauses.append("persona = ?")
            args.append(persona)
        if since is not None:
            clauses.append("at >= ?")
            args.append(float(since))
        if unused_only:
            clauses.append("used_at IS NULL")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._db.execute(
                f"SELECT * FROM thoughts {where} ORDER BY id DESC LIMIT ?", (*args, limit)
            ).fetchall()
        return [dict(row) for row in rows]

    def mark_thoughts_used(self, ids: list[int]) -> None:
        clean = [int(item) for item in ids if item]
        if not clean:
            return
        placeholders = ",".join("?" for _ in clean)
        with self._lock:
            self._db.execute(
                f"UPDATE thoughts SET used_at = ? WHERE id IN ({placeholders})",
                (time.time(), *clean),
            )
            self._db.commit()

    def last_thought_at(self, *, persona: str | None = None) -> float | None:
        sql = "SELECT at FROM thoughts"
        args: list[Any] = []
        if persona:
            sql += " WHERE persona = ?"
            args.append(persona)
        sql += " ORDER BY id DESC LIMIT 1"
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
        try:
            return float(row["at"]) if row else None
        except (TypeError, ValueError, KeyError):
            return None

    def thought_stats(self, *, persona: str | None = None) -> dict[str, Any]:
        def count(extra: str = "", args: tuple[Any, ...] = ()) -> int:
            sql = "SELECT COUNT(*) AS n FROM thoughts WHERE 1=1"
            if persona:
                sql += " AND persona = ?"
                args = (*args, persona)
            sql += extra
            return int(self._db.execute(sql, args).fetchone()["n"])

        return {
            "total": count(),
            "unused": count(" AND used_at IS NULL"),
            "today": count(" AND at >= ?", (time.time() - 86400,)),
        }

    def upsert_day_memo(
        self,
        user_id: int,
        memo: str,
        *,
        day: str,
        last_msg_id: int = 0,
        msg_count: int = 0,
        persona: str | None = None,
    ) -> None:
        """当天聊天备忘：增量滚动更新（同一天同一个人只有一条）。"""
        with self._lock:
            self._db.execute(
                "INSERT INTO day_memo (day, user_id, persona, memo, last_msg_id, msg_count, updated_at)"
                " VALUES (?,?,COALESCE(?, 'shenzhiwei'),?,?,?,?)"
                " ON CONFLICT(day, user_id, persona) DO UPDATE SET"
                " memo = excluded.memo,"
                " last_msg_id = excluded.last_msg_id,"
                " msg_count = excluded.msg_count,"
                " updated_at = excluded.updated_at",
                (day, int(user_id), persona, memo, int(last_msg_id), int(msg_count), time.time()),
            )

    def day_memo(
        self,
        user_id: int,
        *,
        day: str | None = None,
        persona: str | None = None,
    ) -> dict[str, Any] | None:
        day = day or time.strftime("%Y-%m-%d")
        sql = "SELECT * FROM day_memo WHERE day = ? AND user_id = ?"
        args: list[Any] = [day, int(user_id)]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " LIMIT 1"
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def day_memo_any(
        self, user_id: int, *, day: str | None = None
    ) -> list[dict[str, Any]]:
        """当天这个人的所有角色备忘（按更新时间倒序）。"""
        day = day or time.strftime("%Y-%m-%d")
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM day_memo WHERE day = ? AND user_id = ? ORDER BY updated_at DESC",
                (day, int(user_id)),
            ).fetchall()
        return [dict(row) for row in rows]

    def world_set(
        self,
        *,
        scope: str,
        key: str,
        value: str,
        source: str = "chat",
        confidence: float = 0.8,
        ttl: float = 7200,
        persona: str | None = None,
    ) -> None:
        now = time.time()
        with self._lock:
            self._db.execute(
                "INSERT INTO world_state (persona, scope, key, value, source, confidence, valid_from, valid_until, updated_at)"
                " VALUES (COALESCE(?, 'xiaojingyu'),?,?,?,?,?,?,?,?)"
                " ON CONFLICT(persona, scope, key) DO UPDATE SET"
                " value = excluded.value, source = excluded.source, confidence = excluded.confidence,"
                " valid_from = excluded.valid_from, valid_until = excluded.valid_until, updated_at = excluded.updated_at",
                (
                    persona,
                    scope,
                    key,
                    value,
                    source,
                    float(confidence),
                    now,
                    now + max(60.0, float(ttl)),
                    now,
                ),
            )
            self._db.commit()

    def world_get(self, scope: str, key: str, *, persona: str | None = None) -> dict[str, Any] | None:
        sql = "SELECT * FROM world_state WHERE scope = ? AND key = ?"
        args: list[Any] = [scope, key]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " LIMIT 1"
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
        if not row:
            return None
        item = dict(row)
        if float(item.get("valid_until") or 0) <= time.time():
            return None
        return item

    def world_list(self, scope: str, *, persona: str | None = None, include_expired: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM world_state WHERE scope = ?"
        args: list[Any] = [scope]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        if not include_expired:
            sql += " AND valid_until > ?"
            args.append(time.time())
        sql += " ORDER BY updated_at DESC"
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def world_cleanup(self, *, keep_days: float = 7) -> int:
        cutoff = time.time() - max(1.0, keep_days) * 86400
        with self._lock:
            cur = self._db.execute("DELETE FROM world_state WHERE valid_until < ?", (cutoff,))
            self._db.commit()
        return int(cur.rowcount or 0)

    def upsert_friend_profile(
        self,
        user_id: int,
        *,
        total: int,
        hour_hist: dict[str, int],
        recent_total: int = 0,
        recent_hist: dict[str, int] | None = None,
        window_days: int = 7,
    ) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO friend_profile (user_id, total, hour_hist, recent_total, recent_hist, window_days, computed_at)"
                " VALUES (?,?,?,?,?,?,?)"
                " ON CONFLICT(user_id) DO UPDATE SET"
                " total = excluded.total, hour_hist = excluded.hour_hist,"
                " recent_total = excluded.recent_total, recent_hist = excluded.recent_hist,"
                " window_days = excluded.window_days, computed_at = excluded.computed_at",
                (
                    int(user_id),
                    int(total),
                    _json(hour_hist),
                    int(recent_total),
                    _json(recent_hist or {}),
                    int(window_days),
                    time.time(),
                ),
            )
            self._db.commit()

    def friend_profile(self, user_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM friend_profile WHERE user_id = ?", (int(user_id),)
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        for key in ("hour_hist", "recent_hist"):
            try:
                item[key] = json.loads(item.get(key) or "{}")
            except Exception:
                item[key] = {}
        return item

    def friend_profiles(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM friend_profile ORDER BY total DESC").fetchall()
        out = []
        for row in rows:
            item = dict(row)
            for key in ("hour_hist", "recent_hist"):
                try:
                    item[key] = json.loads(item.get(key) or "{}")
                except Exception:
                    item[key] = {}
            out.append(item)
        return out

    def day_notes(self, user_id: int, *, limit: int = 3, persona: str | None = None) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 30))
        sql = "SELECT * FROM day_notes WHERE user_id = ?"
        args: list[Any] = [int(user_id)]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY day DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def recent_sender_names(self, limit: int = 80) -> dict[int, str]:
        """最近聊过的人：uid -> 昵称（给日记里叫人名用）。"""
        limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._db.execute(
                "SELECT user_id, sender_name FROM messages"
                " WHERE direction = 'in' AND sender_name IS NOT NULL AND sender_name <> ''"
                " ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        names: dict[int, str] = {}
        for row in rows:
            uid = row["user_id"]
            if uid and uid not in names:
                names[int(uid)] = str(row["sender_name"]).strip()
        return names

    def active_user_ids(self, day: str) -> list[int]:
        """那一天聊过天的 QQ 号（给日结按人分开用）。"""
        since = int(datetime.strptime(day, "%Y-%m-%d").timestamp())
        until = since + 86400
        with self._lock:
            rows = self._db.execute(
                "SELECT DISTINCT user_id FROM messages WHERE time >= ? AND time < ?"
                " AND user_id IS NOT NULL AND user_id >= 1000000",
                (since, until),
            ).fetchall()
        return [int(row["user_id"]) for row in rows]

    # ------------------------------------------------------------ 关系
    def ensure_relationship(
        self, user_id: int, *, persona: str, warmth: float = 20.0
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM relationships WHERE persona = ? AND user_id = ?",
                (persona, int(user_id)),
            ).fetchone()
            if row is None:
                self._db.execute(
                    "INSERT INTO relationships (persona, user_id, stage, warmth, tension, trust,"
                    " baseline_warmth, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (persona, int(user_id), _stage_of(warmth, 0, None), float(warmth), 0.0, 50.0, float(warmth), now),
                )
                self._db.commit()
                row = self._db.execute(
                    "SELECT * FROM relationships WHERE persona = ? AND user_id = ?",
                    (persona, int(user_id)),
                ).fetchone()
        return dict(row)

    def relationship(self, user_id: int, *, persona: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM relationships WHERE persona = ? AND user_id = ?",
                (persona, int(user_id)),
            ).fetchone()
        return dict(row) if row else None

    def relationships(self, *, persona: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM relationships WHERE persona = ? ORDER BY warmth DESC LIMIT ?",
                (persona, max(1, min(int(limit), 200))),
            ).fetchall()
        return [dict(row) for row in rows]

    def apply_relationship(
        self,
        user_id: int,
        *,
        persona: str,
        delta_warmth: float = 0.0,
        delta_tension: float = 0.0,
        kind: str = "event",
        reason: str = "",
        source_msg_id: int | None = None,
        clear_cold: bool = False,
    ) -> dict[str, Any]:
        """调整关系温度/张力并记一条关系事件（单次变化在调用方限幅）。"""
        rel = self.ensure_relationship(user_id, persona=persona)
        warmth = max(0.0, min(100.0, float(rel["warmth"]) + float(delta_warmth)))
        tension = max(0.0, min(100.0, float(rel["tension"]) + float(delta_tension)))
        now = time.time()
        cold_until = rel.get("cold_until") or 0
        if tension > 60:
            cold_until = max(cold_until or 0, now + 24 * 3600)
        elif clear_cold and (tension <= 40 or (cold_until and now >= cold_until)):
            # 张力退下来了，或者 24 小时已经过去
            cold_until = 0
        stage = _stage_of(warmth, tension, cold_until)
        with self._lock:
            self._db.execute(
                "UPDATE relationships SET warmth = ?, tension = ?, stage = ?, cold_until = ?,"
                " last_event_at = ?, last_conflict_at = ?, note = ?, updated_at = ?"
                " WHERE persona = ? AND user_id = ?",
                (
                    warmth,
                    tension,
                    stage,
                    cold_until,
                    now if (delta_warmth or delta_tension) else rel.get("last_event_at"),
                    now if delta_tension > 0 else rel.get("last_conflict_at"),
                    reason[:120] if reason else rel.get("note") or "",
                    now,
                    persona,
                    int(user_id),
                ),
            )
            self._db.execute(
                "INSERT INTO relationship_events (at, persona, user_id, kind, delta_warmth,"
                " delta_tension, reason, source_msg_id) VALUES (?,?,?,?,?,?,?,?)",
                (now, persona, int(user_id), kind, float(delta_warmth), float(delta_tension), reason[:200], source_msg_id),
            )
            self._db.commit()
        return self.relationship(user_id, persona=persona) or {}

    def relationship_events(
        self, user_id: int, *, persona: str, limit: int = 20
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM relationship_events WHERE persona = ? AND user_id = ?"
                " ORDER BY id DESC LIMIT ?",
                (persona, int(user_id), max(1, min(int(limit), 100))),
            ).fetchall()
        return [dict(row) for row in rows]

    def relationship_delta_today(self, user_id: int, *, persona: str) -> tuple[float, float]:
        """今天（本地时间）已经累计的（正向好感增量和, 负向好感增量和）。"""
        with self._lock:
            row = self._db.execute(
                "SELECT COALESCE(SUM(CASE WHEN delta_warmth > 0 THEN delta_warmth ELSE 0 END), 0) AS up,"
                " COALESCE(SUM(CASE WHEN delta_warmth < 0 THEN delta_warmth ELSE 0 END), 0) AS down"
                " FROM relationship_events WHERE persona = ? AND user_id = ?"
                " AND kind NOT IN ('decay', 'manual')"
                " AND date(at, 'unixepoch', 'localtime') = date('now', 'localtime')",
                (persona, int(user_id)),
            ).fetchone()
        return float(row["up"] or 0), float(row["down"] or 0)

    def relationships_all(self) -> list[dict[str, Any]]:
        """所有关系行（给每日衰减用）。"""
        with self._lock:
            rows = self._db.execute("SELECT * FROM relationships").fetchall()
        return [dict(row) for row in rows]

    def last_inbound_ts(self, user_id: int) -> float | None:
        """这个人最后一次主动找她是什么时候（给冷落衰减用）。"""
        with self._lock:
            row = self._db.execute(
                "SELECT MAX(time) AS t FROM messages WHERE user_id = ? AND direction = 'in'",
                (int(user_id),),
            ).fetchone()
        return float(row["t"]) if row and row["t"] else None

    def reset_relationship(self, user_id: int, *, persona: str, warmth: float = 20.0) -> None:
        now = time.time()
        with self._lock:
            self._db.execute(
                "DELETE FROM relationships WHERE persona = ? AND user_id = ?", (persona, int(user_id))
            )
            self._db.execute(
                "DELETE FROM relationship_events WHERE persona = ? AND user_id = ?", (persona, int(user_id))
            )
            self._db.commit()
        self.ensure_relationship(user_id, persona=persona, warmth=warmth)

    def add_initiative(
        self,
        *,
        user_id: int,
        kind: str,
        content: str,
        source: str = "",
        score: float = 0.0,
        persona: str = "",
        status: str = "pending",
        reason: str = "",
        fired_at: float | None = None,
        expires_at: float | None = None,
    ) -> int:
        import hashlib

        digest = hashlib.md5(content.encode("utf-8")).hexdigest()
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO initiatives (at, persona, user_id, kind, content, source, digest, score, status, reason, expires_at, fired_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    time.time(),
                    persona,
                    int(user_id),
                    kind,
                    content,
                    source,
                    digest,
                    float(score),
                    status,
                    reason,
                    expires_at,
                    fired_at,
                ),
            )
            self._db.commit()
            return int(cur.lastrowid or 0)

    def initiatives(
        self,
        *,
        user_id: int | None = None,
        status: str | None = None,
        limit: int = 50,
        persona: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM initiatives WHERE 1=1"
        args: list[Any] = []
        if user_id is not None:
            sql += " AND user_id = ?"
            args.append(int(user_id))
        if status:
            sql += " AND status = ?"
            args.append(status)
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(int(limit), 200)))
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def random_memory(
        self,
        user_id: int,
        *,
        persona: str | None = None,
        min_age_days: int = 7,
        min_salience: float = 0.55,
    ) -> dict[str, Any] | None:
        """挑一条够久、够重要的旧记忆（给「想起以前」用）。"""
        before = time.time() - int(min_age_days) * 86400
        sql = (
            "SELECT * FROM memories WHERE user_id = ? AND archived = 0"
            " AND at <= ? AND salience >= ?"
        )
        args: list[Any] = [int(user_id), before, float(min_salience)]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY RANDOM() LIMIT 1"
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def initiative_seen(self, digest: str, *, days: int = 7, persona: str | None = None) -> bool:
        since = time.time() - days * 86400
        sql = "SELECT 1 FROM initiatives WHERE digest = ? AND at >= ?"
        args: list[Any] = [digest, since]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " LIMIT 1"
        with self._lock:
            return self._db.execute(sql, args).fetchone() is not None

    def initiatives_fired_today(
        self, user_id: int, *, kind: str | None = None, persona: str | None = None
    ) -> int:
        day_start = time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d"))
        sql = "SELECT COUNT(*) AS c FROM initiatives WHERE user_id = ? AND status = 'fired' AND fired_at >= ?"
        args: list[Any] = [int(user_id), day_start]
        if kind:
            sql += " AND kind = ?"
            args.append(kind)
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        with self._lock:
            return int(self._db.execute(sql, args).fetchone()["c"])

    def initiative_last_fired_at(self, user_id: int, *, persona: str | None = None) -> float | None:
        sql = "SELECT fired_at FROM initiatives WHERE user_id = ? AND status = 'fired'"
        args: list[Any] = [int(user_id)]
        if persona:
            sql += " AND persona = ?"
            args.append(persona)
        sql += " ORDER BY fired_at DESC LIMIT 1"
        with self._lock:
            row = self._db.execute(sql, args).fetchone()
        return float(row["fired_at"]) if row and row["fired_at"] else None

    def set_initiative_status(self, initiative_id: int, status: str, *, reason: str = "") -> None:
        with self._lock:
            self._db.execute(
                "UPDATE initiatives SET status = ?, reason = COALESCE(NULLIF(?, ''), reason) WHERE id = ?",
                (status, reason, int(initiative_id)),
            )
            self._db.commit()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self._db.execute("SELECT COUNT(*) AS c FROM messages").fetchone()["c"]
            inbound = self._db.execute(
                "SELECT COUNT(*) AS c FROM messages WHERE direction='in'"
            ).fetchone()["c"]
            outbound = total - inbound
            audits = self._db.execute("SELECT COUNT(*) AS c FROM audit").fetchone()["c"]
            memories = self._db.execute("SELECT COUNT(*) AS c FROM memories").fetchone()["c"]
            events = self._db.execute("SELECT COUNT(*) AS c FROM events").fetchone()["c"]
            episodes = self._db.execute("SELECT COUNT(*) AS c FROM episodes").fetchone()["c"]
            pending = self._db.execute(
                "SELECT COUNT(*) AS c FROM events WHERE archived = 0"
            ).fetchone()["c"]
            lives = self._db.execute("SELECT COUNT(*) AS c FROM life_log").fetchone()["c"]
            days = self._db.execute("SELECT COUNT(*) AS c FROM day_summary").fetchone()["c"]
        return {
            "messages": total,
            "inbound": inbound,
            "outbound": outbound,
            "audits": audits,
            "memories": memories,
            "events": events,
            "episodes": episodes,
            "events_pending": pending,
            "life": lives,
            "days": days,
        }
