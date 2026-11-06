"""Find the wrong payment with plain code, never with the model.

A payment looks like a slip when it went to a first-time payee whose number is one
edit away (one digit changed, or two neighbouring digits swapped) from a saved contact.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .db import Database


@dataclass
class Slip:
    payment: dict
    contact: dict
    kind: str  # "one_digit" or "swap"
    positions: list[int]  # 0-based digit positions that differ
    score: int

    def facts(self) -> dict:
        return {
            "payment_id": self.payment["id"],
            "amount_paise": self.payment["amount_paise"],
            "paid_at": self.payment["created_at"],
            "wrong_phone": self.payment["payee_phone"],
            "wrong_name": self.payment["payee_name"],
            "intended_name": self.contact["name"],
            "intended_relation": self.contact["relation"],
            "intended_phone": self.contact["phone"],
            "slip_kind": self.kind,
            "positions": self.positions,
        }


def one_edit_apart(a: str, b: str) -> tuple[str, list[int]] | None:
    """Return ('one_digit'|'swap', positions) when a and b differ by exactly one edit."""
    if len(a) != len(b) or a == b:
        return None
    diff = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    if len(diff) == 1:
        return "one_digit", diff
    if len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]:
        return "swap", diff
    return None


def find_slips(
    db: Database,
    amount_paise: int | None = None,
    within_days: int = 3,
    now: datetime | None = None,
) -> list[Slip]:
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=within_days)).isoformat(timespec="seconds")
    contacts = db.all("SELECT * FROM contacts")
    known = {c["phone"] for c in contacts}
    recent = db.all(
        "SELECT * FROM payments WHERE created_at >= ? ORDER BY created_at DESC", since
    )

    slips: list[Slip] = []
    for p in recent:
        if p["payee_phone"] in known:
            continue
        paid_before = db.one(
            "SELECT 1 FROM payments WHERE payee_phone = ? AND created_at < ?",
            p["payee_phone"],
            p["created_at"],
        )
        if paid_before:
            continue  # a regular payee, not a slip
        for c in contacts:
            hit = one_edit_apart(p["payee_phone"], c["phone"])
            if not hit:
                continue
            kind, positions = hit
            score = 1
            if amount_paise and p["amount_paise"] == amount_paise:
                score += 2
            usual = db.one(
                "SELECT 1 FROM payments WHERE payee_phone = ? AND amount_paise = ?",
                c["phone"],
                p["amount_paise"],
            )
            if usual:
                score += 1  # the user usually pays this contact this amount
            slips.append(Slip(p, c, kind, positions, score))

    slips.sort(key=lambda s: (s.score, s.payment["created_at"]), reverse=True)
    return slips
