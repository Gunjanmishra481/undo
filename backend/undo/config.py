"""Settings, read once from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import quote


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


def _flag(name: str, default: bool) -> bool:
    return _env(name, "1" if default else "0").lower() in ("1", "true", "yes", "on")


def _database_url() -> str:
    """UNDO_DATABASE_URL, or a URL built from the UNDO_DB_* parts ECS injects from the RDS secret."""
    url, host = _env("UNDO_DATABASE_URL", ""), _env("UNDO_DB_HOST", "")
    if url or not host:
        return url or "sqlite:///undo.db"
    user, password = quote(_env("UNDO_DB_USER", ""), safe=""), quote(_env("UNDO_DB_PASSWORD", ""), safe="")
    port, name = _env("UNDO_DB_PORT", "5432"), _env("UNDO_DB_NAME", "undo")
    return f"postgresql+psycopg://{user}:{password}@{host}:{port}/{name}?sslmode=require"


@dataclass(frozen=True)
class Settings:
    # Postgres in production, e.g. postgresql+psycopg://user:pass@host:5432/undo
    database_url: str = field(default_factory=_database_url)

    # "offline" uses rules and templates; "bedrock" calls Amazon Bedrock.
    llm: str = field(default_factory=lambda: _env("UNDO_LLM", "offline"))
    bedrock_model_id: str = field(default_factory=lambda: _env("UNDO_BEDROCK_MODEL_ID", ""))
    aws_region: str = field(default_factory=lambda: _env("AWS_REGION", "ap-south-1"))

    # How long to wait for the recipient before the first follow-up (production: about a day).
    followup_seconds: int = field(default_factory=lambda: int(_env("UNDO_FOLLOWUP_SECONDS", "86400")))
    # How long to wait for the recipient's bank after escalating before offering next steps (about a week).
    escalation_wait_seconds: int = field(default_factory=lambda: int(_env("UNDO_ESCALATION_WAIT_SECONDS", "604800")))
    # How far back to look for the wrong payment.
    lookback_days: int = field(default_factory=lambda: int(_env("UNDO_LOOKBACK_DAYS", "7")))

    # Run the timer and webhook worker inside the API process (fine for one instance).
    inline_worker: bool = field(default_factory=lambda: _flag("UNDO_INLINE_WORKER", True))
    worker_interval: float = field(default_factory=lambda: float(_env("UNDO_WORKER_INTERVAL", "1.0")))

    # Sandbox partner and demo endpoints. Never enable in production.
    sandbox: bool = field(default_factory=lambda: _flag("UNDO_SANDBOX", False))
    # The sandbox bank lives in the API process. A separate worker reaches it here, e.g.
    # https://undo.example/sandbox/partner, and runs with UNDO_SANDBOX=0.
    sandbox_url: str = field(default_factory=lambda: _env("UNDO_SANDBOX_URL", ""))

    # Where partner secrets live: "db" (partner row) or "aws" (Secrets Manager, one secret per partner).
    secret_store: str = field(default_factory=lambda: _env("UNDO_SECRET_STORE", "db"))
    secret_prefix: str = field(default_factory=lambda: _env("UNDO_SECRET_PREFIX", "undo/partner/"))

    # Lifetime the API accepts for partner-issued user tokens.
    max_user_token_seconds: int = field(default_factory=lambda: int(_env("UNDO_MAX_USER_TOKEN_SECONDS", "3600")))

    # Allowed browser origins for the web app (comma-separated). "*" only for development.
    cors_origins: str = field(default_factory=lambda: _env("UNDO_CORS_ORIGINS", "*"))


settings = Settings()
