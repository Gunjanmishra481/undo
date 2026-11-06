"""UPI dispute filing. A stub for the hackathon: real filing goes through the payment
app's bank (the PSP) and NPCI's dispute system, which a hackathon team cannot call."""
from __future__ import annotations

import secrets


class StubDisputes:
    name = "stub"

    def __init__(self) -> None:
        self._status: dict[str, str] = {}

    def file(self, case_id: str, payment_id: str, amount_paise: int) -> str:
        ref = "UDIR-" + secrets.token_hex(3).upper()
        self._status[ref] = "open: awaiting beneficiary bank"
        return ref

    def status(self, ref: str) -> str:
        return self._status.get(ref, "unknown")

    def close(self, ref: str, reason: str) -> None:
        if ref in self._status:
            self._status[ref] = f"closed: {reason}"
