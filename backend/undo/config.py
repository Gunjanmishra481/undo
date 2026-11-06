"""Settings, read once from environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


def _flag(name: str, default: bool) -> bool:
    return _env(name, "1" if default else "0").lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    # Postgres in production, e.g. postgresql+psycopg://user:pass@host:5432/undo
    database_url: str = field(default_factory=lambda: _env("UNDO_DATABASE_URL", "sqlite:///undo.db"))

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

    # Lifetime the API accepts for partner-issued user tokens.
    max_user_token_seconds: int = field(default_factory=lambda: int(_env("UNDO_MAX_USER_TOKEN_SECONDS", "3600")))

    # Allowed browser origins for the web app (comma-separated). "*" only for development.
    cors_origins: str = field(default_factory=lambda: _env("UNDO_CORS_ORIGINS", "*"))


settings = Settings()
