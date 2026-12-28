"""SQLite-backed local development store for testing feedback without PostgreSQL/.env.

Only active when APP_ENV=development, FEEDBACK_LOCAL_DEV_MODE=true, and no
PostgreSQL DATABASE_URL is configured.
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_LOCAL_DB_PATH = Path(".tmp_feedback_dev.sqlite3")

_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS feedback_threads (
    thread_id TEXT PRIMARY KEY,
    owner_hash TEXT NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('question', 'feedback')),
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'answered')),
    version INTEGER NOT NULL DEFAULT 1,
    pending_since TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feedback_messages (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES feedback_threads(thread_id) ON DELETE CASCADE,
    sender TEXT NOT NULL CHECK (sender IN ('user', 'admin')),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    edited_at TEXT
);

CREATE TABLE IF NOT EXISTS feedback_attachments (
    attachment_id TEXT PRIMARY KEY,
    message_id TEXT NOT NULL REFERENCES feedback_messages(message_id) ON DELETE CASCADE,
    file_name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    data BLOB NOT NULL,
    created_at TEXT NOT NULL
);
"""

_ANY_PATTERN = re.compile(r"(\w+(?:\.\w+)?)\s*=\s*ANY\(:([a-zA-Z0-9_]+)\)")


class _SqliteResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None, scalar: Any = None) -> None:
        self._rows = rows or []
        self._scalar = scalar

    def mappings(self) -> _SqliteResult:
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._rows

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def scalar_one_or_none(self) -> Any:
        if self._scalar is not None:
            return self._scalar
        if self._rows:
            return next(iter(self._rows[0].values()))
        return None

    def scalar_one(self) -> Any:
        return self.scalar_one_or_none()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_iso(value: Any) -> Any:
    if isinstance(value, str) and value and ("T" in value or value.endswith("Z")):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return value
    return value


def _normalize_row(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    for key in ("created_at", "updated_at", "pending_since", "edited_at"):
        if key in out and out[key] is not None:
            out[key] = _parse_iso(out[key])
    if "has_attachments" in out:
        out["has_attachments"] = bool(out["has_attachments"])
    return out


class SqliteFeedbackSession:
    """Async-compatible SQLite session executing feedback_routes queries."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _SqliteResult:
        sql = " ".join(str(statement).split())
        bound: dict[str, Any] = dict(params or {})

        # Convert datetime parameters to ISO strings
        for k, v in list(bound.items()):
            if isinstance(v, datetime):
                bound[k] = v.isoformat()

        # Handle INSERT statements with server-generated UUID & timestamps
        if sql.startswith("INSERT INTO feedback_threads"):
            tid = str(uuid.uuid4())
            now = _now_iso()
            self._conn.execute(
                """
                INSERT INTO feedback_threads
                    (thread_id, owner_hash, type, title, status, version, pending_since, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'pending', 1, ?, ?, ?)
                """,
                (tid, bound["owner_hash"], bound["type"], bound.get("title", ""), now, now, now),
            )
            return _SqliteResult(rows=[{"thread_id": tid}])

        if sql.startswith("INSERT INTO feedback_messages"):
            mid = str(uuid.uuid4())
            now = _now_iso()
            sender = "user" if "'user'" in sql else "admin"
            self._conn.execute(
                """
                INSERT INTO feedback_messages
                    (message_id, thread_id, sender, content, created_at, edited_at)
                VALUES (?, ?, ?, ?, ?, NULL)
                """,
                (mid, bound["thread_id"], sender, bound["content"], now),
            )
            return _SqliteResult(rows=[{"message_id": mid}])

        if sql.startswith("INSERT INTO feedback_attachments"):
            aid = str(uuid.uuid4())
            now = _now_iso()
            self._conn.execute(
                """
                INSERT INTO feedback_attachments
                    (attachment_id, message_id, file_name, mime_type, size_bytes, data, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    aid,
                    bound["message_id"],
                    bound["file_name"],
                    bound["mime_type"],
                    bound["size_bytes"],
                    sqlite3.Binary(bytes(bound["data"])),
                    now,
                ),
            )
            return _SqliteResult(rows=[{"attachment_id": aid}])

        # Translate PostgreSQL syntax differences to SQLite
        translated = sql.replace(" FOR UPDATE", "")
        translated = translated.replace("now()", f"'{_now_iso()}'")
        translated = translated.replace(
            "t.pending_since ASC NULLS LAST",
            "(t.pending_since IS NULL) ASC, t.pending_since ASC",
        )

        # Expand `col = ANY(:list_param)` into `col IN (:item_0, :item_1, ...)`
        if "= ANY(:" in translated:
            def _replace_any(match: re.Match[str]) -> str:
                col = match.group(1)
                pname = match.group(2)
                values = list(bound.get(pname) or [])
                if not values:
                    return "1 = 0"
                placeholders = ", ".join(f":{pname}__item_{idx}" for idx in range(len(values)))
                for idx, val in enumerate(values):
                    bound[f"{pname}__item_{idx}"] = val
                return f"{col} IN ({placeholders})"

            translated = _ANY_PATTERN.sub(_replace_any, translated)

        # Unwrap `SELECT EXISTS ( SELECT 1 ... )` into `SELECT EXISTS ( SELECT 1 ... )` (SQLite supports this!)
        cur = self._conn.execute(translated, bound)
        if translated.startswith(("SELECT", "WITH")):
            rows = [_normalize_row(row) for row in cur.fetchall()]
            if len(rows) == 1 and len(rows[0]) == 1 and (
                translated.startswith("SELECT EXISTS") or translated.startswith("SELECT count(*)")
            ):
                val = next(iter(rows[0].values()))
                if translated.startswith("SELECT EXISTS"):
                    val = bool(val)
                return _SqliteResult(rows=rows, scalar=val)
            return _SqliteResult(rows=rows)

        if "RETURNING" in translated:
            rows = [_normalize_row(row) for row in cur.fetchall()]
            return _SqliteResult(rows=rows)
        return _SqliteResult()

    async def commit(self) -> None:
        self._conn.commit()


_db_lock = asyncio.Lock()


@asynccontextmanager
async def local_feedback_session_scope(db_path: Path | None = None) -> AsyncIterator[SqliteFeedbackSession]:
    """Yield a serialized SQLite session for local dev testing without PostgreSQL."""
    target = db_path or DEFAULT_LOCAL_DB_PATH
    async with _db_lock:
        conn = sqlite3.connect(str(target), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.executescript(_SCHEMA_SQL)
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(feedback_threads)").fetchall()}
        if "title" not in cols:
            conn.execute("ALTER TABLE feedback_threads ADD COLUMN title TEXT NOT NULL DEFAULT ''")
        try:
            yield SqliteFeedbackSession(conn)
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
