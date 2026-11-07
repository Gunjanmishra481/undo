"""The case engine: the only code that tells the partner to act, and only after approval.

Every action runs as a durable timer row ("execute:recover", "followup", ...). A request
handler commits the decision, then tries the action straight away; if the partner is
down, the worker retries it later. Partner calls carry idempotency keys, so a retry
never sends money requests or disputes twice.

States: awaiting_approval -> return_requested -> awaiting_escalation_approval -> escalated
        -> awaiting_next_steps_approval -> documents_ready
        any open state -> resolved | cancelled

After escalating, Undo waits for the recipient's bank. If it refuses, or nothing happens within
UNDO_ESCALATION_WAIT_SECONDS, Undo offers to prepare an RBI Ombudsman complaint and a legal
notice. The money can still come back at any point until the case closes.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from . import documents
from .agent import build_agent
from .config import Settings
from .llm import OfflineLLM, fill
from .models import AuditEvent, Case, CaseDocument, FraudReport, InboundEvent, Partner, Proposal, Timer, User, WebhookDelivery, utcnow
from .money import mask_handle, rupees
from .partners.base import PartnerAdapter
from .security import new_case_id, new_id

log = logging.getLogger("undo.engine")

FOLLOWUPS = ("followup", "escalation_followup")
OPEN = ("awaiting_approval", "return_requested", "awaiting_escalation_approval", "escalated",
        "awaiting_next_steps_approval", "documents_ready")
MAX_TIMER_ATTEMPTS = 8


class NotAllowed(Exception):
    """An action was attempted without the approval or state it needs."""


class NotFound(Exception):
    pass


def backoff(attempts: int) -> timedelta:
    return timedelta(seconds=min(3600, 5 * 2 ** attempts))


class Engine:
    def __init__(self, sessions: sessionmaker[Session], llm: OfflineLLM, adapters, settings: Settings) -> None:
        self.sessions = sessions
        self.llm = llm
        self.adapters = adapters  # AdapterRegistry: .get(partner) -> PartnerAdapter
        self.settings = settings
        self.agent = build_agent(llm, lambda st: st["adapter"], settings.lookback_days)

    # ================= helpers =================

    def _adapter(self, partner: Partner) -> PartnerAdapter:
        return self.adapters.get(partner)

    @staticmethod
    def _audit(s: Session, case: Case, actor: str, kind: str, summary: str, **detail: Any) -> None:
        s.add(AuditEvent(case_id=case.id, partner_id=case.partner_id, actor=actor, kind=kind,
                         summary=summary, detail=detail))

    def _webhook(self, s: Session, partner_id: str, event_type: str, data: dict) -> None:
        s.add(WebhookDelivery(id=new_id("whd"), partner_id=partner_id, event_type=event_type, payload=data))

    def _case_webhook(self, s: Session, case: Case, event_type: str) -> None:
        user = s.get(User, case.user_id)
        self._webhook(s, case.partner_id, event_type, {
            "case_id": case.id, "state": case.state, "user_id": user.external_id,
            "amount_paise": case.amount_paise, "txn_id": case.txn_id,
        })

    @staticmethod
    def _timer(s: Session, case: Case, kind: str, due: datetime | None = None) -> Timer:
        t = Timer(id=new_id("tmr"), case_id=case.id, kind=kind, due_at=due or utcnow())
        s.add(t)
        return t

    @staticmethod
    def _lock_case(s: Session, case_id: str) -> Case:
        case = s.execute(select(Case).where(Case.id == case_id).with_for_update()).scalar_one_or_none()
        if not case:
            raise NotFound(case_id)
        return case

    def facts(self, case: Case) -> dict:
        return {
            "case_id": case.id, "txn_id": case.txn_id, "amount_paise": case.amount_paise, "paid_at": case.paid_at,
            "payee_handle": case.payee_handle, "payee_name": case.payee_name,
            "intended_handle": case.intended_handle, "intended_name": case.intended_name,
            "intended_label": case.intended_label, "slip_kind": case.slip_kind,
            "positions": case.slip_positions, "dispute_ref": case.dispute_ref,
        }

    def get_user(self, s: Session, partner: Partner, external_id: str) -> User:
        user = s.execute(
            select(User).where(User.partner_id == partner.id, User.external_id == external_id)
        ).scalar_one_or_none()
        if user:
            return user
        user = User(id=new_id("usr"), partner_id=partner.id, external_id=external_id)
        try:
            with s.begin_nested():
                s.add(user)
        except IntegrityError:  # created concurrently
            return s.execute(
                select(User).where(User.partner_id == partner.id, User.external_id == external_id)
            ).scalar_one()
        return user

    # ================= reading =================

    def view(self, s: Session, case: Case) -> dict:
        events = s.execute(select(AuditEvent).where(AuditEvent.case_id == case.id).order_by(AuditEvent.id)).scalars()
        next_followup = s.execute(
            select(Timer.due_at).where(Timer.case_id == case.id, Timer.kind.in_(FOLLOWUPS), Timer.status == "pending")
        ).scalar_one_or_none()
        docs = s.execute(select(CaseDocument).where(CaseDocument.case_id == case.id)
                         .order_by(CaseDocument.created_at, CaseDocument.kind.desc())).scalars()
        return {
            "id": case.id,
            "state": case.state,
            "created_at": case.created_at.isoformat(),
            "updated_at": case.updated_at.isoformat(),
            "user_message": case.user_message,
            "explanation": case.explanation,
            "amount": rupees(case.amount_paise),
            "amount_paise": case.amount_paise,
            "paid_at": case.paid_at.isoformat(),
            "txn_id": case.txn_id,
            "wrong_handle": mask_handle(case.payee_handle),
            "wrong_name": case.payee_name.title(),
            "intended_handle": mask_handle(case.intended_handle),
            "intended_name": case.intended_name.title(),
            "intended_label": case.intended_label,
            "slip_kind": case.slip_kind,
            "positions": case.slip_positions,
            "collect_request_id": case.collect_request_id,
            "dispute_ref": case.dispute_ref,
            "escalation_ref": case.escalation_ref,
            "reminders": case.reminders,
            "next_followup_at": next_followup.isoformat() if next_followup else None,
            "closed_reason": case.closed_reason,
            "needs_attention": case.needs_attention,
            "proposals": [
                {"id": p.id, "kind": p.kind, "title": p.title, "body": p.body, "status": p.status,
                 "created_at": p.created_at.isoformat(),
                 "decided_at": p.decided_at.isoformat() if p.decided_at else None}
                for p in case.proposals
            ],
            "documents": [
                {"id": d.id, "kind": d.kind, "title": d.title, "filename": d.filename, "body": d.body,
                 "created_at": d.created_at.isoformat()}
                for d in docs
            ],
            "events": [
                {"seq": e.id, "ts": e.ts.isoformat(), "actor": e.actor, "kind": e.kind,
                 "summary": e.summary, "detail": e.detail}
                for e in events
            ],
        }

    def get_case(self, partner: Partner, case_id: str, external_user: str | None = None) -> dict:
        with self.sessions() as s:
            case = s.get(Case, case_id)
            if not case or case.partner_id != partner.id:
                raise NotFound(case_id)
            if external_user is not None and s.get(User, case.user_id).external_id != external_user:
                raise NotFound(case_id)  # users only ever see their own cases
            return self.view(s, case)

    def list_cases(self, partner: Partner, external_user: str | None = None, limit: int = 50) -> list[dict]:
        with self.sessions() as s:
            q = select(Case).where(Case.partner_id == partner.id).order_by(Case.created_at.desc()).limit(limit)
            if external_user is not None:
                q = q.join(User, User.id == Case.user_id).where(User.external_id == external_user)
            return [
                {"id": c.id, "state": c.state, "amount": rupees(c.amount_paise), "created_at": c.created_at.isoformat(),
                 "wrong_handle": mask_handle(c.payee_handle)}
                for c in s.execute(q).scalars()
            ]

    def reset_sandbox_user(self, partner: Partner, external_user: str) -> None:
        """Demo reset: closes the user's open cases and files all their cases under an archive user,
        so the app starts empty. Nothing is deleted: the audit log and the ops console keep them."""
        with self.sessions.begin() as s:
            user = self.get_user(s, partner, external_user)
            archive = self.get_user(s, partner, f"{external_user} (reset)")
            for case_id in s.execute(select(Case.id).where(Case.user_id == user.id)).scalars().all():
                case = self._lock_case(s, case_id)
                if case.state in OPEN:
                    self._audit(s, case, "system", "demo_reset", "Closed by a demo reset.")
                    self._close(s, case, "cancelled", "demo_reset")
                case.user_id = archive.id

    def recent_payments(self, partner: Partner, external_user: str, limit: int = 10) -> list[dict]:
        adapter = self._adapter(partner)
        since = datetime.now(timezone.utc) - timedelta(days=self.settings.lookback_days)
        labels = {p.handle: p.label or p.name.title() for p in adapter.saved_payees(external_user)}
        rows = adapter.recent_payments(external_user, since)[:limit]
        return [
            {"txn_id": p.txn_id, "paid_at": p.paid_at.isoformat(), "amount": rupees(p.amount_paise),
             "to": labels.get(p.payee_handle, p.payee_name.title()), "handle": mask_handle(p.payee_handle),
             "note": p.note}
            for p in rows
        ]

    # ================= the agent proposes =================

    def open_case(self, partner: Partner, external_user: str, message: str) -> dict:
        adapter = self._adapter(partner)
        result = self.agent.invoke({"user": external_user, "message": message, "adapter": adapter})
        outcome = result["outcome"]

        with self.sessions.begin() as s:
            user = self.get_user(s, partner, external_user)
            if outcome == "fraud":
                report = FraudReport(id=new_id("frd"), partner_id=partner.id, user_id=user.id, message=message)
                s.add(report)
                self._webhook(s, partner.id, "user.fraud_reported",
                              {"report_id": report.id, "user_id": external_user, "message": message})
                return {"case": None, "reply": result["explanation"], "outcome": outcome}
            if outcome != "slip":
                return {"case": None, "reply": result["explanation"], "outcome": outcome}

            f = result["facts"]
            existing = s.execute(
                select(Case).where(Case.partner_id == partner.id, Case.txn_id == f["txn_id"], Case.state.in_(OPEN))
            ).scalar_one_or_none()
            if existing:
                return {"case": self.view(s, existing), "reply": "You already have an open case for this payment.",
                        "outcome": "existing"}

            case = Case(
                id=new_case_id(), partner_id=partner.id, user_id=user.id, state="awaiting_approval",
                user_message=message, explanation=result["explanation"], txn_id=f["txn_id"],
                amount_paise=f["amount_paise"], paid_at=f["paid_at"], payee_handle=f["payee_handle"],
                payee_name=f["payee_name"], intended_handle=f["intended_handle"], intended_name=f["intended_name"],
                intended_label=f["intended_label"], slip_kind=f["slip_kind"], slip_positions=f["positions"],
            )
            s.add(case)
            s.flush()
            f["case_id"] = case.id
            self._audit(s, case, "user", "case_opened", "Asked for help", message=message)
            self._audit(s, case, "agent", "payment_matched", fill("Matched {AMOUNT} to {WRONG_HANDLE} at {TIME}", f),
                        txn_id=f["txn_id"], slip=f["slip_kind"], positions=f["positions"],
                        other_candidates=result.get("alternatives", 0))
            self._propose(s, case, "recover", "Ask for the money back and raise a UPI dispute", fill(
                "Send {WRONG_NAME} a UPI request to return {AMOUNT}, with a reminder if needed, "
                "and file a UPI dispute with the payment as evidence.", f))
            self._case_webhook(s, case, "case.opened")
            s.flush()
            s.refresh(case)
            return {"case": self.view(s, case), "reply": result["explanation"], "outcome": outcome}

    def _propose(self, s: Session, case: Case, kind: str, title: str, body: str) -> Proposal:
        p = Proposal(id=new_id("prp"), case_id=case.id, kind=kind, title=title, body=body, status="pending")
        s.add(p)
        self._audit(s, case, "agent", "proposed", title, proposal_id=p.id, proposal_kind=kind)
        return p

    # ================= the user decides =================

    def decide(self, partner: Partner, external_user: str, proposal_id: str, approve: bool) -> dict:
        timer_id = None
        with self.sessions.begin() as s:
            prop = s.get(Proposal, proposal_id)
            if not prop:
                raise NotFound(proposal_id)
            case = self._lock_case(s, prop.case_id)
            if case.partner_id != partner.id or s.get(User, case.user_id).external_id != external_user:
                raise NotFound(proposal_id)
            if case.state not in OPEN:
                raise NotAllowed(f"Case is {case.state}")
            changed = s.execute(
                update(Proposal).where(Proposal.id == prop.id, Proposal.status == "pending")
                .values(status="approved" if approve else "rejected", decided_at=utcnow())
            ).rowcount
            if not changed:
                raise NotAllowed(f"Proposal is already {prop.status}")
            s.refresh(prop)
            if approve:
                self._audit(s, case, "user", "approved", f"Approved: {prop.title}", proposal_id=prop.id)
                timer_id = self._timer(s, case, f"execute:{prop.kind}").id
            else:
                self._audit(s, case, "user", "rejected", f"Declined: {prop.title}", proposal_id=prop.id)
                if prop.kind == "recover":
                    self._close(s, case, "cancelled", "user_declined")
                elif prop.kind == "documents":
                    case.state = "escalated"
                    self._case_webhook(s, case, "case.updated")
                else:
                    case.state = "return_requested"
                    self._case_webhook(s, case, "case.updated")
        if timer_id:
            self.run_timer(timer_id)  # act now; the worker retries if the partner is unavailable
        return self.get_case(partner, prop.case_id)

    # ================= the engine acts =================

    def run_timer(self, timer_id: str) -> bool:
        """Claim and run one timer. Returns True if it ran successfully."""
        with self.sessions.begin() as s:
            claimed = s.execute(
                update(Timer).where(Timer.id == timer_id, Timer.status == "pending")
                .values(status="running", claimed_at=utcnow())
            ).rowcount
            if not claimed:
                return False
            timer = s.get(Timer, timer_id)
            kind, case_id, attempts = timer.kind, timer.case_id, timer.attempts
        try:
            with self.sessions.begin() as s:
                case = self._lock_case(s, case_id)
                partner = s.get(Partner, case.partner_id)
                if case.state in OPEN:
                    if kind.startswith("execute:"):
                        self._execute(s, partner, case, kind.split(":", 1)[1])
                    elif kind == "followup":
                        self._followup(s, partner, case)
                    elif kind == "escalation_followup" and case.state == "escalated":
                        self._offer_next_steps(s, partner, case, why="no reply from the recipient’s bank")
                s.execute(update(Timer).where(Timer.id == timer_id).values(status="fired"))
            return True
        except Exception as e:  # noqa: BLE001 - any failure is retried with backoff
            log.warning("timer %s (%s) failed: %s", timer_id, kind, e)
            with self.sessions.begin() as s:
                give_up = attempts + 1 >= MAX_TIMER_ATTEMPTS
                s.execute(update(Timer).where(Timer.id == timer_id).values(
                    status="failed" if give_up else "pending", attempts=attempts + 1, last_error=str(e)[:2000],
                    due_at=utcnow() + backoff(attempts),
                ))
                case = s.get(Case, case_id)
                if case and attempts == 0:
                    self._audit(s, case, "system", "action_delayed",
                                "The payment app didn’t respond; retrying automatically", error=str(e)[:300])
                if case and give_up:
                    case.needs_attention = True
                    self._audit(s, case, "system", "action_failed", "Action failed; sent to the support team")
                    self._case_webhook(s, case, "case.needs_attention")
            return False

    def _execute(self, s: Session, partner: Partner, case: Case, kind: str) -> None:
        prop = s.execute(
            select(Proposal).where(Proposal.case_id == case.id, Proposal.kind == kind, Proposal.status == "approved")
        ).scalar_one_or_none()
        if not prop:
            raise NotAllowed(f"No approved '{kind}' proposal for {case.id}")
        adapter = self._adapter(partner)
        user = s.get(User, case.user_id).external_id
        f = self.facts(case)

        if kind == "recover":
            rid = adapter.send_collect_request(
                user, case.id, case.payee_handle, case.amount_paise,
                f"Return of money sent by mistake ({case.id})", key=f"{case.id}:collect",
            )
            ref = adapter.raise_dispute(user, case.id, case.txn_id, case.amount_paise,
                                        "Credited to wrong beneficiary", key=f"{case.id}:dispute")
            case.collect_request_id, case.dispute_ref, case.state = rid, ref, "return_requested"
            self._audit(s, case, "system", "return_requested",
                        fill("Request to return {AMOUNT} sent to {WRONG_HANDLE}", f), request_id=rid)
            self._audit(s, case, "system", "dispute_filed", f"UPI dispute filed: {ref}", dispute_ref=ref)
            self._timer(s, case, "followup", utcnow() + timedelta(seconds=self.settings.followup_seconds))
        elif kind == "escalate":
            ref = adapter.escalate(user, case.id, case.dispute_ref, prop.body, key=f"{case.id}:escalate")
            case.escalation_ref, case.state = ref, "escalated"
            self._audit(s, case, "system", "escalation_sent", f"Escalation sent to the recipient’s bank: {ref}",
                        escalation_ref=ref)
            self._timer(s, case, "escalation_followup",
                        utcnow() + timedelta(seconds=self.settings.escalation_wait_seconds))
        elif kind == "documents":
            self._prepare_documents(s, partner, case)
        prop.status = "executed"
        self._case_webhook(s, case, "case.updated")

    def _followup(self, s: Session, partner: Partner, case: Case) -> None:
        if case.state != "return_requested":
            return
        adapter = self._adapter(partner)
        status = adapter.collect_request_status(case.collect_request_id)
        if status == "paid":
            self._resolve(s, partner, case, actor="recipient")
            return
        if status == "pending":
            adapter.remind_collect_request(case.collect_request_id, key=f"{case.id}:remind:{case.reminders + 1}")
            case.reminders += 1
            self._audit(s, case, "system", "reminder_sent", "Reminder sent to the recipient")
        self._offer_escalation(s, partner, case, why="no reply yet" if status == "pending" else status)

    def _offer_escalation(self, s: Session, partner: Partner, case: Case, why: str) -> None:
        exists = s.execute(select(Proposal.id).where(Proposal.case_id == case.id, Proposal.kind == "escalate")).first()
        if exists:
            return
        self._propose(s, case, "escalate", "Escalate to the recipient’s bank",
                      fill(self.llm.escalation_template(self.facts(case)), self.facts(case)))
        case.state = "awaiting_escalation_approval"
        user = s.get(User, case.user_id).external_id
        self._adapter(partner).notify_user(
            user, case.id, "Your OK is needed",
            f"The recipient hasn’t returned {rupees(case.amount_paise)} ({why}). Approve the escalation to their bank?",
            key=f"{case.id}:notify:escalation",
        )
        self._case_webhook(s, case, "case.action_required")

    def _offer_next_steps(self, s: Session, partner: Partner, case: Case, why: str) -> None:
        if s.execute(select(Proposal.id).where(Proposal.case_id == case.id, Proposal.kind == "documents")).first():
            return
        s.execute(update(Timer).where(Timer.case_id == case.id, Timer.kind == "escalation_followup",
                                      Timer.status == "pending").values(status="cancelled"))
        self._propose(s, case, "documents", "Prepare an Ombudsman complaint and a legal notice", (
            "Draft a complaint to the RBI Ombudsman about your bank’s handling of the dispute, and a legal "
            "notice asking the recipient to repay under Section 72 of the Indian Contract Act. Both are "
            "filled in from this case; you review them and decide whether to send them. Nothing is sent "
            "for you."))
        case.state = "awaiting_next_steps_approval"
        user = s.get(User, case.user_id).external_id
        self._adapter(partner).notify_user(
            user, case.id, "Next steps ready to prepare",
            f"{rupees(case.amount_paise)} is still with the recipient ({why}). We can draft an Ombudsman "
            "complaint and a legal notice for you.",
            key=f"{case.id}:notify:next_steps",
        )
        self._case_webhook(s, case, "case.action_required")

    def _prepare_documents(self, s: Session, partner: Partner, case: Case) -> None:
        events = list(s.execute(select(AuditEvent).where(AuditEvent.case_id == case.id)
                                .order_by(AuditEvent.id)).scalars())
        for d in documents.prepare(case, events, utcnow()):
            s.add(CaseDocument(id=new_id("doc"), case_id=case.id, kind=d.kind, title=d.title,
                               filename=d.filename, body=d.body))
        case.state = "documents_ready"
        self._audit(s, case, "system", "documents_prepared",
                    "Drafted an RBI Ombudsman complaint and a legal notice for you to review")
        user = s.get(User, case.user_id).external_id
        self._adapter(partner).notify_user(user, case.id, "Your drafts are ready",
                                           "Review, fill in your details and send them when you’re ready.",
                                           key=f"{case.id}:notify:documents")
        self._case_webhook(s, case, "case.documents_ready")

    def document(self, partner: Partner, external_user: str, case_id: str, doc_id: str) -> CaseDocument:
        with self.sessions() as s:
            case = s.get(Case, case_id)
            if not case or case.partner_id != partner.id or s.get(User, case.user_id).external_id != external_user:
                raise NotFound(case_id)
            doc = s.get(CaseDocument, doc_id)
            if not doc or doc.case_id != case.id:
                raise NotFound(doc_id)
            s.expunge(doc)
            return doc

    # ================= closing =================

    def _close(self, s: Session, case: Case, state: str, reason: str) -> None:
        case.state, case.closed_reason, case.closed_at = state, reason, utcnow()
        case.needs_attention = False
        s.execute(update(Timer).where(Timer.case_id == case.id, Timer.status == "pending").values(status="cancelled"))
        s.execute(update(Proposal).where(Proposal.case_id == case.id, Proposal.status == "pending")
                  .values(status="withdrawn"))
        self._case_webhook(s, case, f"case.{state}")

    def _resolve(self, s: Session, partner: Partner, case: Case, actor: str) -> None:
        adapter = self._adapter(partner)
        user = s.get(User, case.user_id).external_id
        if case.dispute_ref:
            adapter.withdraw_dispute(case.dispute_ref, "money returned", key=f"{case.id}:withdraw")
        self._audit(s, case, actor, "money_returned", fill("{AMOUNT} returned. Case closed.", self.facts(case)))
        self._close(s, case, "resolved", "money_returned")
        adapter.notify_user(user, case.id, "Money back", f"{rupees(case.amount_paise)} has been returned to you.",
                            key=f"{case.id}:notify:resolved")

    # ================= partner events =================

    def handle_partner_event(self, partner: Partner, event_id: str, event_type: str, data: dict) -> str:
        """Apply a partner event once. Returns 'applied', 'duplicate' or 'ignored'."""
        with self.sessions.begin() as s:
            try:
                with s.begin_nested():
                    s.add(InboundEvent(partner_id=partner.id, event_id=event_id, event_type=event_type))
            except IntegrityError:
                return "duplicate"
            rid = data.get("request_id")
            case = None
            if rid:
                case = s.execute(
                    select(Case).where(Case.partner_id == partner.id, Case.collect_request_id == rid).with_for_update()
                ).scalar_one_or_none()
            elif data.get("escalation_ref"):
                case = s.execute(
                    select(Case).where(Case.partner_id == partner.id, Case.escalation_ref == data["escalation_ref"])
                    .with_for_update()
                ).scalar_one_or_none()
            elif data.get("dispute_ref"):
                case = s.execute(
                    select(Case).where(Case.partner_id == partner.id, Case.dispute_ref == data["dispute_ref"])
                    .with_for_update()
                ).scalar_one_or_none()
            if not case or case.state not in OPEN:
                return "ignored"

            if event_type == "collect_request.paid":
                self._resolve(s, partner, case, actor="recipient")
            elif event_type in ("collect_request.declined", "collect_request.expired"):
                word = event_type.split(".")[1]
                self._audit(s, case, "recipient" if word == "declined" else "partner", f"request_{word}",
                            f"The recipient’s request was {word}")
                if case.state == "return_requested":
                    s.execute(update(Timer).where(Timer.case_id == case.id, Timer.kind == "followup",
                                                  Timer.status == "pending").values(status="cancelled"))
                    self._offer_escalation(s, partner, case, why=word)
            elif event_type == "dispute.updated":
                status = str(data.get("status", ""))
                self._audit(s, case, "partner", "dispute_updated", f"Dispute update: {status}", status=status)
                if status == "resolved_credited":
                    self._resolve(s, partner, case, actor="partner")
                elif status == "rejected":
                    self._audit(s, case, "partner", "dispute_rejected", "Your bank closed the UPI dispute without a refund",
                                status=status)
                    if case.state == "escalated":
                        self._offer_next_steps(s, partner, case, why="the dispute was closed without a refund")
            elif event_type == "escalation.updated":
                status = str(data.get("status", ""))
                if status == "reversed":
                    self._resolve(s, partner, case, actor="partner")
                elif status == "refused":
                    self._audit(s, case, "partner", "escalation_refused",
                                "The recipient’s bank couldn’t recover the money", status=status,
                                reason=str(data.get("reason", ""))[:300])
                    if case.state == "escalated":
                        self._offer_next_steps(s, partner, case, why="the recipient’s bank couldn’t recover it")
                else:
                    self._audit(s, case, "partner", "escalation_updated", f"Escalation update: {status}",
                                status=status)
            else:
                return "ignored"
            return "applied"
