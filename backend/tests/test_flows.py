"""End-to-end flows through the HTTP API, on SQLite and on Postgres."""
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from undo import app as app_module
from undo import security
from undo.config import Settings
from undo.models import AuditEvent, Partner, Timer, WebhookDelivery, utcnow
from undo.partners.base import PartnerError
from undo.partners.sandbox import sandbox_partner_router

from .conftest import login

MSG = "I sent ₹5,000 to the wrong number"


def open_case(client, h):
    r = client.post("/v1/me/cases", json={"message": MSG}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def proposal(case, kind):
    return next(p for p in case["proposals"] if p["kind"] == kind)


def webhooks(services):
    with services.engine.sessions() as s:
        return [w.event_type for w in s.execute(select(WebhookDelivery).order_by(WebhookDelivery.created_at)).scalars()]


# ---------------- the main story ----------------

def test_happy_path(client, services):
    h = login(client)
    pays = client.get("/v1/me/payments", headers=h).json()
    assert pays[0]["to"] == "Karthik S" and pays[0]["handle"] == "98xxxx4512"

    out = open_case(client, h)
    case = out["case"]
    assert out["outcome"] == "slip"
    assert case["state"] == "awaiting_approval" and case["amount"] == "₹5,000"
    assert case["wrong_handle"] == "98xxxx4512" and case["intended_label"] == "Landlord"
    assert "last two digits look swapped" in out["reply"]
    assert case["collect_request_id"] is None  # nothing sent before approval

    case = client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h).json()
    assert case["state"] == "return_requested"
    assert case["collect_request_id"].startswith("CR") and case["dispute_ref"].startswith("UDIR")
    assert case["next_followup_at"]

    # The recipient pays through the sandbox payment app.
    client.post(f"/sandbox/recipient/{case['collect_request_id']}/pay")
    case = client.get(f"/v1/me/cases/{case['id']}", headers=h).json()
    assert case["state"] == "resolved" and case["closed_reason"] == "money_returned"
    assert case["next_followup_at"] is None
    kinds = [e["kind"] for e in case["events"]]
    assert kinds == ["case_opened", "payment_matched", "proposed", "approved",
                     "return_requested", "dispute_filed", "money_returned"]
    bank = services.bank
    assert bank.disputes[case["dispute_ref"]]["status"].startswith("withdrawn")
    assert [n["title"] for n in bank.notifications["priya"]] == ["Money back"]
    assert webhooks(services) == ["case.opened", "case.updated", "case.resolved"]


def test_followup_and_escalation(client, services):
    h = login(client)
    case = open_case(client, h)["case"]
    case = client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h).json()
    case = client.post(f"/sandbox/cases/{case['id']}/fire-followup").json()
    assert case["state"] == "awaiting_escalation_approval" and case["reminders"] == 1
    esc = proposal(case, "escalate")
    assert esc["status"] == "pending" and case["dispute_ref"] in esc["body"]
    assert services.bank.collects[case["collect_request_id"]].reminders == 1
    assert services.bank.notifications["priya"][-1]["title"] == "Your OK is needed"

    case = client.post(f"/v1/me/proposals/{esc['id']}/approve", headers=h).json()
    assert case["state"] == "escalated" and case["escalation_ref"].startswith("ESC")
    # The money can still come back after escalation.
    client.post(f"/sandbox/recipient/{case['collect_request_id']}/pay")
    assert client.get(f"/v1/me/cases/{case['id']}", headers=h).json()["state"] == "resolved"


def test_decline_by_recipient_offers_escalation_at_once(client):
    h = login(client)
    case = open_case(client, h)["case"]
    case = client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h).json()
    client.post(f"/sandbox/recipient/{case['collect_request_id']}/decline")
    case = client.get(f"/v1/me/cases/{case['id']}", headers=h).json()
    assert case["state"] == "awaiting_escalation_approval"
    assert case["next_followup_at"] is None  # the follow-up timer is no longer needed
    assert "request_declined" in [e["kind"] for e in case["events"]]


def test_user_declines(client):
    h = login(client)
    case = open_case(client, h)["case"]
    pid = proposal(case, "recover")["id"]
    case = client.post(f"/v1/me/proposals/{pid}/reject", headers=h).json()
    assert case["state"] == "cancelled"
    assert client.post(f"/v1/me/proposals/{pid}/approve", headers=h).status_code == 409


def test_double_approve_is_refused(client):
    h = login(client)
    case = open_case(client, h)["case"]
    pid = proposal(case, "recover")["id"]
    assert client.post(f"/v1/me/proposals/{pid}/approve", headers=h).status_code == 200
    assert client.post(f"/v1/me/proposals/{pid}/approve", headers=h).status_code == 409


def test_one_open_case_per_payment(client):
    h = login(client)
    first = open_case(client, h)
    again = client.post("/v1/me/cases", json={"message": MSG}, headers=h).json()
    assert again["outcome"] == "existing" and again["case"]["id"] == first["case"]["id"]


def test_fraud_goes_to_a_human(client, services):
    h = login(client)
    out = client.post("/v1/me/cases", json={"message": "I was scammed, I shared my OTP"}, headers=h).json()
    assert out["case"] is None and out["outcome"] == "fraud" and "1930" in out["reply"]
    assert webhooks(services) == ["user.fraud_reported"]


def test_off_topic(client):
    h = login(client)
    out = client.post("/v1/me/cases", json={"message": "hello there"}, headers=h).json()
    assert out["case"] is None and out["outcome"] == "off_topic"


# ---------------- security and tenancy ----------------

def test_users_cannot_see_each_other(client):
    a, b = login(client, "priya"), login(client, "arjun")
    case = open_case(client, a)["case"]
    assert client.get(f"/v1/me/cases/{case['id']}", headers=b).status_code == 404
    assert client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=b).status_code == 404
    assert client.get("/v1/me/cases", headers=b).json() == []


def test_bad_tokens(client, services):
    assert client.get("/v1/me/cases").status_code == 401
    forged = security.issue_user_token("ptn_sandbox", "n" * 40, "priya")
    assert client.get("/v1/me/cases", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    assert client.get("/v1/me/cases", headers={"Authorization": "Bearer junk"}).status_code == 401


def make_partner(services, **kw) -> tuple[Partner, str]:
    key, prefix, hashed = security.new_api_key()
    p = Partner(id=security.new_id("ptn", 6), name="Acme Pay", api_key_prefix=prefix, api_key_hash=hashed,
                user_token_secret=security.new_secret(), webhook_secret=security.new_secret(),
                adapter_secret=security.new_secret(), **kw)
    with services.engine.sessions.begin() as s:
        s.add(p)
    return p, key


def test_partner_api_with_idempotency(client, services):
    p, key = make_partner(services, adapter="sandbox")
    auth = {"Authorization": f"Bearer {key}"}
    assert client.post("/v1/cases", json={"user_id": "u9", "message": MSG}).status_code == 401
    assert client.post("/v1/cases", json={"user_id": "u9", "message": MSG},
                       headers={"Authorization": "Bearer uk_bad.bad"}).status_code == 401
    body = {"user_id": "u9", "message": MSG}
    r1 = client.post("/v1/cases", json=body, headers={**auth, "Idempotency-Key": "k1"}).json()
    r2 = client.post("/v1/cases", json=body, headers={**auth, "Idempotency-Key": "k1"}).json()
    assert r1["case"]["id"] == r2["case"]["id"]
    clash = client.post("/v1/cases", json={**body, "message": MSG + "!"}, headers={**auth, "Idempotency-Key": "k1"})
    assert clash.status_code == 422
    # Partners only see their own cases.
    assert [c["id"] for c in client.get("/v1/cases", headers=auth).json()] == [r1["case"]["id"]]
    h = login(client)
    sandbox_case = open_case(client, h)["case"]
    assert client.get(f"/v1/cases/{sandbox_case['id']}", headers=auth).status_code == 404


def test_partner_events_are_signed_and_applied_once(client, services):
    h = login(client)
    case = open_case(client, h)["case"]
    case = client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h).json()
    with services.engine.sessions.begin() as s:
        p = s.get(Partner, "ptn_sandbox")
        key, p.api_key_prefix, p.api_key_hash = security.new_api_key()
        secret = p.adapter_secret
    evt = json.dumps({"id": "evt_1", "type": "collect_request.paid",
                      "data": {"request_id": case["collect_request_id"]}}).encode()
    auth = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    bad = client.post("/v1/events", content=evt, headers={**auth, **security.signed_headers("wrong", evt)})
    assert bad.status_code == 401
    ok = client.post("/v1/events", content=evt, headers={**auth, **security.signed_headers(secret, evt)}).json()
    dup = client.post("/v1/events", content=evt, headers={**auth, **security.signed_headers(secret, evt)}).json()
    assert ok == {"result": "applied"} and dup == {"result": "duplicate"}
    assert client.get(f"/v1/me/cases/{case['id']}", headers=h).json()["state"] == "resolved"


def test_audit_log_is_append_only(client, services):
    h = login(client)
    open_case(client, h)
    with services.engine.sessions() as s:
        with pytest.raises((IntegrityError, DBAPIError)):
            s.execute(update(AuditEvent).values(summary="rewritten"))
            s.commit()
        s.rollback()
        with pytest.raises((IntegrityError, DBAPIError)):
            s.execute(text("DELETE FROM audit_events"))
            s.commit()


# ---------------- reliability ----------------

class Flaky:
    """Wraps the sandbox bank; the first collect request fails like a partner outage."""

    def __init__(self, bank):
        self.bank, self.failures = bank, 1

    def __getattr__(self, name):
        return getattr(self.bank, name)

    def send_collect_request(self, *a, **kw):
        if self.failures:
            self.failures -= 1
            raise PartnerError("partner timeout")
        return self.bank.send_collect_request(*a, **kw)


def test_partner_outage_is_retried(client, services):
    flaky = Flaky(services.bank)
    services.engine.adapters.bank = flaky
    h = login(client)
    case = open_case(client, h)["case"]
    case = client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h).json()
    assert case["state"] == "awaiting_approval"  # approved, action pending retry
    assert proposal(case, "recover")["status"] == "approved"
    assert "action_delayed" in [e["kind"] for e in case["events"]]
    with services.engine.sessions.begin() as s:
        s.execute(update(Timer).where(Timer.status == "pending").values(due_at=utcnow()))
    services.worker.tick()
    case = client.get(f"/v1/me/cases/{case['id']}", headers=h).json()
    assert case["state"] == "return_requested"
    assert len(services.bank.collects) == 1  # sent exactly once


def test_separate_worker_reaches_the_sandbox_over_http(client, services, captured, db_url):
    """The sandbox bank lives in the API process; a separate worker must act on that same bank."""
    captured.forward = client
    cfg = Settings(database_url=db_url, sandbox=False, sandbox_url="https://partner.test/sandbox/partner",
                   inline_worker=False)
    http = httpx.Client(transport=httpx.MockTransport(captured.handler))
    worker = app_module.build_services(cfg, http_client=http, schema=False).worker

    h = login(client)
    case = open_case(client, h)["case"]
    case = client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h).json()
    with services.engine.sessions.begin() as s:
        s.execute(update(Timer).where(Timer.kind == "followup").values(due_at=utcnow()))
    worker.tick()

    case = client.get(f"/v1/me/cases/{case['id']}", headers=h).json()
    assert case["state"] == "awaiting_escalation_approval" and case["reminders"] == 1
    assert services.bank.collects[case["collect_request_id"]].reminders == 1
    assert services.bank.notifications["priya"][-1]["title"] == "Your OK is needed"


def test_demo_reset_starts_clean_and_deletes_nothing(client, services):
    h = login(client)
    old = open_case(client, h)["case"]
    old = client.post(f"/v1/me/proposals/{proposal(old, 'recover')['id']}/approve", headers=h).json()
    assert client.post("/sandbox/reset", json={"user": "priya"}).status_code == 200

    h = login(client)
    assert client.get("/v1/me/cases", headers=h).json() == []
    assert services.bank.notifications.get("priya", []) == []
    fresh = open_case(client, h)
    assert fresh["outcome"] == "slip" and fresh["case"]["id"] != old["id"]

    with services.engine.sessions() as s:
        partner = s.get(Partner, "ptn_sandbox")
        pending = s.execute(select(Timer).where(Timer.case_id == old["id"], Timer.status == "pending")).scalars().all()
    assert pending == []
    kept = services.engine.get_case(partner, old["id"])  # still there for the ops console
    assert kept["state"] == "cancelled"
    assert [e["kind"] for e in kept["events"]][-1] == "demo_reset"
    assert "return_requested" in [e["kind"] for e in kept["events"]]


def test_opening_a_session_leaves_open_cases_alone(client):
    h = login(client)
    case = open_case(client, h)["case"]
    h = login(client)  # every page load does this
    assert client.get(f"/v1/me/cases/{case['id']}", headers=h).json()["state"] == "awaiting_approval"


def test_partner_secrets_are_not_served(client):
    assert "adapter_secret" not in client.get("/sandbox/partner-secrets").text


def test_stuck_timers_are_recovered(client, services):
    from datetime import timedelta
    h = login(client)
    case = open_case(client, h)["case"]
    client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h)
    with services.engine.sessions.begin() as s:
        t = s.execute(select(Timer).where(Timer.kind == "followup")).scalar_one()
        t.status, t.claimed_at, t.due_at = "running", utcnow() - timedelta(minutes=10), utcnow()
    services.worker.tick()  # puts it back to pending
    services.worker.tick()  # runs it
    case = client.get(f"/v1/me/cases/{case['id']}", headers=h).json()
    assert case["state"] == "awaiting_escalation_approval"


def test_webhooks_are_signed_and_retried(client, services, captured):
    with services.engine.sessions.begin() as s:
        p = s.get(Partner, "ptn_sandbox")
        p.webhook_url = "https://hooks.partner.example/undo"
        secret = p.webhook_secret
    h = login(client)
    open_case(client, h)

    captured.fail_webhooks = True
    services.worker.sender.deliver_due()
    with services.engine.sessions() as s:
        d = s.execute(select(WebhookDelivery)).scalar_one()
        assert d.status == "pending" and d.attempts == 1 and d.next_attempt_at > utcnow()

    captured.fail_webhooks = False
    with services.engine.sessions.begin() as s:
        s.execute(update(WebhookDelivery).values(next_attempt_at=utcnow()))
    assert services.worker.sender.deliver_due() == 1
    req = [r for r in captured.requests if r.url.host == "hooks.partner.example"][-1]
    assert security.verify_signature(secret, req.headers["X-Undo-Timestamp"], req.headers["X-Undo-Signature"],
                                     req.content)
    assert json.loads(req.content)["type"] == "case.opened"


# ---------------- a partner over real HTTP ----------------

def test_http_partner_adapter_end_to_end(client, services, captured):
    """A partner on the HTTP contract (the sandbox bank behind signed endpoints)."""
    from undo.partners.sandbox import SandboxBank

    remote_bank = SandboxBank()
    p, key = make_partner(services, adapter="http", adapter_base_url="https://partner.test/api")
    partner_app = FastAPI()
    partner_app.include_router(sandbox_partner_router(remote_bank, p.adapter_secret), prefix="/api")
    captured.forward = TestClient(partner_app)

    token = security.issue_user_token(p.id, p.user_token_secret, "meera")
    h = {"Authorization": f"Bearer {token}"}
    out = open_case(client, h)
    case = client.post(f"/v1/me/proposals/{proposal(out['case'], 'recover')['id']}/approve", headers=h).json()
    assert case["state"] == "return_requested"
    assert case["collect_request_id"] in remote_bank.collects
    assert case["dispute_ref"] in remote_bank.disputes
    # Every call to the partner was signed.
    calls = [r for r in captured.requests if r.url.host == "partner.test"]
    assert calls and all("X-Undo-Signature" in r.headers for r in calls)
    assert all("Idempotency-Key" in r.headers for r in calls if r.method == "POST")
    # Wrong secret is rejected by the partner side.
    bad = httpx.Client(transport=httpx.MockTransport(captured.handler))
    from undo.partners.http import HttpPartnerAdapter
    with pytest.raises(PartnerError):
        HttpPartnerAdapter("https://partner.test/api", "wrong-secret", bad).saved_payees("meera")


# ---------------- after escalation: Ombudsman complaint and legal notice ----------------

def escalate(client, h):
    case = open_case(client, h)["case"]
    case = client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h).json()
    case = client.post(f"/sandbox/cases/{case['id']}/fire-followup").json()
    case = client.post(f"/v1/me/proposals/{proposal(case, 'escalate')['id']}/approve", headers=h).json()
    assert case["state"] == "escalated" and case["next_followup_at"]
    return case


def test_bank_silence_offers_documents(client, services):
    h = login(client)
    case = escalate(client, h)
    case = client.post(f"/sandbox/cases/{case['id']}/fire-followup").json()
    assert case["state"] == "awaiting_next_steps_approval" and case["documents"] == []
    docs = proposal(case, "documents")
    assert services.bank.notifications["priya"][-1]["title"] == "Next steps ready to prepare"

    case = client.post(f"/v1/me/proposals/{docs['id']}/approve", headers=h).json()
    assert case["state"] == "documents_ready" and case["next_followup_at"] is None
    kinds = [d["kind"] for d in case["documents"]]
    assert kinds == ["ombudsman_complaint", "legal_notice"]
    complaint, notice = case["documents"]
    assert "Integrated Ombudsman Scheme, 2026" in complaint["body"]
    assert case["dispute_ref"] in complaint["body"] and case["escalation_ref"] in complaint["body"]
    assert "₹5,000" in complaint["body"] and "cms.rbi.org.in" in complaint["body"]
    assert "advocate" in complaint["body"]
    assert "Your bank has until" in complaint["body"]  # no reply yet, so the 30-day window applies
    assert "Section 72" in notice["body"] and "Karthik S" in notice["body"] and "9876544512" in notice["body"]
    assert "lawyer" in notice["body"]
    assert "documents_prepared" in [e["kind"] for e in case["events"]]
    assert "case.documents_ready" in webhooks(services)

    r = client.get(f"/v1/me/cases/{case['id']}/documents/{notice['id']}", headers=h)
    assert r.status_code == 200 and r.text == notice["body"]
    assert r.headers["content-type"].startswith("text/plain")
    assert notice["filename"] in r.headers["content-disposition"]
    # Other users can't fetch it.
    other = login(client, "arjun")
    assert client.get(f"/v1/me/cases/{case['id']}/documents/{notice['id']}", headers=other).status_code == 404

    # The money can still come back.
    client.post(f"/sandbox/recipient/{case['collect_request_id']}/pay")
    assert client.get(f"/v1/me/cases/{case['id']}", headers=h).json()["state"] == "resolved"


def test_bank_refusal_offers_documents_at_once(client, services):
    h = login(client)
    case = escalate(client, h)
    client.post(f"/sandbox/escalations/{case['escalation_ref']}/refused")
    case = client.get(f"/v1/me/cases/{case['id']}", headers=h).json()
    assert case["state"] == "awaiting_next_steps_approval"
    assert case["next_followup_at"] is None  # the bank follow-up is no longer needed
    assert "escalation_refused" in [e["kind"] for e in case["events"]]
    case = client.post(f"/v1/me/proposals/{proposal(case, 'documents')['id']}/approve", headers=h).json()
    assert "You can file now" in case["documents"][0]["body"]
    assert "couldn’t recover the money" in case["documents"][0]["body"]


def test_bank_reversal_resolves(client):
    h = login(client)
    case = escalate(client, h)
    client.post(f"/sandbox/escalations/{case['escalation_ref']}/reversed")
    assert client.get(f"/v1/me/cases/{case['id']}", headers=h).json()["state"] == "resolved"


def test_declining_documents_keeps_the_case_open(client):
    h = login(client)
    case = escalate(client, h)
    case = client.post(f"/sandbox/cases/{case['id']}/fire-followup").json()
    case = client.post(f"/v1/me/proposals/{proposal(case, 'documents')['id']}/reject", headers=h).json()
    assert case["state"] == "escalated" and case["documents"] == []
    # It isn't offered again.
    assert client.post(f"/sandbox/cases/{case['id']}/fire-followup").status_code == 409
