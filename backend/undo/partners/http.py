"""Partner adapter over HTTP: calls the endpoints a partner implements (docs/partner-api.md).

Every request is signed (X-Undo-Timestamp, X-Undo-Signature = HMAC-SHA256 of
"<timestamp>.<body>") and carries an Idempotency-Key.
"""
from __future__ import annotations

import json
from datetime import datetime
from urllib.parse import quote

import httpx

from ..security import signed_headers
from .base import PartnerError, Payee, PaymentRecord


class HttpPartnerAdapter:
    def __init__(self, base_url: str, secret: str, client: httpx.Client | None = None, timeout: float = 10) -> None:
        self.base = base_url.rstrip("/") + "/undo/v1"
        self.secret = secret
        self.http = client or httpx.Client(timeout=timeout)

    def _call(self, method: str, path: str, body: dict | None = None, key: str | None = None) -> dict:
        raw = b"" if body is None else json.dumps(body, separators=(",", ":")).encode()
        headers = {"Content-Type": "application/json", **signed_headers(self.secret, raw)}
        if key:
            headers["Idempotency-Key"] = key
        try:
            resp = self.http.request(method, self.base + path, content=raw or None, headers=headers)
        except httpx.HTTPError as e:
            raise PartnerError(f"{method} {path}: {e}") from e
        if resp.status_code >= 400:
            raise PartnerError(f"{method} {path}: HTTP {resp.status_code} {resp.text[:200]}")
        return resp.json() if resp.content else {}

    @staticmethod
    def _u(user: str) -> str:
        return quote(user, safe="")

    def recent_payments(self, user: str, since: datetime) -> list[PaymentRecord]:
        data = self._call("GET", f"/users/{self._u(user)}/payments?since={quote(since.isoformat())}")
        return [
            PaymentRecord(
                txn_id=p["txn_id"],
                paid_at=datetime.fromisoformat(p["paid_at"]),
                amount_paise=int(p["amount_paise"]),
                payee_handle=p["payee_handle"],
                payee_name=p.get("payee_name", ""),
                note=p.get("note", ""),
            )
            for p in data.get("payments", [])
        ]

    def saved_payees(self, user: str) -> list[Payee]:
        data = self._call("GET", f"/users/{self._u(user)}/payees")
        return [Payee(p["handle"], p.get("name", ""), p.get("label", "")) for p in data.get("payees", [])]

    def send_collect_request(self, user, case_id, payee_handle, amount_paise, note, key) -> str:
        data = self._call(
            "POST", "/collect-requests",
            {"user": user, "case_id": case_id, "payee_handle": payee_handle, "amount_paise": amount_paise, "note": note},
            key,
        )
        return data["request_id"]

    def remind_collect_request(self, request_id, key) -> None:
        self._call("POST", f"/collect-requests/{quote(request_id, safe='')}/remind", {}, key)

    def collect_request_status(self, request_id) -> str:
        return self._call("GET", f"/collect-requests/{quote(request_id, safe='')}")["status"]

    def raise_dispute(self, user, case_id, txn_id, amount_paise, reason, key) -> str:
        data = self._call(
            "POST", "/disputes",
            {"user": user, "case_id": case_id, "txn_id": txn_id, "amount_paise": amount_paise, "reason": reason},
            key,
        )
        return data["dispute_ref"]

    def withdraw_dispute(self, dispute_ref, reason, key) -> None:
        self._call("POST", f"/disputes/{quote(dispute_ref, safe='')}/withdraw", {"reason": reason}, key)

    def escalate(self, user, case_id, dispute_ref, letter, key) -> str:
        data = self._call(
            "POST", "/escalations",
            {"user": user, "case_id": case_id, "dispute_ref": dispute_ref, "letter": letter},
            key,
        )
        return data["escalation_ref"]

    def notify_user(self, user, case_id, title, body, key) -> None:
        self._call("POST", "/notifications", {"user": user, "case_id": case_id, "title": title, "body": body}, key)
