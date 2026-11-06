import os
import sqlite3
import time

import pytest

os.environ["UNDO_NO_APP"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from undo.adapters.disputes import StubDisputes  # noqa: E402
from undo.adapters.payments import StubPayments  # noqa: E402
from undo.api import create_app  # noqa: E402
from undo.db import Database  # noqa: E402
from undo.engine import Engine, NotAllowed  # noqa: E402
from undo.llm import OfflineLLM  # noqa: E402
from undo.money import mask_phone, parse_amount_paise, rupees  # noqa: E402
from undo.orchestrator import LocalOrchestrator  # noqa: E402
from undo.seed import seed  # noqa: E402
from undo.slip_finder import find_slips, one_edit_apart  # noqa: E402


def make_engine(tmp_path, followup_seconds=60):
    db = Database(str(tmp_path / "t.db"))
    seed(db)
    engine = Engine(db, OfflineLLM(), StubPayments(), StubDisputes(), "http://test")
    engine.orchestrator = LocalOrchestrator(engine, followup_seconds)
    return engine


# ---------- helpers ----------

def test_money_formatting():
    assert rupees(500000) == "₹5,000"
    assert rupees(12345678900) == "₹12,34,56,789"
    assert rupees(35050) == "₹350.50"
    assert mask_phone("9876544512") == "98xxxx4512"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("I sent ₹5,000 to the wrong number", 500000),
        ("sent rs 5000 by mistake", 500000),
        ("5000 rupees went to wrong person", 500000),
        ("I paid 1200 to the wrong guy", 120000),
        ("wrong number help", None),
    ],
)
def test_parse_amount(text, expected):
    assert parse_amount_paise(text) == expected


def test_one_edit_apart():
    assert one_edit_apart("9876544512", "9876544521") == ("swap", [8, 9])
    assert one_edit_apart("9876544527", "9876544521") == ("one_digit", [9])
    assert one_edit_apart("9876544521", "9876544521") is None
    assert one_edit_apart("1111111111", "9876544521") is None


# ---------- slip finder ----------

def test_finds_the_wrong_payment(tmp_path):
    engine = make_engine(tmp_path)
    slips = find_slips(engine.db, amount_paise=500000)
    assert slips, "expected a slip"
    best = slips[0]
    assert best.payment["id"] == "p_wrong"
    assert best.contact["id"] == "c_landlord"
    assert best.kind == "swap"
    # the café is a first-time payee too, but not one edit from any contact
    assert all(s.payment["id"] != "p_cafe" for s in slips)


# ---------- audit log ----------

def test_audit_log_is_append_only(tmp_path):
    engine = make_engine(tmp_path)
    engine.db.audit("UD-1", "system", "test", "hello")
    with pytest.raises(sqlite3.IntegrityError):
        with engine.db.tx() as c:
            c.execute("UPDATE audit_events SET summary='changed'")
    with pytest.raises(sqlite3.IntegrityError):
        with engine.db.tx() as c:
            c.execute("DELETE FROM audit_events")


# ---------- the whole case ----------

def test_full_case_happy_path(tmp_path):
    engine = make_engine(tmp_path)
    out = engine.open_case("I sent ₹5,000 to the wrong number")
    case = out["case"]
    assert case["state"] == "awaiting_approval"
    assert case["amount"] == "₹5,000"
    assert case["wrong_number"] == "98xxxx4512"
    assert "swapped" in out["reply"]
    assert not any(ch.isdigit() for ch in "".join(case["proposals"][0]["kind"]))

    # nothing has been sent yet
    assert case["return_link_url"] is None
    recover = case["proposals"][0]
    case = engine.approve(recover["id"])
    assert case["state"] == "return_requested"
    assert case["dispute_ref"].startswith("UDIR-")

    # recipient returns the money
    token = case["recipient_url"].rsplit("/", 1)[1]
    r = engine.recipient_return(token)
    assert r["returned"] is True
    case = engine.view(case["id"])
    assert case["state"] == "resolved"
    kinds = [e["kind"] for e in case["events"]]
    assert kinds == [
        "case_opened", "payment_matched", "proposed", "approved",
        "return_requested", "dispute_filed", "money_returned",
    ]


def test_followup_drafts_escalation_and_needs_approval(tmp_path):
    engine = make_engine(tmp_path)
    case = engine.open_case("sent 5000 to the wrong number")["case"]
    case = engine.approve(case["proposals"][0]["id"])
    case = engine.orchestrator.skip_timer(case["id"])
    assert case["state"] == "awaiting_escalation_approval"
    assert case["followups"] == 1
    esc = [p for p in case["proposals"] if p["kind"] == "escalate"][0]
    assert esc["status"] == "pending"
    assert "UDIR-" in esc["body"]
    case = engine.approve(esc["id"])
    assert case["state"] == "escalated"


def test_nothing_runs_without_approval(tmp_path):
    engine = make_engine(tmp_path)
    case = engine.open_case("I sent ₹5,000 to the wrong number")["case"]
    with pytest.raises(NotAllowed):
        engine.execute(case["id"], "recover")
    token = case["recipient_url"].rsplit("/", 1)[1]
    with pytest.raises(NotAllowed):
        engine.recipient_return(token)  # no return requested yet


def test_decline_cancels(tmp_path):
    engine = make_engine(tmp_path)
    case = engine.open_case("I sent ₹5,000 to the wrong number")["case"]
    case = engine.reject(case["proposals"][0]["id"])
    assert case["state"] == "cancelled"
    with pytest.raises(NotAllowed):
        engine.approve(case["proposals"][0]["id"])


def test_real_timer_fires(tmp_path):
    engine = make_engine(tmp_path, followup_seconds=1)
    case = engine.open_case("I sent ₹5,000 to the wrong number")["case"]
    engine.approve(case["proposals"][0]["id"])
    time.sleep(1.6)
    assert engine.view(case["id"])["state"] == "awaiting_escalation_approval"


def test_no_slip_reply(tmp_path):
    engine = make_engine(tmp_path)
    out = engine.open_case("hello there")
    assert out["case"] is None and "wrong number" in out["reply"]


# ---------- HTTP API ----------

def test_api_end_to_end(tmp_path):
    engine = make_engine(tmp_path)
    client = TestClient(create_app(engine))
    assert client.get("/api/health").json()["ok"]
    assert len(client.get("/api/payments").json()) == 8
    case = client.post("/api/cases", json={"message": "I sent ₹5,000 to the wrong number"}).json()["case"]
    pid = case["proposals"][0]["id"]
    assert client.post(f"/api/proposals/{pid}/approve").json()["state"] == "return_requested"
    assert client.post(f"/api/proposals/{pid}/approve").status_code == 409  # can't approve twice
    token = case["recipient_url"].rsplit("/", 1)[1]
    assert client.get(f"/api/recipient/{token}").json()["requested"] is True
    assert client.post(f"/api/recipient/{token}/return").json()["returned"] is True
    assert client.get(f"/api/cases/{case['id']}").json()["state"] == "resolved"
    assert client.post("/internal/cases/x/followup").status_code == 401
