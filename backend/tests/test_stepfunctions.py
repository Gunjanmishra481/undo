"""The Step Functions path, with a fake AWS client standing in for the real service.

It replays what the state machine does: the bridge hands over task tokens, the user
approves in the app, and only then does the workflow call 'execute'.
"""
import json
import os
from pathlib import Path

os.environ["UNDO_NO_APP"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from undo import orchestrator as orch  # noqa: E402
from undo.adapters.disputes import StubDisputes  # noqa: E402
from undo.adapters.payments import StubPayments  # noqa: E402
from undo.api import create_app  # noqa: E402
from undo.config import settings  # noqa: E402
from undo.db import Database  # noqa: E402
from undo.engine import Engine  # noqa: E402
from undo.llm import OfflineLLM  # noqa: E402
from undo.seed import seed  # noqa: E402

SECRET = {"X-Undo-Secret": settings.internal_secret}


class FakeSFN:
    class exceptions:
        class ExecutionDoesNotExist(Exception):
            pass

    def __init__(self):
        self.calls = []

    def start_execution(self, **kw):
        self.calls.append(("start", kw["name"]))

    def send_task_success(self, taskToken, output):
        self.calls.append(("success", taskToken))

    def stop_execution(self, **kw):
        self.calls.append(("stop", kw["executionArn"]))


def make(tmp_path):
    db = Database(str(tmp_path / "s.db"))
    seed(db)
    engine = Engine(db, OfflineLLM(), StubPayments(), StubDisputes(), "http://test")
    o = orch.StepFunctionsOrchestrator.__new__(orch.StepFunctionsOrchestrator)
    o.engine, o.sfn = engine, FakeSFN()
    engine.orchestrator = o
    object.__setattr__(settings, "state_machine_arn", "arn:aws:states:ap-south-1:123:stateMachine:undo-case-workflow")
    return engine, o.sfn, TestClient(create_app(engine))


def test_state_machine_definition_is_valid_json():
    asl = json.loads((Path(__file__).parents[2] / "infra" / "statemachine.asl.json").read_text())
    assert asl["StartAt"] in asl["States"]
    for name, state in asl["States"].items():
        nxt = state.get("Next")
        assert nxt is None or nxt in asl["States"], name


def test_stepfunctions_flow(tmp_path):
    engine, sfn, client = make(tmp_path)
    case = client.post("/api/cases", json={"message": "I sent ₹5,000 to the wrong number"}).json()["case"]
    cid = case["id"]
    assert sfn.calls == [("start", cid)]

    # The workflow reaches the approval step and hands over its token.
    r = client.post(f"/internal/cases/{cid}/await-approval", json={"kind": "recover", "taskToken": "T1"}, headers=SECRET)
    assert r.status_code == 200

    # The user taps approve: the API only signals the workflow; nothing is sent yet.
    out = client.post(f"/api/proposals/{case['proposals'][0]['id']}/approve").json()
    assert ("success", "T1") in sfn.calls
    assert out["state"] == "awaiting_approval" and out["return_link_url"] is None

    # The workflow then calls execute, which now succeeds because the proposal is approved.
    assert client.post(f"/internal/cases/{cid}/execute/recover", headers=SECRET).json() == "return_requested"

    # After the wait, the follow-up drafts an escalation.
    assert client.post(f"/internal/cases/{cid}/followup", headers=SECRET).json()["state"] == "awaiting_escalation_approval"

    # The recipient returns the money: the execution is stopped.
    token = case["recipient_url"].rsplit("/", 1)[1]
    client.post(f"/api/recipient/{token}/return")
    assert sfn.calls[-1][0] == "stop" and sfn.calls[-1][1].endswith(f":execution:undo-case-workflow:{cid}")


def test_approval_before_token_arrives(tmp_path):
    engine, sfn, client = make(tmp_path)
    case = client.post("/api/cases", json={"message": "sent 5000 to the wrong number"}).json()["case"]
    client.post(f"/api/proposals/{case['proposals'][0]['id']}/approve")
    assert not any(c[0] == "success" for c in sfn.calls)  # no token yet
    client.post(f"/internal/cases/{case['id']}/await-approval", json={"kind": "recover", "taskToken": "T9"}, headers=SECRET)
    assert ("success", "T9") in sfn.calls  # delivered as soon as the token arrives


def test_execute_refuses_without_approval(tmp_path):
    engine, sfn, client = make(tmp_path)
    case = client.post("/api/cases", json={"message": "I sent ₹5,000 to the wrong number"}).json()["case"]
    assert client.post(f"/internal/cases/{case['id']}/execute/recover", headers=SECRET).status_code == 409
