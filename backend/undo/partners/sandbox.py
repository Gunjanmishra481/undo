"""A simulated payment app (the "sandbox partner").

It holds synthetic users, payees and payments, accepts collect requests and disputes,
and lets a demo or test play the recipient (pay, decline). It is exposed two ways:
  * SandboxBank: called in-process by Undo when a partner's adapter is "sandbox";
  * sandbox_partner_router(): the same bank behind the HTTP contract, so the HTTP
    adapter can be tested end to end exactly as a real partner would be called.
Never enable in production.
"""
from __future__ import annotations

import json
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable

from fastapi import APIRouter, Header, HTTPException, Request

from ..security import verify_signature
from .base import PartnerError, Payee, PaymentRecord

# A template every sandbox user gets on first use. Times are relative to that moment.
# (minutes ago, rupees, payee handle, payee name, note)
TEMPLATE_PAYEES = [
    Payee("9876544521", "RAMESH KUMAR", "Landlord"),
    Payee("amma.lakshmi@okaxis", "LAKSHMI R", "Amma"),
    Payee("9123456780", "SURESH M", "Milk delivery"),
    Payee("divya.s@ptyes", "DIVYA S", "Divya"),
]
TEMPLATE_PAYMENTS = [
    (60 * 24 * 36, 5000, "9876544521", "RAMESH KUMAR", "Rent September"),
    (60 * 24 * 30, 840, "9123456780", "SURESH M", "Milk"),
    (60 * 24 * 6, 5000, "9876544521", "RAMESH KUMAR", "Rent October"),
    (60 * 24 * 3, 840, "9123456780", "SURESH M", "Milk"),
    (60 * 24 * 2, 1200, "amma.lakshmi@okaxis", "LAKSHMI R", ""),
    (60 * 26, 350, "beanthere@paytm", "BEAN THERE CAFE", "Coffee"),
    (60 * 5, 600, "divya.s@ptyes", "DIVYA S", "Movie tickets"),
    (12, 5000, "9876544512", "KARTHIK S", "Rent November"),  # the slip: last two digits swapped
]


@dataclass
class CollectRequest:
    id: str
    user: str
    case_id: str
    payee_handle: str
    amount_paise: int
    note: str
    status: str = "pending"
    reminders: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


# Callback the bank uses to tell Undo something happened: (event_type, data)
EventSink = Callable[[str, str, dict], None]


class SandboxBank:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.payees: dict[str, list[Payee]] = {}
        self.payments: dict[str, list[PaymentRecord]] = {}
        self.collects: dict[str, CollectRequest] = {}
        self.disputes: dict[str, dict] = {}
        self.escalations: dict[str, dict] = {}
        self.notifications: dict[str, list[dict]] = {}
        self._idem: dict[str, object] = {}
        self.event_sink: EventSink | None = None

    # ----- data -----

    def _ensure_user(self, user: str) -> None:
        if user in self.payees:
            return
        now = datetime.now(timezone.utc)
        self.payees[user] = list(TEMPLATE_PAYEES)
        self.payments[user] = [
            PaymentRecord(
                txn_id=f"T{secrets.token_hex(6).upper()}",
                paid_at=now - timedelta(minutes=mins),
                amount_paise=rs * 100,
                payee_handle=handle,
                payee_name=name,
                note=note,
            )
            for mins, rs, handle, name, note in TEMPLATE_PAYMENTS
        ]

    def reset_user(self, user: str) -> None:
        with self._lock:
            for store in (self.payees, self.payments, self.notifications):
                store.pop(user, None)
            self._ensure_user(user)

    def _once(self, key: str, fn):
        """Idempotency: the same key returns the first result instead of acting again."""
        with self._lock:
            if key in self._idem:
                return self._idem[key]
            result = fn()
            self._idem[key] = result
            return result

    # ----- the PartnerAdapter contract -----

    def recent_payments(self, user: str, since: datetime) -> list[PaymentRecord]:
        with self._lock:
            self._ensure_user(user)
            return sorted(
                (p for p in self.payments[user] if p.paid_at >= since), key=lambda p: p.paid_at, reverse=True
            )

    def saved_payees(self, user: str) -> list[Payee]:
        with self._lock:
            self._ensure_user(user)
            return list(self.payees[user])

    def send_collect_request(self, user, case_id, payee_handle, amount_paise, note, key) -> str:
        def act():
            cr = CollectRequest("CR" + secrets.token_hex(5).upper(), user, case_id, payee_handle, amount_paise, note)
            self.collects[cr.id] = cr
            return cr.id

        return self._once(key, act)

    def remind_collect_request(self, request_id, key) -> None:
        def act():
            cr = self._get_collect(request_id)
            cr.reminders += 1

        self._once(key, act)

    def collect_request_status(self, request_id) -> str:
        return self._get_collect(request_id).status

    def raise_dispute(self, user, case_id, txn_id, amount_paise, reason, key) -> str:
        def act():
            ref = "UDIR" + secrets.token_hex(4).upper()
            self.disputes[ref] = {"user": user, "case_id": case_id, "txn_id": txn_id, "status": "open"}
            return ref

        return self._once(key, act)

    def withdraw_dispute(self, dispute_ref, reason, key) -> None:
        def act():
            if dispute_ref in self.disputes:
                self.disputes[dispute_ref]["status"] = f"withdrawn: {reason}"

        self._once(key, act)

    def escalate(self, user, case_id, dispute_ref, letter, key) -> str:
        def act():
            ref = "ESC" + secrets.token_hex(4).upper()
            self.escalations[ref] = {"user": user, "case_id": case_id, "dispute_ref": dispute_ref, "letter": letter}
            return ref

        return self._once(key, act)

    def notify_user(self, user, case_id, title, body, key) -> None:
        def act():
            self.notifications.setdefault(user, []).append(
                {"case_id": case_id, "title": title, "body": body, "at": datetime.now(timezone.utc).isoformat()}
            )

        self._once(key, act)

    # ----- playing the recipient's bank -----

    def escalation_respond(self, ref: str, outcome: str) -> dict:
        """outcome: 'refused' (couldn't recover) or 'reversed' (money sent back)."""
        with self._lock:
            esc = self.escalations.get(ref)
            if not esc:
                raise PartnerError(f"No escalation {ref}")
            if esc.get("status"):
                return {"escalation_ref": ref, **esc}
            esc["status"] = outcome
        if self.event_sink:
            self.event_sink("evt_" + secrets.token_hex(8), "escalation.updated",
                            {"escalation_ref": ref, "status": outcome, "case_id": esc["case_id"],
                             "reason": "Beneficiary did not consent to the reversal" if outcome == "refused" else ""})
        return {"escalation_ref": ref, **esc}

    # ----- playing the recipient -----

    def _get_collect(self, request_id: str) -> CollectRequest:
        cr = self.collects.get(request_id)
        if not cr:
            raise PartnerError(f"No collect request {request_id}")
        return cr

    def recipient_view(self, request_id: str) -> dict:
        cr = self._get_collect(request_id)
        return {
            "request_id": cr.id,
            "amount_paise": cr.amount_paise,
            "note": cr.note,
            "status": cr.status,
            "reminders": cr.reminders,
            "requested_at": cr.created_at.isoformat(),
        }

    def recipient_respond(self, request_id: str, pay: bool) -> dict:
        with self._lock:
            cr = self._get_collect(request_id)
            if cr.status != "pending":
                return self.recipient_view(request_id)
            cr.status = "paid" if pay else "declined"
        if self.event_sink:
            event = "collect_request.paid" if pay else "collect_request.declined"
            self.event_sink("evt_" + secrets.token_hex(8), event, {"request_id": request_id, "case_id": cr.case_id})
        return self.recipient_view(request_id)


def sandbox_partner_router(bank: SandboxBank, secret: str) -> APIRouter:
    """The sandbox bank behind the partner HTTP contract (what a real partner implements)."""
    r = APIRouter(prefix="/undo/v1")

    async def check(request: Request, ts: str | None, sig: str | None) -> dict:
        body = await request.body()
        if not verify_signature(secret, ts, sig, body):
            raise HTTPException(401, "Bad signature")
        return json.loads(body) if body else {}

    def wrap(fn):
        try:
            return fn()
        except PartnerError as e:
            raise HTTPException(404, str(e))

    @r.get("/users/{user}/payments")
    async def payments(user: str, since: str, request: Request,
                       x_undo_timestamp: str | None = Header(None), x_undo_signature: str | None = Header(None)):
        await check(request, x_undo_timestamp, x_undo_signature)
        rows = bank.recent_payments(user, datetime.fromisoformat(since))
        return {"payments": [
            {"txn_id": p.txn_id, "paid_at": p.paid_at.isoformat(), "amount_paise": p.amount_paise,
             "payee_handle": p.payee_handle, "payee_name": p.payee_name, "note": p.note} for p in rows
        ]}

    @r.get("/users/{user}/payees")
    async def payees(user: str, request: Request,
                     x_undo_timestamp: str | None = Header(None), x_undo_signature: str | None = Header(None)):
        await check(request, x_undo_timestamp, x_undo_signature)
        return {"payees": [{"handle": p.handle, "name": p.name, "label": p.label} for p in bank.saved_payees(user)]}

    @r.post("/collect-requests")
    async def collect(request: Request, idempotency_key: str = Header(...),
                      x_undo_timestamp: str | None = Header(None), x_undo_signature: str | None = Header(None)):
        b = await check(request, x_undo_timestamp, x_undo_signature)
        rid = bank.send_collect_request(b["user"], b["case_id"], b["payee_handle"], b["amount_paise"], b["note"], idempotency_key)
        return {"request_id": rid, "status": "pending"}

    @r.post("/collect-requests/{rid}/remind")
    async def remind(rid: str, request: Request, idempotency_key: str = Header(...),
                     x_undo_timestamp: str | None = Header(None), x_undo_signature: str | None = Header(None)):
        await check(request, x_undo_timestamp, x_undo_signature)
        wrap(lambda: bank.remind_collect_request(rid, idempotency_key))
        return {}

    @r.get("/collect-requests/{rid}")
    async def collect_status(rid: str, request: Request,
                             x_undo_timestamp: str | None = Header(None), x_undo_signature: str | None = Header(None)):
        await check(request, x_undo_timestamp, x_undo_signature)
        return {"status": wrap(lambda: bank.collect_request_status(rid))}

    @r.post("/disputes")
    async def dispute(request: Request, idempotency_key: str = Header(...),
                      x_undo_timestamp: str | None = Header(None), x_undo_signature: str | None = Header(None)):
        b = await check(request, x_undo_timestamp, x_undo_signature)
        ref = bank.raise_dispute(b["user"], b["case_id"], b["txn_id"], b["amount_paise"], b["reason"], idempotency_key)
        return {"dispute_ref": ref}

    @r.post("/disputes/{ref}/withdraw")
    async def withdraw(ref: str, request: Request, idempotency_key: str = Header(...),
                       x_undo_timestamp: str | None = Header(None), x_undo_signature: str | None = Header(None)):
        b = await check(request, x_undo_timestamp, x_undo_signature)
        bank.withdraw_dispute(ref, b.get("reason", ""), idempotency_key)
        return {}

    @r.post("/escalations")
    async def escalation(request: Request, idempotency_key: str = Header(...),
                         x_undo_timestamp: str | None = Header(None), x_undo_signature: str | None = Header(None)):
        b = await check(request, x_undo_timestamp, x_undo_signature)
        ref = bank.escalate(b["user"], b["case_id"], b.get("dispute_ref"), b["letter"], idempotency_key)
        return {"escalation_ref": ref}

    @r.post("/notifications")
    async def notify(request: Request, idempotency_key: str = Header(...),
                     x_undo_timestamp: str | None = Header(None), x_undo_signature: str | None = Header(None)):
        b = await check(request, x_undo_timestamp, x_undo_signature)
        bank.notify_user(b["user"], b["case_id"], b["title"], b["body"], idempotency_key)
        return {}

    return r
