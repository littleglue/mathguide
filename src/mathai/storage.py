"""SQLite storage: conversations, problem bank (题库), library and FTS index.

One store instance per thread is required: :class:`Store` opens a fresh
connection per thread (``threading.local``) and enables WAL so the background
indexer and the GUI can work at the same time.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from .config import db_path
from .statements import block_to_fields, problem_fingerprint

SCHEMA_VERSION = 2

DIFFICULTIES = ("基础", "进阶", "竞赛", "考研")
MASTERIES = ("未掌握", "复习中", "已掌握")
SOURCE_KINDS = ("对话", "手动", "导入")
MODES = ("approach", "solve", "extend", "quiz", "chat")

MODE_LABELS = {
    "approach": "先给思路",
    "solve": "完整解答",
    "extend": "拓展知识",
    "quiz": "举一反三",
    "chat": "自由问答",
}

MASTERY_LABELS = {"未掌握": "🔴 未掌握", "复习中": "🟡 复习中", "已掌握": "🟢 已掌握"}

# A starter taxonomy; the GUI lets the user add / delete types at will.
SEED_TAXONOMY: tuple[tuple[str, str], ...] = (
    ("高等数学", "极限与连续"),
    ("高等数学", "导数与微分"),
    ("高等数学", "中值定理"),
    ("高等数学", "不定积分"),
    ("高等数学", "定积分"),
    ("高等数学", "级数"),
    ("高等数学", "多元函数微分"),
    ("高等数学", "重积分与曲线曲面积分"),
    ("高等数学", "微分方程"),
    ("线性代数", "行列式"),
    ("线性代数", "矩阵与线性方程组"),
    ("线性代数", "特征值与二次型"),
    ("线性代数", "线性空间与线性变换"),
    ("概率论与数理统计", "概率基础与条件概率"),
    ("概率论与数理统计", "随机变量与分布"),
    ("概率论与数理统计", "数字特征"),
    ("概率论与数理统计", "大数定律与中心极限定理"),
    ("概率论与数理统计", "参数估计与假设检验"),
    ("复变函数", "解析函数与留数"),
    ("数学分析", "实数完备性与序列"),
    ("数学分析", "一致收敛"),
    ("实变函数", "测度与积分"),
    ("抽象代数", "群环域"),
    ("数值分析", "数值逼近与迭代"),
    ("数学竞赛", "不等式"),
    ("数学竞赛", "数论"),
    ("数学竞赛", "组合"),
    ("离散数学", "图论与组合计数"),
)


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _json_loads(value: str | None, fallback):
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


@dataclass
class Session:
    id: int
    title: str
    created_at: str
    updated_at: str
    message_count: int = 0


@dataclass
class Message:
    id: int
    session_id: int
    role: str
    content: str
    mode: str = ""
    sources: list[dict] = field(default_factory=list)
    created_at: str = ""
    meta: dict = field(default_factory=dict)


@dataclass
class Problem:
    id: int
    title: str
    statement: str = ""
    answer: str = ""
    solution: str = ""
    category: str = ""
    ptype: str = ""
    difficulty: str = "进阶"
    method: str = ""
    tags: list[str] = field(default_factory=list)
    note: str = ""
    mastery: str = "未掌握"
    source: str = "对话"
    starred: int = 0
    session_id: int | None = None
    created_at: str = ""
    updated_at: str = ""
    # v1.2.0: 原题 / 变式 / 练习, link to the source problem, origin index.
    kind: str = "原题"
    parent_id: int | None = None
    fingerprint: str = ""
    origin: str = ""
    message_id: int | None = None


@dataclass
class Book:
    id: int
    title: str
    path: str
    fmt: str
    pages: int = 0
    chunks: int = 0
    chars: int = 0
    ocr_pages: int = 0
    status: str = "待索引"
    error: str = ""
    starred: int = 0
    created_at: str = ""
    indexed_at: str = ""


_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL DEFAULT '新对话',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    meta        TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    mode        TEXT DEFAULT '',
    sources     TEXT,
    meta        TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);

CREATE TABLE IF NOT EXISTS problems (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    statement   TEXT DEFAULT '',
    answer      TEXT DEFAULT '',
    solution    TEXT DEFAULT '',
    category    TEXT DEFAULT '',
    ptype       TEXT DEFAULT '',
    difficulty  TEXT DEFAULT '进阶',
    method      TEXT DEFAULT '',
    tags        TEXT DEFAULT '[]',
    note        TEXT DEFAULT '',
    mastery     TEXT DEFAULT '未掌握',
    source      TEXT DEFAULT '对话',
    starred     INTEGER DEFAULT 0,
    session_id  INTEGER,
    kind        TEXT DEFAULT '原题',
    parent_id   INTEGER,
    fingerprint TEXT DEFAULT '',
    origin      TEXT DEFAULT '',
    message_id  INTEGER,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_problems_cat ON problems(category, ptype);
CREATE INDEX IF NOT EXISTS idx_problems_updated ON problems(updated_at DESC);

CREATE TABLE IF NOT EXISTS problem_types (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL,
    name     TEXT NOT NULL,
    note     TEXT DEFAULT '',
    UNIQUE(category, name)
);

CREATE TABLE IF NOT EXISTS books (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    path        TEXT NOT NULL,
    fmt         TEXT NOT NULL,
    pages       INTEGER DEFAULT 0,
    chunks      INTEGER DEFAULT 0,
    chars       INTEGER DEFAULT 0,
    ocr_pages   INTEGER DEFAULT 0,
    status      TEXT DEFAULT '待索引',
    error       TEXT DEFAULT '',
    starred     INTEGER DEFAULT 0,
    created_at  TEXT NOT NULL,
    indexed_at  TEXT
);
CREATE TABLE IF NOT EXISTS chunks (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id  INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    ordinal  INTEGER NOT NULL,
    page     INTEGER,
    heading  TEXT DEFAULT '',
    text     TEXT NOT NULL,
    tokens   TEXT DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_chunks_book ON chunks(book_id, ordinal);
"""

_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, content='chunks', content_rowid='id', tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
"""


class Store:
    """Thread-safe facade over one SQLite file."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._lock = threading.RLock()
        self._all_conns: list[sqlite3.Connection] = []
        self.fts_enabled = False
        with self._conn() as con:
            self._init_schema(con)

    # ---------------------------------------------------------------- core
    def _conn(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(str(self.path), timeout=30.0, check_same_thread=False)
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=NORMAL")
            con.execute("PRAGMA foreign_keys=ON")
            self._local.con = con
            with self._lock:
                self._all_conns.append(con)
        return con

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        con = self._conn()
        with self._lock:
            try:
                yield con
                con.commit()
            except Exception:
                con.rollback()
                raise

    def close(self) -> None:
        """Close every connection opened by any thread."""
        with self._lock:
            for con in self._all_conns:
                try:
                    con.close()
                except Exception:  # noqa: BLE001
                    pass
            self._all_conns.clear()
            self._local.con = None

    def _init_schema(self, con: sqlite3.Connection) -> None:
        con.executescript(_SCHEMA)
        try:
            con.executescript(_FTS_SCHEMA)
            self.fts_enabled = True
        except sqlite3.OperationalError:
            self.fts_enabled = False
        self._migrate(con)
        con.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('app_updated_at', ?)", (_now(),)
        )
        # Seed taxonomy only once.
        seed = con.execute("SELECT value FROM meta WHERE key='taxonomy_seeded'").fetchone()
        if seed is None:
            con.executemany(
                "INSERT OR IGNORE INTO problem_types(category, name, note) VALUES (?, ?, '')",
                SEED_TAXONOMY,
            )
            con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('taxonomy_seeded', '1')")
        con.commit()

    def _migrate(self, con: sqlite3.Connection) -> None:
        """Additive upgrades: new columns + fingerprint backfill (v1 -> v2).

        ``ALTER TABLE ... ADD COLUMN`` is idempotent for our purposes: the
        "duplicate column" error is simply ignored, so this also repairs a DB
        whose ``schema_version`` row went missing.
        """
        for column, ddl in (
            ("kind", "TEXT DEFAULT '原题'"),
            ("parent_id", "INTEGER"),
            ("fingerprint", "TEXT DEFAULT ''"),
            ("origin", "TEXT DEFAULT ''"),
            ("message_id", "INTEGER"),
        ):
            try:
                con.execute(f"ALTER TABLE problems ADD COLUMN {column} {ddl}")
            except sqlite3.OperationalError:
                pass
        con.execute("CREATE INDEX IF NOT EXISTS idx_problems_fp ON problems(fingerprint)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_problems_parent ON problems(parent_id)")
        rows = con.execute(
            "SELECT id, statement, title FROM problems WHERE COALESCE(fingerprint, '') = ''"
        ).fetchall()
        for problem_id, statement, title in rows:
            fingerprint = problem_fingerprint(statement or title or "")
            if fingerprint:
                con.execute(
                    "UPDATE problems SET fingerprint=? WHERE id=?", (fingerprint, problem_id)
                )
        con.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        con.commit()

    # ------------------------------------------------------------ sessions
    def create_session(self, title: str = "新对话") -> Session:
        now = _now()
        with self._write() as con:
            cur = con.execute(
                "INSERT INTO sessions(title, created_at, updated_at) VALUES (?, ?, ?)",
                (title.strip() or "新对话", now, now),
            )
            return Session(cur.lastrowid, title.strip() or "新对话", now, now)  # type: ignore[arg-type]

    def list_sessions(self, limit: int = 200) -> list[Session]:
        rows = self._conn().execute(
            """SELECT s.id, s.title, s.created_at, s.updated_at,
                      (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id)
                      AS message_count
               FROM sessions s ORDER BY s.updated_at DESC, s.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [Session(**dict(r)) for r in rows]

    def rename_session(self, session_id: int, title: str) -> None:
        with self._write() as con:
            con.execute(
                "UPDATE sessions SET title=?, updated_at=? WHERE id=?",
                (title.strip() or "新对话", _now(), session_id),
            )

    def touch_session(self, session_id: int) -> None:
        with self._write() as con:
            con.execute("UPDATE sessions SET updated_at=? WHERE id=?", (_now(), session_id))

    def delete_session(self, session_id: int) -> None:
        with self._write() as con:
            con.execute("DELETE FROM messages WHERE session_id=?", (session_id,))
            con.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            con.execute("UPDATE problems SET session_id=NULL WHERE session_id=?", (session_id,))

    def delete_sessions(self, session_ids: Sequence[int]) -> int:
        ids = [int(i) for i in session_ids if i is not None]
        if not ids:
            return 0
        placeholders = ",".join(["?"] * len(ids))
        with self._write() as con:
            con.execute(f"DELETE FROM messages WHERE session_id IN ({placeholders})", ids)
            cur = con.execute(f"DELETE FROM sessions WHERE id IN ({placeholders})", ids)
            con.execute(
                f"UPDATE problems SET session_id=NULL WHERE session_id IN ({placeholders})", ids
            )
            return int(cur.rowcount or 0)

    def empty_session_ids(self, keep: int | None = None) -> list[int]:
        rows = self._conn().execute(
            """SELECT s.id FROM sessions s
               WHERE NOT EXISTS (SELECT 1 FROM messages m WHERE m.session_id = s.id)
               ORDER BY s.id ASC"""
        ).fetchall()
        ids = [int(r[0]) for r in rows]
        if keep is not None:
            ids = [i for i in ids if i != keep]
        return ids

    def purge_empty_sessions(self, keep: int | None = None) -> int:
        """Drop conversations that never received a message (keeps ``keep``)."""
        return self.delete_sessions(self.empty_session_ids(keep=keep))

    def get_session(self, session_id: int) -> Session | None:
        row = self._conn().execute(
            """SELECT s.id, s.title, s.created_at, s.updated_at,
                      (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) AS message_count
               FROM sessions s WHERE s.id=?""",
            (session_id,),
        ).fetchone()
        return Session(**dict(row)) if row else None

    def search_sessions(self, keyword: str, limit: int = 200) -> list[tuple[Session, int]]:
        """Conversation index: match titles *or* message content.

        Returns ``[(session, hits)]``; ``hits`` counts matching messages (a title
        match counts as one hit) so the sidebar can show "命中 N".
        """
        keyword = (keyword or "").strip()
        if not keyword:
            return [(session, 0) for session in self.list_sessions(limit)]
        like = f"%{keyword}%"
        rows = self._conn().execute(
            """SELECT s.id, s.title, s.created_at, s.updated_at,
                      (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id)
                          AS message_count,
                      (SELECT COUNT(*) FROM messages m
                         WHERE m.session_id = s.id AND m.content LIKE ?) AS hits,
                      CASE WHEN s.title LIKE ? THEN 1 ELSE 0 END AS title_hit
               FROM sessions s
               WHERE s.title LIKE ?
                  OR EXISTS (SELECT 1 FROM messages m
                               WHERE m.session_id = s.id AND m.content LIKE ?)
               ORDER BY s.updated_at DESC, s.id DESC LIMIT ?""",
            (like, like, like, like, limit),
        ).fetchall()
        results: list[tuple[Session, int]] = []
        for row in rows:
            data = dict(row)
            hits = int(data.pop("hits") or 0)
            title_hit = int(data.pop("title_hit") or 0)
            results.append((Session(**data), max(hits, title_hit)))
        return results

    # ------------------------------------------------------------ messages
    def add_message(
        self,
        session_id: int,
        role: str,
        content: str,
        mode: str = "",
        sources: list[dict] | None = None,
        meta: dict | None = None,
    ) -> Message:
        now = _now()
        with self._write() as con:
            cur = con.execute(
                """INSERT INTO messages(session_id, role, content, mode, sources, meta, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    session_id,
                    role,
                    content,
                    mode,
                    json.dumps(sources or [], ensure_ascii=False),
                    json.dumps(meta or {}, ensure_ascii=False),
                    now,
                ),
            )
            con.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, session_id))
            return Message(
                cur.lastrowid,  # type: ignore[arg-type]
                session_id,
                role,
                content,
                mode,
                sources or [],
                now,
                meta or {},
            )

    def update_message(self, message_id: int, content: str) -> None:
        with self._write() as con:
            con.execute("UPDATE messages SET content=? WHERE id=?", (content, message_id))

    def update_message_meta(self, message_id: int, meta: dict) -> None:
        with self._write() as con:
            con.execute(
                "UPDATE messages SET meta=? WHERE id=?",
                (json.dumps(meta or {}, ensure_ascii=False), message_id),
            )

    def list_messages(self, session_id: int, limit: int = 500) -> list[Message]:
        rows = self._conn().execute(
            """SELECT * FROM messages WHERE session_id=? ORDER BY id ASC LIMIT ?""",
            (session_id, limit),
        ).fetchall()
        return [self._row_to_message(r) for r in rows]

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> Message:
        return Message(
            id=row["id"],
            session_id=row["session_id"],
            role=row["role"],
            content=row["content"],
            mode=row["mode"] or "",
            sources=_json_loads(row["sources"], []),
            created_at=row["created_at"],
            meta=_json_loads(row["meta"], {}),
        )

    def search_messages(self, keyword: str, limit: int = 50) -> list[Message]:
        like = f"%{keyword.strip()}%"
        rows = self._conn().execute(
            "SELECT * FROM messages WHERE content LIKE ? ORDER BY id DESC LIMIT ?",
            (like, limit),
        ).fetchall()
        return [self._row_to_message(r) for r in rows]

    # ------------------------------------------------------------ problems
    PROBLEM_FIELDS = {
        "title", "statement", "answer", "solution", "category", "ptype",
        "difficulty", "method", "tags", "note", "mastery", "source",
        "starred", "session_id", "kind", "parent_id", "fingerprint",
        "origin", "message_id",
    }

    def add_problem(self, **fields: Any) -> int:
        now = _now()
        data = {k: v for k, v in fields.items() if k in self.PROBLEM_FIELDS}
        data.setdefault("title", "未命名题目")
        if isinstance(data.get("tags"), (list, tuple)):
            data["tags"] = json.dumps(list(data["tags"]), ensure_ascii=False)
        if not data.get("fingerprint"):
            fingerprint = problem_fingerprint(data.get("statement") or data.get("title") or "")
            if fingerprint:
                data["fingerprint"] = fingerprint
        with self._write() as con:
            cols = list(data.keys()) + ["created_at", "updated_at"]
            vals = list(data.values()) + [now, now]
            sql = f"INSERT INTO problems({', '.join(cols)}) VALUES ({', '.join(['?'] * len(cols))})"
            cur = con.execute(sql, vals)
            return int(cur.lastrowid)

    def update_problem(self, problem_id: int, **fields: Any) -> None:
        data = {k: v for k, v in fields.items() if k in self.PROBLEM_FIELDS}
        if "tags" in data and isinstance(data["tags"], (list, tuple)):
            data["tags"] = json.dumps(list(data["tags"]), ensure_ascii=False)
        if "statement" in data and "fingerprint" not in data:
            data["fingerprint"] = problem_fingerprint(str(data["statement"] or ""))
        if not data:
            return
        data["updated_at"] = _now()
        sets = ", ".join(f"{k}=?" for k in data)
        with self._write() as con:
            con.execute(
                f"UPDATE problems SET {sets} WHERE id=?", [*data.values(), problem_id]
            )

    def find_problem_by_fingerprint(self, fingerprint: str) -> "Problem | None":
        if not fingerprint:
            return None
        row = self._conn().execute(
            "SELECT * FROM problems WHERE fingerprint=? ORDER BY id LIMIT 1", (fingerprint,)
        ).fetchone()
        return self._row_to_problem(row) if row else None

    def upsert_problem(self, **fields: Any) -> tuple[int, bool]:
        """Insert, or refresh the existing row with the same statement.

        Returns ``(problem_id, created)``.  Identity fields (``kind`` /
        ``parent_id``) only apply on insert so that a variant never turns into
        the original by accident.
        """
        statement = str(fields.get("statement") or "")
        fingerprint = str(fields.get("fingerprint") or "") or problem_fingerprint(statement)
        if fingerprint:
            existing = self.find_problem_by_fingerprint(fingerprint)
            if existing is not None:
                updates = {
                    key: value
                    for key, value in fields.items()
                    if key in self.PROBLEM_FIELDS
                    and key not in ("kind", "parent_id", "fingerprint", "created_at")
                    and value not in (None, "", [], {})
                }
                origin = str(fields.get("origin") or "").strip()
                if origin:
                    merged = [part for part in (existing.origin, origin) if part]
                    updates["origin"] = "; ".join(dict.fromkeys(merged))[:400]
                self.update_problem(existing.id, **updates)
                return existing.id, False
        return self.add_problem(**fields), True

    def merge_duplicate_problems(self) -> int:
        """Merge rows sharing a fingerprint; returns how many were removed."""
        rows = self._conn().execute(
            "SELECT * FROM problems WHERE COALESCE(fingerprint, '') <> '' ORDER BY id"
        ).fetchall()
        groups: dict[str, list[Problem]] = {}
        for row in rows:
            problem = self._row_to_problem(row)
            groups.setdefault(problem.fingerprint, []).append(problem)
        removed = 0
        for items in groups.values():
            if len(items) < 2:
                continue
            keep = max(items, key=lambda p: (self._problem_score(p), p.id))
            others = [p for p in items if p.id != keep.id]
            merged_tags = list(dict.fromkeys([*keep.tags, *[t for p in others for t in p.tags]]))
            best_mastery = keep.mastery
            best_rank = {"未掌握": 0, "复习中": 1, "已掌握": 2}
            for problem in others:
                if best_rank.get(problem.mastery, 0) > best_rank.get(best_mastery, 0):
                    best_mastery = problem.mastery
            fields: dict[str, Any] = {"tags": merged_tags[:12], "mastery": best_mastery}
            if len(keep.answer or "") < max((len(p.answer or "") for p in others), default=0):
                fields["answer"] = max((p.answer or "" for p in others), key=len)
            if len(keep.solution or "") < max((len(p.solution or "") for p in others), default=0):
                fields["solution"] = max((p.solution or "" for p in others), key=len)
            if not keep.note:
                fields["note"] = next((p.note for p in others if p.note), "")
            if not keep.method:
                fields["method"] = next((p.method for p in others if p.method), "")
            if not keep.category:
                fields["category"] = next((p.category for p in others if p.category), "")
            if not keep.ptype:
                fields["ptype"] = next((p.ptype for p in others if p.ptype), "")
            fields["starred"] = 1 if any(p.starred for p in items) else keep.starred
            self.update_problem(keep.id, **fields)
            ids = [p.id for p in others]
            placeholders = ",".join(["?"] * len(ids))
            with self._write() as con:
                con.execute(
                    f"UPDATE problems SET parent_id=? WHERE parent_id IN ({placeholders})",
                    [keep.id, *ids],
                )
                con.execute(f"DELETE FROM problems WHERE id IN ({placeholders})", ids)
            removed += len(ids)
        return removed

    @staticmethod
    def _problem_score(problem: Problem) -> int:
        filled = sum(
            1
            for value in (problem.statement, problem.answer, problem.solution, problem.note)
            if (value or "").strip()
        )
        return filled * 10 + min(len(problem.solution or "") // 100, 50)

    def problem_source(self, problem: Problem) -> dict:
        """A small, human-readable index of where a problem came from."""
        info = {
            "origin": getattr(problem, "origin", "") or "",
            "source": getattr(problem, "source", "") or "",
            "session_id": getattr(problem, "session_id", None),
            "message_id": getattr(problem, "message_id", None),
            "session_title": "",
            "created_at": getattr(problem, "created_at", "") or "",
        }
        if info["session_id"]:
            row = self._conn().execute(
                "SELECT title FROM sessions WHERE id=?", (info["session_id"],)
            ).fetchone()
            if row:
                info["session_title"] = row[0]
        return info

    def import_blocks(self, blocks: Sequence[str], *, source: str = "导入",
                      origin: str = "") -> tuple[int, int]:
        """Insert pasted problems (``---`` separated); returns (added, existing)."""
        from .render import strip_for_title

        added = existing = 0
        for index, block in enumerate(blocks, start=1):
            fields = block_to_fields(block)
            statement = fields.get("statement") or block
            title = fields.get("title") or strip_for_title(statement, 40)
            pid, created = self.upsert_problem(
                title=title or "未命名题目",
                statement=statement,
                answer=fields.get("answer", ""),
                solution=fields.get("solution", ""),
                source=source,
                origin=f"{origin} #{index}".strip() if origin else f"#{index}",
                kind="原题",
            )
            if created:
                added += 1
            else:
                existing += 1
        return added, existing

    def delete_problem(self, problem_id: int) -> None:
        with self._write() as con:
            con.execute("DELETE FROM problems WHERE id=?", (problem_id,))

    def get_problem(self, problem_id: int) -> Problem | None:
        row = self._conn().execute(
            "SELECT * FROM problems WHERE id=?", (problem_id,)
        ).fetchone()
        return self._row_to_problem(row) if row else None

    def list_problems(
        self,
        keyword: str = "",
        category: str = "",
        ptype: str = "",
        difficulty: str = "",
        mastery: str = "",
        starred: bool = False,
        limit: int = 500,
        kind: str = "",
        source: str = "",
        parent_id: int | None = None,
    ) -> list[Problem]:
        sql = "SELECT * FROM problems WHERE 1=1"
        args: list[Any] = []
        if keyword.strip():
            sql += (" AND (title LIKE ? OR statement LIKE ? OR method LIKE ? "
                    "OR tags LIKE ? OR note LIKE ? OR solution LIKE ?)")
            like = f"%{keyword.strip()}%"
            args.extend([like] * 6)
        if category:
            sql += " AND category=?"
            args.append(category)
        if ptype:
            sql += " AND ptype=?"
            args.append(ptype)
        if difficulty:
            sql += " AND difficulty=?"
            args.append(difficulty)
        if mastery:
            sql += " AND mastery=?"
            args.append(mastery)
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        if source:
            sql += " AND source=?"
            args.append(source)
        if parent_id is not None:
            sql += " AND parent_id=?"
            args.append(parent_id)
        if starred:
            sql += " AND starred=1"
        sql += " ORDER BY starred DESC, updated_at DESC LIMIT ?"
        args.append(limit)
        rows = self._conn().execute(sql, args).fetchall()
        return [self._row_to_problem(r) for r in rows]

    @staticmethod
    def _row_to_problem(row: sqlite3.Row) -> Problem:
        keys = row.keys()

        def get(name: str, default: Any = "") -> Any:
            if name not in keys:
                return default
            value = row[name]
            return default if value is None else value

        return Problem(
            id=row["id"],
            title=row["title"],
            statement=get("statement"),
            answer=get("answer"),
            solution=get("solution"),
            category=get("category"),
            ptype=get("ptype"),
            difficulty=get("difficulty", "进阶") or "进阶",
            method=get("method"),
            tags=_json_loads(row["tags"], []),
            note=get("note"),
            mastery=get("mastery", "未掌握") or "未掌握",
            source=get("source", "对话") or "对话",
            starred=get("starred", 0) or 0,
            session_id=get("session_id", None),
            created_at=get("created_at"),
            updated_at=get("updated_at"),
            kind=get("kind", "原题") or "原题",
            parent_id=get("parent_id", None),
            fingerprint=get("fingerprint"),
            origin=get("origin"),
            message_id=get("message_id", None),
        )

    def count_problems(self) -> dict[str, int]:
        con = self._conn()
        total = con.execute("SELECT COUNT(*) FROM problems").fetchone()[0]
        mastered = con.execute(
            "SELECT COUNT(*) FROM problems WHERE mastery='已掌握'"
        ).fetchone()[0]
        review = con.execute(
            "SELECT COUNT(*) FROM problems WHERE mastery='复习中'"
        ).fetchone()[0]
        return {"total": total, "mastered": mastered, "review": review}

    def problem_stats(self) -> dict[str, Any]:
        con = self._conn()
        by_category = [
            dict(r)
            for r in con.execute(
                "SELECT category, COUNT(*) AS n FROM problems WHERE category<>'' "
                "GROUP BY category ORDER BY n DESC"
            ).fetchall()
        ]
        by_difficulty = [
            dict(r)
            for r in con.execute(
                "SELECT difficulty, COUNT(*) AS n FROM problems GROUP BY difficulty"
            ).fetchall()
        ]
        by_ptype = [
            dict(r)
            for r in con.execute(
                "SELECT category, ptype, COUNT(*) AS n FROM problems "
                "WHERE ptype<>'' GROUP BY category, ptype ORDER BY n DESC LIMIT 40"
            ).fetchall()
        ]
        return {"by_category": by_category, "by_difficulty": by_difficulty, "by_ptype": by_ptype}

    # -------------------------------------------------------------- types
    def list_types(self, category: str = "") -> list[dict]:
        sql = "SELECT * FROM problem_types"
        args: list[Any] = []
        if category:
            sql += " WHERE category=?"
            args.append(category)
        sql += " ORDER BY category, id"
        return [dict(r) for r in self._conn().execute(sql, args).fetchall()]

    def list_categories(self) -> list[str]:
        rows = self._conn().execute(
            "SELECT DISTINCT category FROM problem_types ORDER BY category"
        ).fetchall()
        cats = [r[0] for r in rows]
        extra = [
            r[0]
            for r in self._conn().execute(
                "SELECT DISTINCT category FROM problems WHERE category<>''"
            ).fetchall()
        ]
        for cat in extra:
            if cat not in cats:
                cats.append(cat)
        return cats

    def add_type(self, category: str, name: str, note: str = "") -> None:
        category, name = category.strip(), name.strip()
        if not category or not name:
            return
        with self._write() as con:
            con.execute(
                "INSERT OR IGNORE INTO problem_types(category, name, note) VALUES (?, ?, ?)",
                (category, name, note),
            )

    def delete_type(self, type_id: int) -> None:
        with self._write() as con:
            con.execute("DELETE FROM problem_types WHERE id=?", (type_id,))

    # --------------------------------------------------------------- books
    def add_book(self, title: str, path: str, fmt: str) -> int:
        with self._write() as con:
            existing = con.execute(
                "SELECT id FROM books WHERE path=?", (path,)
            ).fetchone()
            if existing:
                return int(existing[0])
            cur = con.execute(
                "INSERT INTO books(title, path, fmt, created_at) VALUES (?, ?, ?, ?)",
                (title, path, fmt, _now()),
            )
            return int(cur.lastrowid)

    def update_book(self, book_id: int, **fields: Any) -> None:
        allowed = {"title", "pages", "chunks", "chars", "ocr_pages", "status", "error", "starred", "indexed_at"}
        data = {k: v for k, v in fields.items() if k in allowed}
        if not data:
            return
        sets = ", ".join(f"{k}=?" for k in data)
        with self._write() as con:
            con.execute(f"UPDATE books SET {sets} WHERE id=?", [*data.values(), book_id])

    def delete_book(self, book_id: int) -> None:
        with self._write() as con:
            con.execute("DELETE FROM chunks WHERE book_id=?", (book_id,))
            con.execute("DELETE FROM books WHERE id=?", (book_id,))

    def list_books(self, limit: int = 200) -> list[Book]:
        rows = self._conn().execute(
            "SELECT * FROM books ORDER BY starred DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [Book(**dict(r)) for r in rows]

    def get_book(self, book_id: int) -> Book | None:
        row = self._conn().execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone()
        return Book(**dict(row)) if row else None

    def library_stats(self) -> dict[str, int]:
        con = self._conn()
        books = con.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        chars = con.execute("SELECT COALESCE(SUM(chars),0) FROM books").fetchone()[0]
        indexed = con.execute(
            "SELECT COUNT(*) FROM books WHERE status='已索引'"
        ).fetchone()[0]
        return {"books": books, "chunks": chunks, "chars": chars, "indexed": indexed}

    def clear_chunks(self, book_id: int) -> None:
        with self._write() as con:
            con.execute("DELETE FROM chunks WHERE book_id=?", (book_id,))

    def add_chunks(self, book_id: int, chunks: Sequence[dict]) -> None:
        """chunks: dicts with ordinal, page, heading, text, tokens(list)."""
        if not chunks:
            return
        rows = [
            (
                book_id,
                c["ordinal"],
                c.get("page"),
                c.get("heading", ""),
                c["text"],
                json.dumps(c.get("tokens", []), ensure_ascii=False),
            )
            for c in chunks
        ]
        with self._write() as con:
            con.executemany(
                "INSERT INTO chunks(book_id, ordinal, page, heading, text, tokens) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )

    def count_chunks(self) -> int:
        return int(self._conn().execute("SELECT COUNT(*) FROM chunks").fetchone()[0])

    def iter_chunks(self, book_id: int | None = None) -> Iterator[sqlite3.Row]:
        sql = """SELECT c.id, c.book_id, c.ordinal, c.page, c.heading, c.text, c.tokens,
                        b.title AS book_title
                 FROM chunks c JOIN books b ON b.id = c.book_id"""
        args: tuple = ()
        if book_id:
            sql += " WHERE c.book_id=?"
            args = (book_id,)
        sql += " ORDER BY c.book_id, c.ordinal"
        for row in self._conn().execute(sql, args):
            yield row

    def fts_search(self, match: str, limit: int) -> list[tuple[int, float]]:
        """Return [(chunk_id, bm25)] ranked best-first. Empty on failure."""
        if not self.fts_enabled or not match.strip():
            return []
        try:
            rows = self._conn().execute(
                """SELECT rowid, bm25(chunks_fts) AS score FROM chunks_fts
                   WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT ?""",
                (match, limit),
            ).fetchall()
            return [(int(r[0]), float(r[1])) for r in rows]
        except sqlite3.OperationalError:
            return []

    def get_chunks_by_ids(self, ids: Sequence[int]) -> dict[int, dict]:
        if not ids:
            return {}
        placeholders = ",".join(["?"] * len(ids))
        rows = self._conn().execute(
            f"""SELECT c.id, c.book_id, c.page, c.heading, c.text, c.tokens,
                       b.title AS book_title
                FROM chunks c JOIN books b ON b.id = c.book_id
                WHERE c.id IN ({placeholders})""",
            list(ids),
        ).fetchall()
        out: dict[int, dict] = {}
        for r in rows:
            out[int(r["id"])] = {
                "id": int(r["id"]),
                "book_id": int(r["book_id"]),
                "book_title": r["book_title"],
                "page": r["page"],
                "heading": r["heading"] or "",
                "text": r["text"],
                "tokens": _json_loads(r["tokens"], []),
            }
        return out

    # ------------------------------------------------------------- export
    def export_problems_json(self) -> str:
        problems = self.list_problems(limit=100000)
        payload = {
            "app": "MathGuide",
            "exported_at": _now(),
            "problems": [p.__dict__ for p in problems],
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    def export_problems_markdown(self) -> str:
        problems = self.list_problems(limit=100000)
        parts = ["# 数学题库导出", "", f"导出于 {_now()}，共 {len(problems)} 题。", ""]
        for p in problems:
            star = "⭐ " if p.starred else ""
            parts.append(f"## {star}{p.title}")
            meta = " · ".join(
                x for x in (p.category, p.ptype, p.difficulty, p.mastery, p.kind) if x
            )
            if meta:
                parts.append(f"*{meta}*")
            origin = " · ".join(
                x for x in (p.source, p.origin, f"原题 #{p.parent_id}" if p.parent_id else "") if x
            )
            if origin:
                parts.append(f"来源：{origin}")
            if p.tags:
                parts.append("标签：" + "、".join(p.tags))
            if p.method:
                parts.append(f"**方法**：{p.method}")
            parts.append("")
            if p.statement:
                parts.extend(["**题目**", "", p.statement, ""])
            if p.answer:
                parts.extend(["**答案**", "", p.answer, ""])
            if p.solution:
                parts.extend(["**解答**", "", p.solution, ""])
            if p.note:
                parts.extend(["**笔记**", "", p.note, ""])
            parts.append("---")
            parts.append("")
        return "\n".join(parts)

    def backup_paths(self) -> list[Path]:
        return [self.path, self.path.with_suffix(".db-wal"), self.path.with_suffix(".db-shm")]

    def stats(self) -> dict[str, Any]:
        lib = self.library_stats()
        probs = self.count_problems()
        sessions = self._conn().execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        return {**lib, **probs, "sessions": sessions}


def last_user_mode(messages: Iterable[Message]) -> str:
    for m in reversed(list(messages)):
        if m.role == "assistant":
            return m.mode or "chat"
    return ""
