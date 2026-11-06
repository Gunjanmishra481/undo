"""HTTP API (FastAPI). Run: uvicorn undo.api:app --reload"""
from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .adapters.disputes import StubDisputes
from .adapters.payments import make_payments
from .config import settings
from .db import Database
from .engine import Engine, NotAllowed
from .llm import make_llm
from .orchestrator import LocalOrchestrator, StepFunctionsOrchestrator
from .seed import seed


class NewCase(BaseModel):
    message: str = Field(min_length=2, max_length=500)


class TokenIn(BaseModel):
    kind: str
    taskToken: str


def build(db_path: str | None = None, followup_seconds: int | None = None):
    db = Database(db_path or settings.db_path)
    if not db.one("SELECT 1 FROM payments LIMIT 1"):
        seed(db)
    engine = Engine(db, make_llm(), make_payments(), StubDisputes(), settings.public_url)
    if settings.workflow == "stepfunctions":
        engine.orchestrator = StepFunctionsOrchestrator(engine)
    else:
        engine.orchestrator = LocalOrchestrator(engine, followup_seconds or settings.followup_seconds)
    return engine


def create_app(engine: Engine | None = None) -> FastAPI:
    engine = engine or build()
    app = FastAPI(title="Undo API", version="0.1.0")
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    app.state.engine = engine

    def guard(fn, *args):
        try:
            return fn(*args)
        except KeyError:
            raise HTTPException(404, "Not found")
        except NotAllowed as e:
            raise HTTPException(409, str(e))
        except RuntimeError as e:
            raise HTTPException(503, str(e))

    @app.get("/api/health")
    def health():
        return {
            "ok": True,
            "llm": engine.llm.name,
            "payments": engine.payments.name,
            "workflow": type(engine.orchestrator).__name__,
            "followup_seconds": settings.followup_seconds,
        }

    @app.get("/api/payments")
    def payments():
        return engine.recent_payments()

    @app.post("/api/cases")
    def open_case(body: NewCase):
        return guard(engine.open_case, body.message)

    @app.get("/api/cases/{case_id}")
    def get_case(case_id: str):
        case = guard(engine.view, case_id)
        if case["state"] in ("return_requested", "awaiting_escalation_approval", "escalated"):
            engine.check_returned(case_id)  # picks up a Paytm link paid since the last look
            case = engine.view(case_id)
        case["followup_due_at"] = engine.orchestrator.due_at(case_id)
        return case

    @app.post("/api/proposals/{proposal_id}/approve")
    def approve(proposal_id: str):
        return guard(engine.approve, proposal_id)

    @app.post("/api/proposals/{proposal_id}/reject")
    def reject(proposal_id: str):
        return guard(engine.reject, proposal_id)

    @app.get("/api/recipient/{token}")
    def recipient(token: str):
        return guard(engine.recipient_view, token)

    @app.post("/api/recipient/{token}/return")
    def recipient_return(token: str):
        return guard(engine.recipient_return, token)

    # ----- demo controls -----

    @app.post("/api/demo/cases/{case_id}/skip-timer")
    def skip_timer(case_id: str):
        return guard(engine.orchestrator.skip_timer, case_id)

    @app.post("/api/demo/reset")
    def reset():
        engine.db.reset()
        seed(engine.db)
        return {"ok": True}

    # ----- called by the Step Functions bridge Lambda (shared secret) -----

    def internal(secret: str | None):
        if secret != settings.internal_secret:
            raise HTTPException(401, "Bad internal secret")

    @app.post("/internal/cases/{case_id}/await-approval")
    def await_approval(case_id: str, body: TokenIn, x_undo_secret: str | None = Header(None)):
        internal(x_undo_secret)
        prop = engine.db.one(
            "SELECT id, status FROM proposals WHERE case_id=? AND kind=? ORDER BY created_at DESC LIMIT 1",
            case_id, body.kind,
        )
        if not prop:
            raise HTTPException(404, "No such proposal yet")
        with engine.db.tx() as c:
            c.execute("UPDATE proposals SET task_token=? WHERE id=?", (body.taskToken, prop["id"]))
        if prop["status"] == "approved":  # approved before the token arrived
            engine.orchestrator.approved({"id": prop["id"], "kind": body.kind, "case_id": case_id})
        return {"ok": True}

    @app.post("/internal/cases/{case_id}/execute/{kind}")
    def internal_execute(case_id: str, kind: str, x_undo_secret: str | None = Header(None)):
        internal(x_undo_secret)
        return guard(engine.execute, case_id, kind)["state"]

    @app.post("/internal/cases/{case_id}/followup")
    def internal_followup(case_id: str, x_undo_secret: str | None = Header(None)):
        internal(x_undo_secret)
        return {"state": guard(engine.followup, case_id)["state"]}

    # ----- serve the built web app from the same URL, if present -----

    dist = Path(os.environ.get("UNDO_WEB_DIST", Path(__file__).resolve().parents[2] / "frontend" / "dist"))
    if dist.is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            target = dist / path
            if path and target.is_file():
                return FileResponse(target)
            return FileResponse(dist / "index.html")

    return app


app = create_app() if os.environ.get("UNDO_NO_APP") != "1" else None
