"""Zero-VRAM persistent long-term memory backed by stdlib SQLite WAL + FTS5."""

from __future__ import annotations

import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


def sanitize_fts_query(query: str, *, join_operator: str = "OR") -> str:
    """Convert arbitrary user text into a safe FTS5 MATCH expression.

    Quotes every alphanumeric token so FTS5 operators/punctuation such as
    `-`, `*`, `:`, `+`, `"`, `C++`, `O(log n)`, `AND`, `OR` never raise
    `sqlite3.OperationalError`.
    """
    tokens = _FTS_TOKEN_RE.findall(query or "")
    if not tokens:
        return ""
    # Preserve order and deduplicate tokens case-insensitively
    unique: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        low = tok.lower()
        if low not in seen:
            seen.add(low)
            unique.append(tok)

    # Prefer >=2-char tokens when mixed with 1-char noise unless all tokens are 1 char
    filtered = [t for t in unique if len(t) >= 2] or unique
    op = " AND " if join_operator.upper() == "AND" else " OR "
    return op.join(f'"{t}"' for t in filtered[:12])


class MemoryStore:
    """Thread-safe persistent SQLite WAL + FTS5 store for long-term facts & session history."""

    def __init__(self, db_path: str | Path = "data/vayu_memory.db") -> None:
        raw_str = str(db_path)
        self.db_path: Path | None = None if raw_str == ":memory:" else Path(raw_str)
        if self.db_path is not None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(raw_str, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA foreign_keys=ON;")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS facts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL DEFAULT 'general',
                    key TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    pinned INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1
                );
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_facts_active_pinned
                ON facts (active, pinned, updated_at DESC);
                """
            )
            cur.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts USING fts5(
                    category, key, content, tokenize='unicode61'
                );
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at REAL NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'cli',
                    summary TEXT NOT NULL DEFAULT ''
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    FOREIGN KEY (session_id) REFERENCES sessions(id)
                );
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_messages_session_created
                ON messages (session_id, created_at DESC);
                """
            )
            cur.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                    role, content, tokenize='unicode61'
                );
                """
            )
            self._conn.commit()

    def save_fact(
        self,
        content: str,
        *,
        category: str = "general",
        key: str = "",
        pinned: bool = True,
    ) -> dict[str, Any]:
        """Store or deduplicate/update an active persistent fact and sync `facts_fts`."""
        cleaned = " ".join(content.strip().split())
        if not cleaned:
            raise ValueError("Fact content cannot be empty.")

        cat_clean = " ".join(category.strip().lower().split()) or "general"
        key_clean = " ".join(key.strip().lower().split())
        pinned_int = 1 if pinned else 0
        now = time.time()

        with self._lock:
            cur = self._conn.cursor()
            existing = None
            if key_clean:
                existing = cur.execute(
                    """
                    SELECT * FROM facts
                    WHERE active = 1 AND lower(category) = ? AND lower(key) = ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (cat_clean, key_clean),
                ).fetchone()

            if existing is None:
                norm_low = cleaned.lower()
                for row in cur.execute(
                    "SELECT * FROM facts WHERE active = 1"
                ).fetchall():
                    if " ".join(str(row["content"]).strip().lower().split()) == norm_low:
                        existing = row
                        break

            if existing is not None:
                fact_id = int(existing["id"])
                cur.execute(
                    """
                    UPDATE facts
                    SET category = ?, key = ?, content = ?, pinned = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (cat_clean, key_clean or str(existing["key"]), cleaned, pinned_int, now, fact_id),
                )
                cur.execute("DELETE FROM facts_fts WHERE rowid = ?", (fact_id,))
                cur.execute(
                    "INSERT INTO facts_fts(rowid, category, key, content) VALUES (?, ?, ?, ?)",
                    (fact_id, cat_clean, key_clean or str(existing["key"]), cleaned),
                )
                self._conn.commit()
                row_out = cur.execute("SELECT * FROM facts WHERE id = ?", (fact_id,)).fetchone()
                out = dict(row_out)
                out["deduplicated"] = True
                return out

            cur.execute(
                """
                INSERT INTO facts (category, key, content, pinned, created_at, updated_at, active)
                VALUES (?, ?, ?, ?, ?, ?, 1)
                """,
                (cat_clean, key_clean, cleaned, pinned_int, now, now),
            )
            fact_id = int(cur.lastrowid)
            cur.execute(
                "INSERT INTO facts_fts(rowid, category, key, content) VALUES (?, ?, ?, ?)",
                (fact_id, cat_clean, key_clean, cleaned),
            )
            self._conn.commit()
            row_out = cur.execute("SELECT * FROM facts WHERE id = ?", (fact_id,)).fetchone()
            out = dict(row_out)
            out["deduplicated"] = False
            return out

    def list_facts(
        self,
        *,
        pinned_only: bool = False,
        active_only: bool = True,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return stored facts ordered by pinned status and recency."""
        clauses: list[str] = []
        if active_only:
            clauses.append("active = 1")
        if pinned_only:
            clauses.append("pinned = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT * FROM facts
            {where}
            ORDER BY pinned DESC, updated_at DESC, id DESC
            LIMIT ?
        """
        with self._lock:
            rows = self._conn.execute(sql, (max(0, int(limit)),)).fetchall()
        return [dict(r) for r in rows]

    def search_facts(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        """Search active facts via FTS5 `bm25`, falling back cleanly to `LIKE`."""
        cleaned = " ".join(query.strip().split())
        lim = max(1, int(limit))
        if not cleaned:
            return self.list_facts(limit=lim)

        fts_expr = sanitize_fts_query(cleaned, join_operator="OR")
        rows: list[sqlite3.Row] = []
        with self._lock:
            if fts_expr:
                try:
                    rows = self._conn.execute(
                        """
                        SELECT f.*
                        FROM facts_fts
                        JOIN facts f ON f.id = facts_fts.rowid
                        WHERE facts_fts MATCH ? AND f.active = 1
                        ORDER BY bm25(facts_fts), f.updated_at DESC
                        LIMIT ?
                        """,
                        (fts_expr, lim),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []

            if not rows:
                like_pat = f"%{cleaned}%"
                rows = self._conn.execute(
                    """
                    SELECT * FROM facts
                    WHERE active = 1 AND (content LIKE ? OR key LIKE ? OR category LIKE ?)
                    ORDER BY pinned DESC, updated_at DESC
                    LIMIT ?
                    """,
                    (like_pat, like_pat, like_pat, lim),
                ).fetchall()

        return [dict(r) for r in rows]

    def forget_fact(self, identifier_or_query: int | str) -> dict[str, Any]:
        """Soft-delete matching active fact(s) by numeric ID or query and remove from `facts_fts`."""
        now = time.time()
        raw_str = str(identifier_or_query).strip()
        with self._lock:
            cur = self._conn.cursor()
            targets: list[dict[str, Any]] = []

            if isinstance(identifier_or_query, int) or raw_str.isdigit():
                fact_id = int(raw_str)
                row = cur.execute(
                    "SELECT * FROM facts WHERE id = ? AND active = 1", (fact_id,)
                ).fetchone()
                if row is not None:
                    targets = [dict(row)]
            elif raw_str:
                # 1. Exact LIKE substring first
                like_pat = f"%{raw_str}%"
                rows = cur.execute(
                    """
                    SELECT * FROM facts
                    WHERE active = 1 AND (content LIKE ? OR key LIKE ?)
                    ORDER BY updated_at DESC
                    """,
                    (like_pat, like_pat),
                ).fetchall()
                targets = [dict(r) for r in rows]

                # 2. Strict AND FTS5 match
                if not targets:
                    and_expr = sanitize_fts_query(raw_str, join_operator="AND")
                    if and_expr:
                        try:
                            rows = cur.execute(
                                """
                                SELECT f.*
                                FROM facts_fts
                                JOIN facts f ON f.id = facts_fts.rowid
                                WHERE facts_fts MATCH ? AND f.active = 1
                                ORDER BY bm25(facts_fts)
                                """,
                                (and_expr,),
                            ).fetchall()
                            targets = [dict(r) for r in rows]
                        except sqlite3.OperationalError:
                            targets = []

                # 3. Fallback to top BM25 hit when user gives paraphrases
                if not targets:
                    fts_hits = self.search_facts(raw_str, limit=1)
                    if fts_hits:
                        targets = [fts_hits[0]]

            for item in targets:
                fid = int(item["id"])
                cur.execute(
                    "UPDATE facts SET active = 0, updated_at = ? WHERE id = ?",
                    (now, fid),
                )
                cur.execute("DELETE FROM facts_fts WHERE rowid = ?", (fid,))

            if targets:
                self._conn.commit()

        return {"count": len(targets), "removed": targets}

    def start_session(self, mode: str = "cli", summary: str = "") -> int:
        """Create a new persisted conversation session and return its row ID."""
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "INSERT INTO sessions (started_at, mode, summary) VALUES (?, ?, ?)",
                (now, mode.strip() or "cli", summary.strip()),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def log_message(self, session_id: int, role: str, content: str) -> int:
        """Persist a conversation message and index it into `messages_fts`."""
        cleaned = content.strip()
        if not cleaned:
            return 0
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                INSERT INTO messages (session_id, role, content, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (int(session_id), role.strip() or "user", cleaned, now),
            )
            msg_id = int(cur.lastrowid)
            cur.execute(
                "INSERT INTO messages_fts(rowid, role, content) VALUES (?, ?, ?)",
                (msg_id, role.strip() or "user", cleaned),
            )
            self._conn.commit()
            return msg_id

    def search_history(
        self,
        query: str,
        *,
        exclude_session_id: int | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Search archived chat messages via FTS5 `bm25`, with `LIKE` fallback."""
        cleaned = " ".join(query.strip().split())
        lim = max(1, int(limit))
        fts_expr = sanitize_fts_query(cleaned, join_operator="OR") if cleaned else ""

        rows: list[sqlite3.Row] = []
        with self._lock:
            if not cleaned:
                if exclude_session_id is not None:
                    rows = self._conn.execute(
                        """
                        SELECT * FROM messages
                        WHERE session_id != ?
                        ORDER BY created_at DESC, id DESC
                        LIMIT ?
                        """,
                        (int(exclude_session_id), lim),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        "SELECT * FROM messages ORDER BY created_at DESC, id DESC LIMIT ?",
                        (lim,),
                    ).fetchall()
                return [dict(r) for r in rows]

            if fts_expr:
                try:
                    if exclude_session_id is not None:
                        rows = self._conn.execute(
                            """
                            SELECT m.*
                            FROM messages_fts
                            JOIN messages m ON m.id = messages_fts.rowid
                            WHERE messages_fts MATCH ? AND m.session_id != ?
                            ORDER BY bm25(messages_fts), m.created_at DESC
                            LIMIT ?
                            """,
                            (fts_expr, int(exclude_session_id), lim),
                        ).fetchall()
                    else:
                        rows = self._conn.execute(
                            """
                            SELECT m.*
                            FROM messages_fts
                            JOIN messages m ON m.id = messages_fts.rowid
                            WHERE messages_fts MATCH ?
                            ORDER BY bm25(messages_fts), m.created_at DESC
                            LIMIT ?
                            """,
                            (fts_expr, lim),
                        ).fetchall()
                except sqlite3.OperationalError:
                    rows = []

            if not rows:
                like_pat = f"%{cleaned}%"
                if exclude_session_id is not None:
                    rows = self._conn.execute(
                        """
                        SELECT * FROM messages
                        WHERE session_id != ? AND content LIKE ?
                        ORDER BY created_at DESC
                        LIMIT ?
                        """,
                        (int(exclude_session_id), like_pat, lim),
                    ).fetchall()
                else:
                    rows = self._conn.execute(
                        """
                        SELECT * FROM messages
                        WHERE content LIKE ?
                        ORDER BY created_at DESC
                        LIMIT ?
                        """,
                        (like_pat, lim),
                    ).fetchall()

        return [dict(r) for r in rows]

    def get_stats(self) -> dict[str, Any]:
        """Return lightweight counts and DB file size metrics."""
        with self._lock:
            active_facts = int(
                self._conn.execute("SELECT COUNT(*) FROM facts WHERE active = 1").fetchone()[0]
            )
            pinned_facts = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM facts WHERE active = 1 AND pinned = 1"
                ).fetchone()[0]
            )
            sessions = int(self._conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
            messages = int(self._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])

        size_kb = 0.0
        if self.db_path is not None and self.db_path.exists():
            size_kb = round(self.db_path.stat().st_size / 1024.0, 2)

        return {
            "active_facts": active_facts,
            "pinned_facts": pinned_facts,
            "sessions": sessions,
            "messages": messages,
            "db_path": str(self.db_path) if self.db_path is not None else ":memory:",
            "db_size_kb": size_kb,
        }

    def close(self) -> None:
        """Close the SQLite connection cleanly."""
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True
