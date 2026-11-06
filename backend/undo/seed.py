"""Synthetic demo data: Priya meant to pay her landlord ₹5,000 and swapped two digits."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .db import Database

CONTACTS = [
    ("c_landlord", "Ramesh Kumar", "Landlord", "9876544521"),
    ("c_amma", "Amma", "Family", "9840011122"),
    ("c_milk", "Suresh", "Milk delivery", "9123456780"),
    ("c_friend", "Divya", "Friend", "9952277341"),
]

# (id, minutes ago, amount in rupees, payee phone, payee name as UPI shows it, note)
PAYMENTS = [
    ("p_rent_sep", 60 * 24 * 36, 5000, "9876544521", "RAMESH KUMAR", "Rent September"),
    ("p_milk_1", 60 * 24 * 30, 840, "9123456780", "SURESH M", "Milk"),
    ("p_rent_oct", 60 * 24 * 6, 5000, "9876544521", "RAMESH KUMAR", "Rent October"),
    ("p_milk_2", 60 * 24 * 3, 840, "9123456780", "SURESH M", "Milk"),
    ("p_amma", 60 * 24 * 2, 1200, "9840011122", "LAKSHMI R", ""),
    ("p_cafe", 60 * 26, 350, "9000012345", "BEAN THERE CAFE", "Coffee"),
    ("p_friend", 60 * 5, 600, "9952277341", "DIVYA S", "Movie tickets"),
    # The mistake: two digits swapped at the end of the landlord's number.
    ("p_wrong", 12, 5000, "9876544512", "KARTHIK S", "Rent November"),
]


def seed(db: Database, now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    with db.tx() as c:
        c.executemany(
            "INSERT OR IGNORE INTO contacts (id, name, relation, phone) VALUES (?,?,?,?)", CONTACTS
        )
        c.executemany(
            "INSERT OR IGNORE INTO payments (id, created_at, amount_paise, payee_phone, payee_name, note)"
            " VALUES (?,?,?,?,?,?)",
            [
                (
                    pid,
                    (now - timedelta(minutes=mins)).isoformat(timespec="seconds"),
                    rs * 100,
                    phone,
                    name,
                    note,
                )
                for pid, mins, rs, phone, name, note in PAYMENTS
            ],
        )
