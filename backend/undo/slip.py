"""Find the wrong payment with plain code, never with the model.

A payment looks like a slip when it went to a first-time payee whose handle (mobile
number or UPI ID) is one edit away from a saved payee: one character changed, or two
neighbouring characters swapped, with the same bank part (@okaxis, @ptyes, ...).
"""
from __future__ import annotations

from dataclasses import dataclass

from .partners.base import Payee, PaymentRecord

MIN_LOCAL_LEN = 6  # shorter handles are too easy to match by accident


@dataclass(frozen=True)
class Slip:
    payment: PaymentRecord
    payee: Payee
    kind: str  # "one_char" | "swap"
    positions: tuple[int, ...]  # positions in the handle that differ
    score: int


def split_handle(handle: str) -> tuple[str, str]:
    h = handle.strip().lower()
    local, _, psp = h.partition("@")
    return local, psp


def is_mobile(handle: str) -> bool:
    local, psp = split_handle(handle)
    return not psp and local.isdigit()


def one_edit_apart(a: str, b: str) -> tuple[str, tuple[int, ...]] | None:
    """('one_char'|'swap', positions) when a and b differ by exactly one such edit."""
    if len(a) != len(b) or a == b:
        return None
    diff = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    if len(diff) == 1:
        return "one_char", (diff[0],)
    if len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]:
        return "swap", (diff[0], diff[1])
    return None


def compare_handles(paid: str, saved: str) -> tuple[str, tuple[int, ...]] | None:
    (lp, pp), (ls, ps) = split_handle(paid), split_handle(saved)
    if pp != ps or len(lp) < MIN_LOCAL_LEN:
        return None
    return one_edit_apart(lp, ls)  # positions are inside the local part, which starts the handle


def find_slips(payments: list[PaymentRecord], payees: list[Payee], amount_paise: int | None) -> list[Slip]:
    saved = {split_handle(p.handle) for p in payees}
    times_paid: dict[tuple[str, str], int] = {}
    for p in payments:
        k = split_handle(p.payee_handle)
        times_paid[k] = times_paid.get(k, 0) + 1

    slips: list[Slip] = []
    for p in payments:
        key = split_handle(p.payee_handle)
        if key in saved or times_paid[key] > 1:
            continue  # a known or regular payee, not a slip
        for payee in payees:
            hit = compare_handles(p.payee_handle, payee.handle)
            if not hit:
                continue
            kind, positions = hit
            score = 1
            if amount_paise and p.amount_paise == amount_paise:
                score += 2
            if any(q.payee_handle == payee.handle and q.amount_paise == p.amount_paise for q in payments):
                score += 1  # the user usually pays this payee this amount
            slips.append(Slip(p, payee, kind, positions, score))

    slips.sort(key=lambda s: (s.score, s.payment.paid_at), reverse=True)
    return slips
