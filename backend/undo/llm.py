"""Language-model layer.

Rule: the model never types a figure. It writes with placeholders such as {AMOUNT};
code fills them from the payment record. Any digit in model output is rejected and
the offline template is used instead.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from .config import settings
from .money import mask_handle, parse_amount_paise, rupees

# India has no daylight saving, so a fixed offset works on every OS
# (Windows has no time-zone database for zoneinfo).
IST = timezone(timedelta(hours=5, minutes=30), "IST")

FRAUD_WORDS = (
    "scam", "fraud", "cheat", "cheated", "otp", "hacked", "stolen", "phishing", "fake call",
    "kyc", "lottery", "screen share", "anydesk", "unauthori",
)


def ist_time(dt: datetime) -> str:
    # "%-I" is not supported on Windows, so strip the leading zero by hand.
    return dt.astimezone(IST).strftime("%I:%M %p").lstrip("0")


def ist_date(dt: datetime) -> str:
    d = dt.astimezone(IST)
    return f"{d.day} {d.strftime('%b')}"


def handle_word(handle: str) -> str:
    return "UPI ID" if "@" in handle else "number"


def fill(template: str, facts: dict, link: str = "") -> str:
    values = {
        "AMOUNT": rupees(facts["amount_paise"]),
        "WRONG_HANDLE": mask_handle(facts["payee_handle"]),
        "WRONG_NAME": facts["payee_name"].title(),
        "INTENDED_NAME": facts["intended_name"].title(),
        "INTENDED_LABEL": (facts.get("intended_label") or "saved payee").lower(),
        "INTENDED_HANDLE": mask_handle(facts["intended_handle"]),
        "HANDLE_WORD": handle_word(facts["intended_handle"]),
        "TIME": ist_time(facts["paid_at"]),
        "DATE": ist_date(facts["paid_at"]),
        "LINK": link,
        "DISPUTE_REF": facts.get("dispute_ref") or "pending",
        "CASE_ID": facts.get("case_id", ""),
    }
    return re.sub(r"\{([A-Z_]+)\}", lambda m: values.get(m.group(1), m.group(0)), template)


def slip_sentence(facts: dict) -> str:
    pos = facts["positions"]
    local_len = len(facts["intended_handle"].split("@")[0])
    if facts["slip_kind"] == "swap":
        where = "last two characters" if pos[-1] == local_len - 1 else "two characters"
        if "@" not in facts["intended_handle"]:
            where = where.replace("characters", "digits")
        return f"The {where} look swapped compared with your {{INTENDED_LABEL}}’s {{HANDLE_WORD}}, {{INTENDED_HANDLE}}."
    unit = "digit" if "@" not in facts["intended_handle"] else "character"
    return f"It is one {unit} off your {{INTENDED_LABEL}}’s {{HANDLE_WORD}}, {{INTENDED_HANDLE}}."


class OfflineLLM:
    """Deterministic rules and templates: no network, same answer every time."""

    name = "offline"

    def parse(self, message: str) -> dict:
        text = message.lower()
        wants = any(
            w in text
            for w in ("wrong", "mistake", "galti", "incorrect", "sent to", "money back", "return", "typo", "wrongly")
        )
        fraud = any(w in text for w in FRAUD_WORDS)
        return {"amount_paise": parse_amount_paise(message), "wants_recovery": wants or fraud, "fraud": fraud}

    def explain_template(self, facts: dict) -> str:
        return (
            "Found it: {AMOUNT} to {WRONG_HANDLE} ({WRONG_NAME}) at {TIME}. "
            + slip_sentence(facts)
            + " Shall I ask them to return it and raise a UPI dispute?"
        )

    def escalation_template(self, facts: dict) -> str:
        return (
            "To: Beneficiary bank, grievance desk\n"
            "Case: {CASE_ID} · {AMOUNT} · {DATE}, {TIME}\n"
            "Credited to: {WRONG_HANDLE} ({WRONG_NAME}), meant for {INTENDED_HANDLE}\n"
            "Recipient contacted: a request to return the money and a reminder, no reply yet\n"
            "UPI dispute: {DISPUTE_REF}\n"
            "Asking: please contact your customer and help reverse the credit."
        )


class BedrockLLM(OfflineLLM):
    """Amazon Bedrock via the Converse API. Falls back to templates on any problem."""

    name = "bedrock"

    def __init__(self) -> None:
        import boto3  # imported lazily so offline runs need no AWS setup

        if not settings.bedrock_model_id:
            raise RuntimeError("Set UNDO_BEDROCK_MODEL_ID to use UNDO_LLM=bedrock")
        self.client = boto3.client("bedrock-runtime", region_name=settings.aws_region)

    def _ask(self, system: str, user: str) -> str:
        resp = self.client.converse(
            modelId=settings.bedrock_model_id,
            system=[{"text": system}],
            messages=[{"role": "user", "content": [{"text": user}]}],
            inferenceConfig={"maxTokens": 400, "temperature": 0},
        )
        return resp["output"]["message"]["content"][0]["text"].strip()

    def parse(self, message: str) -> dict:
        base = super().parse(message)
        try:
            raw = self._ask(
                "Classify a payment-app user's message. Reply with JSON only: "
                '{"wants_recovery": true|false, "fraud": true|false}. wants_recovery: they sent '
                "money to the wrong person or number by mistake. fraud: they were tricked, "
                "scammed, or someone took money without their consent.",
                message,
            )
            data = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
            base["wants_recovery"] = bool(data.get("wants_recovery")) or base["wants_recovery"]
            base["fraud"] = bool(data.get("fraud")) or base["fraud"]
        except Exception:  # noqa: BLE001
            pass
        return base  # the amount always comes from code, never from the model

    def explain_template(self, facts: dict) -> str:
        fallback = super().explain_template(facts)
        payload = {
            "slip": facts["slip_kind"],
            "placeholders": ["{AMOUNT}", "{WRONG_HANDLE}", "{WRONG_NAME}", "{INTENDED_HANDLE}",
                             "{INTENDED_LABEL}", "{HANDLE_WORD}", "{TIME}"],
        }
        try:
            text = self._ask(
                "Write two short, calm sentences for a payment-app user who sent money to the wrong "
                "recipient: say what was found and why it looks like a slip, then ask whether to request "
                "the money back and raise a UPI dispute. Never write digits; use only the given "
                "placeholders, exactly as written.",
                json.dumps(payload),
            )
        except Exception:  # noqa: BLE001
            return fallback
        return fallback if re.search(r"\d", text) else text


def make_llm() -> OfflineLLM:
    return BedrockLLM() if settings.llm == "bedrock" else OfflineLLM()
