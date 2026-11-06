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
from .money import mask_phone, parse_amount_paise, rupees

# India has no daylight saving, so a fixed offset works on every OS
# (Windows has no time-zone database for zoneinfo).
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def ist_time(iso: str) -> str:
    # "%-I" is not supported on Windows, so strip the leading zero by hand.
    return datetime.fromisoformat(iso).astimezone(IST).strftime("%I:%M %p").lstrip("0")


def ist_date(iso: str) -> str:
    d = datetime.fromisoformat(iso).astimezone(IST)
    return f"{d.day} {d.strftime('%b')}"


def fill(template: str, facts: dict, link: str = "") -> str:
    values = {
        "AMOUNT": rupees(facts["amount_paise"]),
        "WRONG_NUMBER": mask_phone(facts["wrong_phone"]),
        "WRONG_NAME": facts["wrong_name"].title(),
        "INTENDED_NAME": facts["intended_name"],
        "INTENDED_RELATION": (facts.get("intended_relation") or "contact").lower(),
        "INTENDED_NUMBER": mask_phone(facts["intended_phone"]),
        "TIME": ist_time(facts["paid_at"]),
        "DATE": ist_date(facts["paid_at"]),
        "LINK": link,
        "DISPUTE_REF": facts.get("dispute_ref", ""),
        "CASE_ID": facts.get("case_id", ""),
    }
    return re.sub(r"\{([A-Z_]+)\}", lambda m: values.get(m.group(1), m.group(0)), template)


def slip_sentence(facts: dict) -> str:
    pos = facts["positions"]
    n = len(facts["wrong_phone"])
    if facts["slip_kind"] == "swap":
        where = "last two digits" if pos[-1] == n - 1 else "two digits"
        return f"The {where} look swapped compared with your {{INTENDED_RELATION}}’s number, {{INTENDED_NUMBER}}."
    return "It is one digit off your {INTENDED_RELATION}’s number, {INTENDED_NUMBER}."


class OfflineLLM:
    """Deterministic rules and templates: no network, same answer every time."""

    name = "offline"

    def parse(self, message: str) -> dict:
        text = message.lower()
        wants = any(
            w in text
            for w in ("wrong", "mistake", "by mistake", "galti", "incorrect", "sent to", "back", "return")
        )
        return {"amount_paise": parse_amount_paise(message), "wants_recovery": wants}

    def explain_template(self, facts: dict) -> str:
        return (
            "Found it: {AMOUNT} to {WRONG_NUMBER} ({WRONG_NAME}) at {TIME}. "
            + slip_sentence(facts)
            + " Shall I ask them to return it and raise a UPI dispute?"
        )

    def followup_template(self, facts: dict) -> str:
        return (
            "Reminder: {AMOUNT} reached you by mistake on {DATE}. "
            "It was meant for someone else. Please return it with one tap: {LINK}"
        )

    def escalation_template(self, facts: dict) -> str:
        return (
            "To: Beneficiary bank, grievance desk\n"
            "Case: {CASE_ID} · {AMOUNT} · {DATE}, {TIME}\n"
            "Credited to: {WRONG_NUMBER} ({WRONG_NAME}), meant for {INTENDED_NUMBER}\n"
            "Recipient contacted: return request and one reminder, no reply yet\n"
            "UPI dispute: {DISPUTE_REF}, open\n"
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
                "Classify a Paytm user's message. Reply with JSON only: "
                '{"wants_recovery": true|false}. wants_recovery is true when the user says '
                "they sent money to the wrong person or number.",
                message,
            )
            data = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])
            base["wants_recovery"] = bool(data.get("wants_recovery", base["wants_recovery"]))
        except Exception:
            pass
        # The amount always comes from code, never from the model.
        return base

    def _placeholder_text(self, system: str, facts: dict, fallback: str) -> str:
        safe_facts = {
            "slip": facts["slip_kind"],
            "intended_relation": facts.get("intended_relation", ""),
            "placeholders": [
                "{AMOUNT}", "{WRONG_NUMBER}", "{WRONG_NAME}", "{INTENDED_NUMBER}",
                "{INTENDED_RELATION}", "{TIME}", "{DATE}", "{LINK}", "{DISPUTE_REF}", "{CASE_ID}",
            ],
        }
        try:
            text = self._ask(
                system
                + " Never write digits. Use only these placeholders for amounts, numbers, "
                "names, dates and links, exactly as written.",
                json.dumps(safe_facts),
            )
        except Exception:
            return fallback
        return fallback if re.search(r"\d", text) else text

    def explain_template(self, facts: dict) -> str:
        return self._placeholder_text(
            "Write two short, calm sentences for a Paytm user who sent money to the wrong "
            "number: say what was found and why it looks like a slip, then ask whether to "
            "request the money back and raise a UPI dispute.",
            facts,
            super().explain_template(facts),
        )

    def followup_template(self, facts: dict) -> str:
        return self._placeholder_text(
            "Write a polite one-line reminder to a stranger who received money by mistake, "
            "asking them to return it with the link.",
            facts,
            super().followup_template(facts),
        )


def make_llm() -> OfflineLLM:
    if settings.llm == "bedrock":
        return BedrockLLM()
    return OfflineLLM()
