"""Database engine, sessions, and the append-only guard on the audit log."""
from __future__ import annotations

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine as SAEngine
from sqlalchemy.orm import Session, sessionmaker

from .models import Base

# The audit log must never change after it is written. These triggers enforce that in
# the database itself, so no code path (or person with app credentials) can rewrite it.
APPEND_ONLY_SQL = {
    "postgresql": [
        """
        CREATE OR REPLACE FUNCTION undo_audit_append_only() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'audit_events is append-only'; END;
        $$ LANGUAGE plpgsql
        """,
        "DROP TRIGGER IF EXISTS audit_events_append_only ON audit_events",
        """
        CREATE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events
        FOR EACH ROW EXECUTE FUNCTION undo_audit_append_only()
        """,
    ],
    "sqlite": [
        """CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_events
        BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END""",
        """CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_events
        BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END""",
    ],
}


def install_append_only(conn) -> None:
    for stmt in APPEND_ONLY_SQL.get(conn.dialect.name, []):
        conn.execute(text(stmt))


def make_engine(url: str) -> SAEngine:
    kwargs: dict = {"future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs.update(pool_pre_ping=True, pool_size=5, max_overflow=10)
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

    return engine


def create_schema(engine: SAEngine) -> None:
    """For development and tests. Production uses Alembic migrations (backend/migrations)."""
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        install_append_only(conn)


def session_factory(engine: SAEngine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False, future=True)
