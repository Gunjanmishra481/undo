"""HTTP API. Run: uvicorn undo.app:app

Three audiences:
  /v1/...        partner servers (API key)          -> open and read cases, send events
  /v1/me/...     users, inside the partner's app     -> the web app (partner-signed user token)
  /sandbox/...   demos and tests only (UNDO_SANDBOX=1)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import security
from .config import Settings, settings as default_settings
from .db import create_schema, make_engine, session_factory
from .engine import FOLLOWUPS, Engine, NotAllowed, NotFound
from .llm import make_llm
from .models import IdempotencyKey, Partner, Timer, utcnow
from .partners.base import PartnerError
from .partners.sandbox import SandboxBank, sandbox_partner_router
from .ops import Forbidden, OpsService
from .partner_secrets import AwsSecretStore, DbSecretStore, PartnerSecrets, make_secret_store
from .runtime import AdapterRegistry, WebhookSender, Worker

log = logging.getLogger("undo.app")

SANDBOX_PARTNER_ID = "ptn_sandbox"


class NewCaseIn(BaseModel):
    message: str = Field(min_length=2, max_length=500)


class PartnerNewCaseIn(NewCaseIn):
    user_id: str = Field(min_length=1, max_length=128)


class PartnerEventIn(BaseModel):
    id: str = Field(min_length=1, max_length=128)
    type: str
    data: dict = Field(default_factory=dict)


class SandboxSessionIn(BaseModel):
    user: str = Field(default="priya", min_length=1, max_length=64)
    reset: bool = True


class SandboxOpsSessionIn(BaseModel):
    staff: str = Field(default="asha@support", min_length=1, max_length=128)
    role: str = Field(default="admin", pattern="^(agent|admin)$")


class NoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class CloseIn(BaseModel):
    outcome: str
    note: str = Field(min_length=3, max_length=2000)


class FraudUpdateIn(BaseModel):
    status: str
    resolution: str | None = Field(default=None, max_length=2000)


@dataclass
class Services:
    settings: Settings
    engine: Engine
    worker: Worker
    bank: SandboxBank | None
    ops: OpsService
    store: DbSecretStore | AwsSecretStore


def build_services(cfg: Settings, http_client=None, schema: bool = True) -> Services:
    db = make_engine(cfg.database_url)
    if schema:
        create_schema(db)  # no-op on tables that exist; production runs Alembic first
    sessions = session_factory(db)
    bank = SandboxBank() if cfg.sandbox else None
    store = make_secret_store(cfg)
    engine = Engine(sessions, make_llm(), AdapterRegistry(store, bank, http_client, cfg.sandbox_url), cfg)
    sender = WebhookSender(sessions, store, http_client)
    worker = Worker(engine, sender, cfg.worker_interval)
    if bank:
        ensure_sandbox_partner(engine, store)

        def sink(event_id: str, event_type: str, data: dict) -> None:
            with engine.sessions() as s:
                partner = s.get(Partner, SANDBOX_PARTNER_ID)
            engine.handle_partner_event(partner, event_id, event_type, data)

        bank.event_sink = sink
    return Services(cfg, engine, worker, bank, OpsService(engine, sender), store)


def ensure_sandbox_partner(engine: Engine, store: DbSecretStore | AwsSecretStore) -> Partner:
    with engine.sessions.begin() as s:
        p = s.get(Partner, SANDBOX_PARTNER_ID)
        if not p:
            _, prefix, hashed = security.new_api_key()
            p = Partner(id=SANDBOX_PARTNER_ID, name="Sandbox payment app", api_key_prefix=prefix, api_key_hash=hashed,
                        adapter="sandbox")
            store.put(p, PartnerSecrets.new())
            s.add(p)
        return p


def create_app(services: Services | None = None) -> FastAPI:
    svc = services or build_services(default_settings)
    cfg, engine, store = svc.settings, svc.engine, svc.store

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if cfg.inline_worker:
            svc.worker.start()
        yield
        svc.worker.stop()

    app = FastAPI(title="Undo API", version="1.0.0", lifespan=lifespan)
    app.state.services = svc
    origins = [o.strip() for o in cfg.cors_origins.split(",") if o.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"])

    @app.exception_handler(NotFound)
    async def _nf(_r, e):
        return JSONResponse({"detail": "Not found"}, status_code=404)

    @app.exception_handler(NotAllowed)
    async def _na(_r, e):
        return JSONResponse({"detail": str(e)}, status_code=409)

    @app.exception_handler(Forbidden)
    async def _fb(_r, e):
        return JSONResponse({"detail": str(e)}, status_code=403)

    @app.exception_handler(PartnerError)
    async def _pe(_r, e):
        log.warning("partner error: %s", e)
        return JSONResponse({"detail": "The payment app is not responding. Please try again shortly."}, status_code=502)

    # ---------------- auth ----------------

    def partner_from_key(authorization: str | None = Header(None)) -> Partner:
        if not authorization or not authorization.startswith("Bearer uk_"):
            raise HTTPException(401, "Missing API key")
        key = authorization.removeprefix("Bearer ").strip()
        with engine.sessions() as s:
            p = s.execute(select(Partner).where(Partner.api_key_prefix == security.key_prefix(key))).scalar_one_or_none()
        if not p or not hmac.compare_digest(p.api_key_hash, security.hash_api_key(key)) or p.status != "active":
            raise HTTPException(401, "Invalid API key")
        return p

    @dataclass
    class UserCtx:
        partner: Partner
        user: str

    def user_from_token(authorization: str | None = Header(None)) -> UserCtx:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "Missing user token")
        token = authorization.removeprefix("Bearer ").strip()
        try:
            partner_id = security.read_unverified_issuer(token)
            with engine.sessions() as s:
                p = s.get(Partner, partner_id)
            if not p or p.status != "active":
                raise security.TokenError("Unknown partner")
            user = security.verify_user_token(token, store.get(p).user_token_secret, p.id, cfg.max_user_token_seconds)
        except security.TokenError as e:
            raise HTTPException(401, f"Invalid user token: {e}")
        return UserCtx(p, user)

    @dataclass
    class StaffCtx:
        partner: Partner
        staff: str
        role: str

    def staff_from_token(authorization: str | None = Header(None)) -> StaffCtx:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "Missing staff token")
        token = authorization.removeprefix("Bearer ").strip()
        try:
            partner_id = security.read_unverified_issuer(token)
            with engine.sessions() as s:
                p = s.get(Partner, partner_id)
            if not p or p.status != "active":
                raise security.TokenError("Unknown partner")
            staff, role = security.verify_staff_token(token, store.get(p).user_token_secret, p.id, cfg.max_user_token_seconds * 12)
        except security.TokenError as e:
            raise HTTPException(401, f"Invalid staff token: {e}")
        return StaffCtx(p, staff, role)

    # ---------------- health ----------------

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": app.version, "llm": engine.llm.name, "sandbox": cfg.sandbox}

    # ---------------- users (web app) ----------------

    @app.get("/v1/me/payments")
    def my_payments(ctx: UserCtx = Depends(user_from_token)):
        return engine.recent_payments(ctx.partner, ctx.user)

    @app.post("/v1/me/cases")
    def my_new_case(body: NewCaseIn, ctx: UserCtx = Depends(user_from_token)):
        return engine.open_case(ctx.partner, ctx.user, body.message)

    @app.get("/v1/me/cases")
    def my_cases(ctx: UserCtx = Depends(user_from_token)):
        return engine.list_cases(ctx.partner, ctx.user)

    @app.get("/v1/me/cases/{case_id}")
    def my_case(case_id: str, ctx: UserCtx = Depends(user_from_token)):
        return engine.get_case(ctx.partner, case_id, ctx.user)

    @app.get("/v1/me/cases/{case_id}/documents/{doc_id}")
    def my_document(case_id: str, doc_id: str, ctx: UserCtx = Depends(user_from_token)):
        doc = engine.document(ctx.partner, ctx.user, case_id, doc_id)
        return PlainTextResponse(doc.body, headers={
            "Content-Disposition": f'attachment; filename="{doc.filename}"', "Cache-Control": "no-store"})

    @app.post("/v1/me/proposals/{proposal_id}/approve")
    def approve(proposal_id: str, ctx: UserCtx = Depends(user_from_token)):
        return engine.decide(ctx.partner, ctx.user, proposal_id, approve=True)

    @app.post("/v1/me/proposals/{proposal_id}/reject")
    def reject(proposal_id: str, ctx: UserCtx = Depends(user_from_token)):
        return engine.decide(ctx.partner, ctx.user, proposal_id, approve=False)

    # ---------------- ops console (partner support staff) ----------------

    ops = svc.ops

    @app.get("/v1/ops/me")
    def ops_me(ctx: StaffCtx = Depends(staff_from_token)):
        return {"staff": ctx.staff, "role": ctx.role, "partner": ctx.partner.name}

    @app.get("/v1/ops/summary")
    def ops_summary(ctx: StaffCtx = Depends(staff_from_token)):
        return ops.summary(ctx.partner)

    @app.get("/v1/ops/cases")
    def ops_cases(state: str | None = None, q: str | None = None, attention: bool = False, limit: int = 50,
                  offset: int = 0, ctx: StaffCtx = Depends(staff_from_token)):
        return ops.list_cases(ctx.partner, state, q, attention, limit, offset)

    @app.get("/v1/ops/cases/{case_id}")
    def ops_case(case_id: str, ctx: StaffCtx = Depends(staff_from_token)):
        return ops.case_detail(ctx.partner, case_id)

    @app.post("/v1/ops/cases/{case_id}/notes")
    def ops_note(case_id: str, body: NoteIn, ctx: StaffCtx = Depends(staff_from_token)):
        return ops.add_note(ctx.partner, ctx.staff, case_id, body.text)

    @app.post("/v1/ops/cases/{case_id}/retry")
    def ops_retry(case_id: str, ctx: StaffCtx = Depends(staff_from_token)):
        return ops.retry(ctx.partner, ctx.staff, case_id)

    @app.post("/v1/ops/cases/{case_id}/close")
    def ops_close(case_id: str, body: CloseIn, ctx: StaffCtx = Depends(staff_from_token)):
        return ops.close(ctx.partner, ctx.staff, ctx.role, case_id, body.outcome, body.note)

    @app.get("/v1/ops/fraud-reports")
    def ops_fraud(status: str | None = None, ctx: StaffCtx = Depends(staff_from_token)):
        return ops.fraud_reports(ctx.partner, status)

    @app.post("/v1/ops/fraud-reports/{report_id}")
    def ops_fraud_update(report_id: str, body: FraudUpdateIn, ctx: StaffCtx = Depends(staff_from_token)):
        return ops.update_fraud(ctx.partner, ctx.staff, report_id, body.status, body.resolution)

    @app.get("/v1/ops/webhooks")
    def ops_webhooks(status: str | None = None, ctx: StaffCtx = Depends(staff_from_token)):
        return ops.webhooks(ctx.partner, status)

    @app.post("/v1/ops/webhooks/{delivery_id}/redeliver")
    def ops_redeliver(delivery_id: str, ctx: StaffCtx = Depends(staff_from_token)):
        return ops.redeliver(ctx.partner, delivery_id)

    # ---------------- partner servers ----------------

    @app.post("/v1/cases")
    def partner_new_case(body: PartnerNewCaseIn, partner: Partner = Depends(partner_from_key),
                         idempotency_key: str | None = Header(None)):
        req_hash = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
        if idempotency_key:
            with engine.sessions() as s:
                prior = s.get(IdempotencyKey, (partner.id, idempotency_key))
            if prior:
                if prior.request_hash != req_hash:
                    raise HTTPException(422, "Idempotency-Key reused with a different request")
                return prior.response
        result = engine.open_case(partner, body.user_id, body.message)
        if idempotency_key:
            with engine.sessions.begin() as s:
                s.merge(IdempotencyKey(partner_id=partner.id, key=idempotency_key, request_hash=req_hash,
                                       response=json.loads(json.dumps(result, default=str))))
        return result

    @app.get("/v1/cases")
    def partner_cases(user_id: str | None = None, partner: Partner = Depends(partner_from_key)):
        return engine.list_cases(partner, user_id)

    @app.get("/v1/cases/{case_id}")
    def partner_case(case_id: str, partner: Partner = Depends(partner_from_key)):
        return engine.get_case(partner, case_id)

    @app.post("/v1/events")
    async def partner_event(request: Request, partner: Partner = Depends(partner_from_key),
                            x_undo_timestamp: str | None = Header(None), x_undo_signature: str | None = Header(None)):
        raw = await request.body()
        if not security.verify_signature(store.get(partner).adapter_secret, x_undo_timestamp, x_undo_signature, raw):
            raise HTTPException(401, "Bad signature")
        evt = PartnerEventIn.model_validate_json(raw)
        return {"result": engine.handle_partner_event(partner, evt.id, evt.type, evt.data)}

    # ---------------- sandbox (demos and tests only) ----------------

    if cfg.sandbox and svc.bank:
        bank = svc.bank

        def sandbox_partner() -> Partner:
            with engine.sessions() as s:
                return s.get(Partner, SANDBOX_PARTNER_ID)

        @app.post("/sandbox/session")
        def sandbox_session(body: SandboxSessionIn):
            """Stands in for the partner's app: signs a user in and returns a user token."""
            p = sandbox_partner()
            if body.reset:
                bank.reset_user(body.user)
            return {"token": security.issue_user_token(p.id, store.get(p).user_token_secret, body.user, ttl=3600),
                    "user": body.user, "partner": p.name}

        @app.post("/sandbox/reset")
        def sandbox_reset(body: SandboxSessionIn):
            """The demo's Reset button. Separate from /sandbox/session, which runs on every page load."""
            engine.reset_sandbox_user(sandbox_partner(), body.user)
            bank.reset_user(body.user)
            return {"ok": True}

        @app.post("/sandbox/ops-session")
        def sandbox_ops_session(body: SandboxOpsSessionIn):
            """Stands in for the partner's SSO: signs a support agent into the ops console."""
            p = sandbox_partner()
            return {"token": security.issue_staff_token(p.id, store.get(p).user_token_secret, body.staff, body.role, ttl=8 * 3600),
                    "staff": body.staff, "role": body.role, "partner": p.name}

        @app.get("/sandbox/recipient/{request_id}")
        def sandbox_recipient(request_id: str):
            return bank.recipient_view(request_id)

        @app.post("/sandbox/recipient/{request_id}/{action}")
        def sandbox_recipient_act(request_id: str, action: str):
            if action not in ("pay", "decline"):
                raise HTTPException(404, "Unknown action")
            return bank.recipient_respond(request_id, pay=action == "pay")

        @app.post("/sandbox/cases/{case_id}/fire-followup")
        def sandbox_fire(case_id: str):
            """Runs the case's next waiting check now (the recipient follow-up, or the bank follow-up)."""
            with engine.sessions.begin() as s:
                t = s.execute(select(Timer).where(Timer.case_id == case_id, Timer.kind.in_(FOLLOWUPS),
                                                  Timer.status == "pending")).scalar_one_or_none()
                if not t:
                    raise HTTPException(409, "No follow-up is waiting for this case")
                t.due_at = utcnow() - timedelta(seconds=1)
                tid = t.id
            engine.run_timer(tid)
            return engine.get_case(sandbox_partner(), case_id)

        @app.post("/sandbox/escalations/{ref}/{outcome}")
        def sandbox_escalation(ref: str, outcome: str):
            """Plays the recipient's bank answering an escalation."""
            if outcome not in ("refused", "reversed"):
                raise HTTPException(404, "Unknown outcome")
            return bank.escalation_respond(ref, outcome)

        @app.get("/sandbox/notifications/{user}")
        def sandbox_notifications(user: str):
            return bank.notifications.get(user, [])

        app.include_router(sandbox_partner_router(bank, store.get(ensure_sandbox_partner(engine, store)).adapter_secret),
                           prefix="/sandbox/partner")

    # ---------------- the web app ----------------

    dist = Path(os.environ.get("UNDO_WEB_DIST", Path(__file__).resolve().parents[2] / "frontend" / "dist"))
    if dist.is_dir() and (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            target = (dist / path).resolve()
            if path and target.is_file() and dist.resolve() in target.parents:
                return FileResponse(target)
            return FileResponse(dist / "index.html")

    return app


app = create_app() if os.environ.get("UNDO_NO_APP") != "1" else None
