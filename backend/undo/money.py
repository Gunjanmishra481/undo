"""Money and handle helpers. Amounts are always integer paise."""
from __future__ import annotations

import re


def rupees(paise: int) -> str:
    """Format paise as Indian rupees with lakh/crore grouping: 500000 -> '₹5,000'."""
    whole, frac = divmod(abs(paise), 100)
    digits = str(whole)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join(groups + [tail])
    sign = "-" if paise < 0 else ""
    return f"{sign}₹{digits}" + (f".{frac:02d}" if frac else "")


def mask_handle(handle: str) -> str:
    """Hide the middle of a mobile number or UPI ID, keeping its length so positions still line up.

    '9876544512' -> '98xxxx4512'; 'ramesh.k@okicici' -> 'raxxxx.k@okicici'
    """
    local, at, psp = handle.partition("@")
    n = len(local)
    if n <= 4:
        return handle
    tail = 4 if local.isdigit() and n >= 8 else 2  # mobile numbers show the last four, like bank apps
    return local[:2] + "x" * (n - 2 - tail) + local[n - tail:] + at + psp


_AMOUNT = re.compile(
    r"(?:₹|rs\.?|inr|rupees?)\s*([\d,]+(?:\.\d{1,2})?)|([\d,]+(?:\.\d{1,2})?)\s*(?:rs\.?|rupees?|/-)",
    re.IGNORECASE,
)
_BARE_NUMBER = re.compile(r"\b(\d{1,3}(?:,\d{2,3})+|\d{2,7})(?:\.\d{1,2})?\b")


def parse_amount_paise(text: str) -> int | None:
    """Find an amount in free text: '₹5,000', 'Rs 5000', '5000 rupees', or a bare '5000'."""
    m = _AMOUNT.search(text)
    if m:
        raw = m.group(1) or m.group(2)
    else:
        bare = [b for b in _BARE_NUMBER.findall(text) if len(re.sub(r"\D", "", b)) < 8]
        raw = bare[0] if bare else None
    if not raw:
        return None
    value = float(raw.replace(",", ""))
    return int(round(value * 100)) if value > 0 else None
