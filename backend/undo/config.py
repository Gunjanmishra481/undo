"""Settings, read once from environment variables.

Every external dependency sits behind a switch so the same code runs:
  * fully offline on a laptop (the defaults), and
  * on AWS with Bedrock, Step Functions and the Paytm sandbox.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    # Where cases, payments and the audit log live (SQLite file path).
    db_path: str = field(default_factory=lambda: _env("UNDO_DB_PATH", "undo.db"))

    # "offline" uses rules and templates; "bedrock" calls Amazon Bedrock.
    llm: str = field(default_factory=lambda: _env("UNDO_LLM", "offline"))
    bedrock_model_id: str = field(default_factory=lambda: _env("UNDO_BEDROCK_MODEL_ID", ""))
    aws_region: str = field(default_factory=lambda: _env("AWS_REGION", "ap-south-1"))

    # "local" runs timers in-process; "stepfunctions" hands the case to AWS Step Functions.
    workflow: str = field(default_factory=lambda: _env("UNDO_WORKFLOW", "local"))
    state_machine_arn: str = field(default_factory=lambda: _env("UNDO_STATE_MACHINE_ARN", ""))
    internal_secret: str = field(default_factory=lambda: _env("UNDO_INTERNAL_SECRET", "dev-secret"))

    # "stub" fakes the payment link; "paytm" calls the Paytm Payment Gateway sandbox.
    payments: str = field(default_factory=lambda: _env("UNDO_PAYMENTS", "stub"))
    paytm_mid: str = field(default_factory=lambda: _env("PAYTM_MID", ""))
    paytm_merchant_key: str = field(default_factory=lambda: _env("PAYTM_MERCHANT_KEY", ""))
    paytm_base_url: str = field(
        default_factory=lambda: _env("PAYTM_BASE_URL", "https://securestage.paytmpayments.com")
    )

    # Demo timing: the "Day 2" follow-up fires after this many seconds.
    followup_seconds: int = field(default_factory=lambda: int(_env("UNDO_FOLLOWUP_SECONDS", "60")))

    # Public URL of the web app, used to build the recipient's link.
    public_url: str = field(default_factory=lambda: _env("UNDO_PUBLIC_URL", "http://localhost:5173"))


settings = Settings()
