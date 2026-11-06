"""SQLite storage. The audit log is append-only, enforced by triggers in the database itself."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    relation TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS payments (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    payee_phone TEXT NOT NULL,
    payee_name TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    user_message TEXT NOT NULL,
    payment_id TEXT REFERENCES payments(id),
    intended_contact_id TEXT REFERENCES contacts(id),
    slip_kind TEXT,
    explanation TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    recipient_token TEXT UNIQUE,
    return_link_id TEXT,
    return_link_url TEXT,
    dispute_ref TEXT,
    followups INTEGER NOT NULL DEFAULT 0,
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS proposals (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES cases(id),
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    decided_at TEXT,
    task_token TEXT
);

CREATE TABLE IF NOT EXISTS audit_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id TEXT NOT NULL,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL CHECK (actor IN ('user', 'agent', 'system', 'recipient')),
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}'
);

CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;

CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_events
BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END;
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """A small thread-safe wrapper: one connection, one lock (the demo is single-tenant)."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def one(self, sql: str, *args: Any) -> dict | None:
        with self._lock:
            row = self._conn.execute(sql, args).fetchone()
            return dict(row) if row else None

    def all(self, sql: str, *args: Any) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    def audit(self, case_id: str, actor: str, kind: str, summary: str, **detail: Any) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO audit_events (case_id, ts, actor, kind, summary, detail) VALUES (?,?,?,?,?,?)",
                (case_id, now_iso(), actor, kind, summary, json.dumps(detail, default=str)),
            )

    def reset(self) -> None:
        """Wipe everything for a fresh demo run (drops the audit triggers' table too)."""
        with self._lock:
            self._conn.executescript(
                """
                DROP TRIGGER IF EXISTS audit_no_update;
                DROP TRIGGER IF EXISTS audit_no_delete;
                DROP TABLE IF EXISTS audit_events;
                DROP TABLE IF EXISTS proposals;
                DROP TABLE IF EXISTS cases;
                DROP TABLE IF EXISTS payments;
                DROP TABLE IF EXISTS contacts;
                """
            )
            self._conn.executescript(SCHEMA)
            self._conn.commit()
