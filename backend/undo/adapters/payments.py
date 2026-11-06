"""Return requests as payment links.

The recipient gets a fixed-amount link and pays the money back through it.
  * StubPayments: in-memory, for offline demos and tests.
  * PaytmPayments: Paytm Payment Gateway sandbox (Create Link + Fetch Transaction APIs).
"""
from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass

import httpx

from ..config import settings


@dataclass
class ReturnLink:
    link_id: str
    url: str


class StubPayments:
    name = "stub"

    def __init__(self) -> None:
        self._paid: set[str] = set()

    def create_return_link(self, case_id: str, amount_paise: int, recipient_url: str) -> ReturnLink:
        link_id = "LL_STUB_" + secrets.token_hex(4).upper()
        return ReturnLink(link_id=link_id, url=recipient_url)

    def mark_paid(self, link_id: str) -> None:
        """Only the stub can do this: stands in for the recipient paying the link."""
        self._paid.add(link_id)

    def is_paid(self, link_id: str) -> bool:
        return link_id in self._paid


class PaytmPayments:
    """Paytm Payment Gateway staging. Docs: paytmpayments.com/docs/api/create-link-api."""

    name = "paytm"

    def __init__(self) -> None:
        if not (settings.paytm_mid and settings.paytm_merchant_key):
            raise RuntimeError("Set PAYTM_MID and PAYTM_MERCHANT_KEY to use UNDO_PAYMENTS=paytm")
        import paytmchecksum  # needs pycryptodome

        self._checksum = paytmchecksum
        self._http = httpx.Client(base_url=settings.paytm_base_url, timeout=15)

    def _post(self, path: str, body: dict) -> dict:
        body_json = json.dumps(body, separators=(",", ":"))
        signature = self._checksum.generateSignature(body_json, settings.paytm_merchant_key)
        payload = (
            '{"head":' + json.dumps({"tokenType": "AES", "signature": signature, "timestamp": str(int(time.time()))})
            + ',"body":' + body_json + "}"
        )
        resp = self._http.post(path, content=payload, headers={"Content-Type": "application/json"})
        resp.raise_for_status()
        data = resp.json()
        result = data.get("body", {}).get("resultInfo", {})
        if result.get("resultStatus") not in ("SUCCESS", "S"):
            raise RuntimeError(f"Paytm {path} failed: {result}")
        return data["body"]

    def create_return_link(self, case_id: str, amount_paise: int, recipient_url: str) -> ReturnLink:
        body = {
            "mid": settings.paytm_mid,
            "linkType": "FIXED",
            "linkName": "Undo return",
            "linkDescription": "Return money sent by mistake",
            "amount": f"{amount_paise / 100:.2f}",
            "partialPayment": False,
            "bindLinkIdMobile": False,
            "merchantRequestId": case_id,
        }
        out = self._post("/link/create", body)
        return ReturnLink(link_id=str(out["linkId"]), url=out["shortUrl"])

    def is_paid(self, link_id: str) -> bool:
        out = self._post(
            "/link/fetchTransaction",
            {"mid": settings.paytm_mid, "linkId": int(link_id), "fetchAllTxns": True},
        )
        # Paytm's docs do not list orderStatus values; confirm "SUCCESS" in the sandbox.
        return any(str(o.get("orderStatus", "")).upper() in ("SUCCESS", "TXN_SUCCESS") for o in out.get("orders", []))

    def mark_paid(self, link_id: str) -> None:
        raise RuntimeError("With Paytm, the recipient pays through the real sandbox link")


def make_payments():
    return PaytmPayments() if settings.payments == "paytm" else StubPayments()
