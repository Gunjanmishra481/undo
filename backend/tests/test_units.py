import time
from datetime import datetime, timezone

import pytest

from undo import security
from undo.money import mask_handle, parse_amount_paise, rupees
from undo.partners.base import Payee, PaymentRecord
from undo.slip import compare_handles, find_slips, one_edit_apart


def test_rupees():
    assert rupees(500000) == "₹5,000"
    assert rupees(12345678900) == "₹12,34,56,789"
    assert rupees(35050) == "₹350.50"


def test_mask_keeps_length():
    assert mask_handle("9876544512") == "98xxxx4512"
    assert mask_handle("ramesh.k@okicici") == "raxxxx.k@okicici"
    for h in ("9876544512", "divya.s@ptyes", "abc@x"):
        assert len(mask_handle(h)) == len(h)


@pytest.mark.parametrize("text,paise", [
    ("I sent ₹5,000 to the wrong number", 500000),
    ("sent rs 5000 by mistake", 500000),
    ("5000 rupees went to wrong person", 500000),
    ("wrong number help", None),
])
def test_parse_amount(text, paise):
    assert parse_amount_paise(text) == paise


def test_edit_distance_rules():
    assert one_edit_apart("9876544512", "9876544521") == ("swap", (8, 9))
    assert one_edit_apart("9876544527", "9876544521") == ("one_char", (9,))
    assert one_edit_apart("1111111111", "9876544521") is None
    assert compare_handles("divya.z@ptyes", "divya.s@ptyes") == ("one_char", (6,))
    assert compare_handles("divya.s@okaxis", "divya.s@ptyes") is None  # different bank part
    assert compare_handles("abc@x", "abd@x") is None  # too short to trust


def test_find_slips_skips_known_and_regular_payees():
    now = datetime.now(timezone.utc)
    payees = [Payee("9876544521", "RAMESH", "Landlord")]
    pays = [
        PaymentRecord("t1", now, 500000, "9876544512", "KARTHIK S"),
        PaymentRecord("t2", now, 500000, "9876544521", "RAMESH"),
        PaymentRecord("t3", now, 30000, "9876544527", "X"),  # regular payee below: paid twice
        PaymentRecord("t4", now, 30000, "9876544527", "X"),
    ]
    slips = find_slips(pays, payees, 500000)
    assert [s.payment.txn_id for s in slips] == ["t1"]
    assert slips[0].kind == "swap"


def test_signatures():
    body = b'{"a":1}'
    h = security.signed_headers("s3cret", body)
    assert security.verify_signature("s3cret", h["X-Undo-Timestamp"], h["X-Undo-Signature"], body)
    assert not security.verify_signature("other", h["X-Undo-Timestamp"], h["X-Undo-Signature"], body)
    assert not security.verify_signature("s3cret", h["X-Undo-Timestamp"], h["X-Undo-Signature"], b"{}")
    old = str(int(time.time()) - 3600)
    assert not security.verify_signature("s3cret", old, security.sign("s3cret", old, body), body)  # replay


SEC = "s" * 40


def test_user_tokens():
    tok = security.issue_user_token("ptn_a", SEC, "u1", ttl=600)
    assert security.verify_user_token(tok, SEC, "ptn_a", 3600) == "u1"
    with pytest.raises(security.TokenError):
        security.verify_user_token(tok, "w" * 40, "ptn_a", 3600)
    with pytest.raises(security.TokenError):
        security.verify_user_token(tok, SEC, "ptn_b", 3600)
    long_tok = security.issue_user_token("ptn_a", SEC, "u1", ttl=86400)
    with pytest.raises(security.TokenError):
        security.verify_user_token(long_tok, SEC, "ptn_a", 3600)


def test_api_keys():
    key, prefix, hashed = security.new_api_key()
    assert security.key_prefix(key) == prefix and security.hash_api_key(key) == hashed


def test_ombudsman_window():
    from datetime import datetime, timezone

    from undo.documents import ombudsman_window
    filed = datetime(2026, 8, 1, tzinfo=timezone.utc)
    opens, last = ombudsman_window(filed, None)  # no reply: 30 days, then 90
    assert opens.date().isoformat() == "2026-08-31" and last.date().isoformat() == "2026-11-29"
    opens, last = ombudsman_window(filed, datetime(2026, 8, 10, tzinfo=timezone.utc))  # early rejection
    assert opens.date().isoformat() == "2026-08-10" and last.date().isoformat() == "2026-11-29"
    opens, last = ombudsman_window(filed, datetime(2026, 9, 20, tzinfo=timezone.utc))  # late reply
    assert last.date().isoformat() == "2026-12-19"
