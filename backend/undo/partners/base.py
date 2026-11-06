"""The partner contract: everything Undo needs from a payment app, and nothing more.

The partner keeps the money, the user's history and the UPI rails. Undo asks for one
action at a time, always after the user approved it, and passes an idempotency key so a
retried call never happens twice.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class PartnerError(Exception):
    """The partner's system refused or failed an action. Safe to retry with the same key."""


@dataclass(frozen=True)
class PaymentRecord:
    txn_id: str
    paid_at: datetime
    amount_paise: int
    payee_handle: str  # UPI ID or mobile number the money went to
    payee_name: str  # name the UPI network returned for that handle
    note: str = ""


@dataclass(frozen=True)
class Payee:
    handle: str
    name: str
    label: str = ""  # the user's own label, e.g. "Landlord"


class PartnerAdapter(Protocol):
    def recent_payments(self, user: str, since: datetime) -> list[PaymentRecord]: ...

    def saved_payees(self, user: str) -> list[Payee]: ...

    def send_collect_request(
        self, user: str, case_id: str, payee_handle: str, amount_paise: int, note: str, key: str
    ) -> str:
        """Ask the recipient to send the money back (a UPI collect request). Returns its ID."""
        ...

    def remind_collect_request(self, request_id: str, key: str) -> None: ...

    def collect_request_status(self, request_id: str) -> str:
        """'pending' | 'paid' | 'declined' | 'expired'"""
        ...

    def raise_dispute(self, user: str, case_id: str, txn_id: str, amount_paise: int, reason: str, key: str) -> str:
        """File a UPI dispute through the partner's bank. Returns the dispute reference."""
        ...

    def withdraw_dispute(self, dispute_ref: str, reason: str, key: str) -> None: ...

    def escalate(self, user: str, case_id: str, dispute_ref: str | None, letter: str, key: str) -> str:
        """Send the escalation to the recipient's bank through the partner's channel."""
        ...

    def notify_user(self, user: str, case_id: str, title: str, body: str, key: str) -> None:
        """Push a notification to the user inside the partner's app."""
        ...
