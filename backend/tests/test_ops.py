"""The ops console: staff auth, the queue, notes, retries, closing, fraud reports, webhooks."""
from sqlalchemy import update

from undo import security
from undo.models import Partner, Timer, WebhookDelivery, utcnow
from undo.partners.base import PartnerError

from .conftest import login
from .test_flows import MSG, make_partner, open_case, proposal


def staff(client, role="admin", name="asha@support"):
    tok = client.post("/sandbox/ops-session", json={"staff": name, "role": role}).json()["token"]
    return {"Authorization": f"Bearer {tok}"}


def test_staff_auth(client, services):
    assert client.get("/v1/ops/summary").status_code == 401
    user = login(client)
    assert client.get("/v1/ops/summary", headers=user).status_code == 401  # user tokens are not staff tokens
    with services.engine.sessions() as s:
        secret = s.get(Partner, "ptn_sandbox").user_token_secret
    bad_role = security.jwt.encode({"iss": "ptn_sandbox", "sub": "x", "aud": "undo-ops", "role": "root",
                                    "iat": 0, "exp": 9999999999}, secret, algorithm="HS256")
    assert client.get("/v1/ops/summary", headers={"Authorization": f"Bearer {bad_role}"}).status_code == 401
    me = client.get("/v1/ops/me", headers=staff(client, "agent")).json()
    assert me == {"staff": "asha@support", "role": "agent", "partner": "Sandbox payment app"}


def test_queue_summary_and_search(client):
    h = login(client)
    case = open_case(client, h)["case"]
    ops = staff(client)
    s = client.get("/v1/ops/summary", headers=ops).json()
    assert s["open"] == 1 and s["by_state"] == {"awaiting_approval": 1} and s["needs_attention"] == 0
    rows = client.get("/v1/ops/cases?state=open", headers=ops).json()
    assert rows["total"] == 1 and rows["cases"][0]["user_id"] == "priya"
    assert client.get(f"/v1/ops/cases?q={case['id'].lower()}", headers=ops).json()["total"] == 1
    assert client.get("/v1/ops/cases?q=priya", headers=ops).json()["total"] == 1
    assert client.get("/v1/ops/cases?q=nobody", headers=ops).json()["total"] == 0

    client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h)
    client.post(f"/sandbox/recipient/{client.get(f'/v1/me/cases/{case['id']}', headers=h).json()['collect_request_id']}/pay")
    s = client.get("/v1/ops/summary", headers=ops).json()
    assert s["recovered"] == "₹5,000" and s["recovery_rate"] == 1.0 and s["open"] == 0


def test_case_detail_and_notes(client):
    h = login(client)
    case = open_case(client, h)["case"]
    client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h)
    ops = staff(client, "agent")
    d = client.get(f"/v1/ops/cases/{case['id']}", headers=ops).json()
    assert d["user_id"] == "priya" and [t["kind"] for t in d["timers"]] == ["execute:recover", "followup"]
    assert [w["type"] for w in d["webhooks"]] == ["case.updated", "case.opened"]
    d = client.post(f"/v1/ops/cases/{case['id']}/notes", json={"text": "Called the user, all good"}, headers=ops).json()
    note = d["events"][-1]
    assert note["actor"] == "staff" and note["kind"] == "note" and note["detail"]["staff"] == "asha@support"
    # Staff notes are in the user's timeline too, but staff cannot approve for the user.
    assert client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=ops).status_code == 401


class AlwaysDown:
    def __init__(self, bank):
        self.bank, self.down = bank, True

    def __getattr__(self, name):
        return getattr(self.bank, name)

    def send_collect_request(self, *a, **kw):
        if self.down:
            raise PartnerError("partner down")
        return self.bank.send_collect_request(*a, **kw)


def test_failed_action_needs_attention_then_retry(client, services):
    down = AlwaysDown(services.bank)
    services.engine.adapters.bank = down
    h = login(client)
    case = open_case(client, h)["case"]
    client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h)
    for _ in range(10):  # exhaust the retries
        with services.engine.sessions.begin() as s:
            s.execute(update(Timer).where(Timer.status == "pending").values(due_at=utcnow()))
        services.worker.tick()
    ops = staff(client, "agent")
    assert client.get("/v1/ops/summary", headers=ops).json()["needs_attention"] == 1
    row = client.get("/v1/ops/cases?attention=true", headers=ops).json()["cases"][0]
    assert row["id"] == case["id"] and row["needs_attention"]
    assert "case.needs_attention" in [w["type"] for w in client.get(f"/v1/ops/cases/{case['id']}", headers=ops).json()["webhooks"]]

    down.down = False  # the partner is back
    d = client.post(f"/v1/ops/cases/{case['id']}/retry", headers=ops).json()
    assert d["state"] == "return_requested" and not d["needs_attention"]
    assert client.post(f"/v1/ops/cases/{case['id']}/retry", headers=ops).status_code == 409  # nothing left


def test_close_needs_admin(client, services):
    h = login(client)
    case = open_case(client, h)["case"]
    client.post(f"/v1/me/proposals/{proposal(case, 'recover')['id']}/approve", headers=h)
    body = {"outcome": "resolved_offline", "note": "User confirmed cash returned in person"}
    assert client.post(f"/v1/ops/cases/{case['id']}/close", json=body, headers=staff(client, "agent")).status_code == 403
    d = client.post(f"/v1/ops/cases/{case['id']}/close", json=body, headers=staff(client, "admin")).json()
    assert d["state"] == "resolved" and d["closed_reason"] == "resolved_offline"
    assert services.bank.disputes[d["dispute_ref"]]["status"].startswith("withdrawn")
    assert [t["status"] for t in d["timers"] if t["kind"] == "followup"] == ["cancelled"]
    assert client.post(f"/v1/ops/cases/{case['id']}/close", json=body, headers=staff(client)).status_code == 409
    bad = {"outcome": "refund_myself", "note": "nope"}
    case2 = open_case(client, login(client, "arjun"))["case"]
    assert client.post(f"/v1/ops/cases/{case2['id']}/close", json=bad, headers=staff(client)).status_code == 409


def test_fraud_reports(client, services):
    h = login(client)
    client.post("/v1/me/cases", json={"message": "I was scammed on a fake KYC call"}, headers=h)
    ops = staff(client, "agent")
    reports = client.get("/v1/ops/fraud-reports?status=open", headers=ops).json()
    assert len(reports) == 1 and reports[0]["user_id"] == "priya"
    assert client.get("/v1/ops/summary", headers=ops).json()["fraud_open"] == 1
    r = client.post(f"/v1/ops/fraud-reports/{reports[0]['id']}",
                    json={"status": "closed", "resolution": "Card blocked, cybercrime complaint filed"}, headers=ops).json()
    assert r["status"] == "closed" and r["assigned_to"] == "asha@support"
    assert client.get("/v1/ops/summary", headers=ops).json()["fraud_open"] == 0
    assert client.post(f"/v1/ops/fraud-reports/{reports[0]['id']}", json={"status": "lost"}, headers=ops).status_code == 409


def test_webhook_redelivery(client, services, captured):
    with services.engine.sessions.begin() as s:
        s.get(Partner, "ptn_sandbox").webhook_url = "https://hooks.partner.example/undo"
    h = login(client)
    open_case(client, h)
    with services.engine.sessions.begin() as s:
        s.execute(update(WebhookDelivery).values(status="failed", attempts=10))
    ops = staff(client, "agent")
    failed = client.get("/v1/ops/webhooks?status=failed", headers=ops).json()
    assert len(failed) == 1 and failed[0]["type"] == "case.opened"
    assert client.post(f"/v1/ops/webhooks/{failed[0]['id']}/redeliver", headers=ops).json()["delivered"] is True
    assert client.post(f"/v1/ops/webhooks/{failed[0]['id']}/redeliver", headers=ops).status_code == 409


def test_staff_see_only_their_partner(client, services):
    h = login(client)
    case = open_case(client, h)["case"]
    p, _ = make_partner(services, adapter="sandbox")
    other = security.issue_staff_token(p.id, p.user_token_secret, "bob@acme", "admin")
    hdr = {"Authorization": f"Bearer {other}"}
    assert client.get(f"/v1/ops/cases/{case['id']}", headers=hdr).status_code == 404
    assert client.get("/v1/ops/cases", headers=hdr).json()["total"] == 0
    assert client.post(f"/v1/ops/cases/{case['id']}/notes", json={"text": "x"}, headers=hdr).status_code == 404
    assert MSG  # shared fixture text stays in use
