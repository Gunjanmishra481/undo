"""The ops console's backend: what a partner's support staff can see and do.

Staff can read everything for their own partner, add notes, retry stuck actions and
close cases. They can never approve a money action for a user: that tap stays with the user.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, or_, select, update

from .engine import OPEN, Engine, NotAllowed, NotFound
from .models import Case, FraudReport, Partner, Timer, User, WebhookDelivery, utcnow
from .money import mask_handle, rupees
from .runtime import WebhookSender

CLOSE_OUTCOMES = {"resolved_offline": "resolved", "closed_by_support": "cancelled"}
FRAUD_STATUSES = ("open", "in_review", "closed")


class Forbidden(Exception):
    pass


class OpsService:
    def __init__(self, engine: Engine, sender: WebhookSender) -> None:
        self.engine = engine
        self.sender = sender

    # ---------- overview ----------

    def summary(self, partner: Partner) -> dict:
        with self.engine.sessions() as s:
            by_state = dict(
                s.execute(select(Case.state, func.count()).where(Case.partner_id == partner.id).group_by(Case.state)).all()
            )
            recovered = s.execute(
                select(func.coalesce(func.sum(Case.amount_paise), 0))
                .where(Case.partner_id == partner.id, Case.state == "resolved", Case.closed_reason == "money_returned")
            ).scalar_one()
            attention = s.execute(
                select(func.count()).where(Case.partner_id == partner.id, Case.needs_attention.is_(True))
            ).scalar_one()
            fraud_open = s.execute(
                select(func.count()).where(FraudReport.partner_id == partner.id, FraudReport.status != "closed")
            ).scalar_one()
            failed_hooks = s.execute(
                select(func.count()).where(WebhookDelivery.partner_id == partner.id, WebhookDelivery.status == "failed")
            ).scalar_one()
            oldest = s.execute(
                select(func.min(Case.created_at)).where(Case.partner_id == partner.id, Case.state.in_(OPEN))
            ).scalar_one()
        closed = by_state.get("resolved", 0) + by_state.get("cancelled", 0)
        return {
            "open": sum(by_state.get(k, 0) for k in OPEN),
            "by_state": by_state,
            "needs_attention": attention,
            "fraud_open": fraud_open,
            "failed_webhooks": failed_hooks,
            "recovered": rupees(int(recovered)),
            "recovery_rate": round(by_state.get("resolved", 0) / closed, 3) if closed else None,
            "oldest_open_hours": round((utcnow() - oldest).total_seconds() / 3600, 1) if oldest else None,
        }

    # ---------- cases ----------

    def list_cases(self, partner: Partner, state: str | None = None, q: str | None = None,
                   attention: bool = False, limit: int = 50, offset: int = 0) -> dict:
        with self.engine.sessions() as s:
            query = (select(Case, User.external_id).join(User, User.id == Case.user_id)
                     .where(Case.partner_id == partner.id))
            if state == "open":
                query = query.where(Case.state.in_(OPEN))
            elif state:
                query = query.where(Case.state == state)
            if attention:
                query = query.where(Case.needs_attention.is_(True))
            if q:
                term = q.strip()
                query = query.where(or_(Case.id == term.upper(), Case.txn_id == term, User.external_id == term,
                                        Case.dispute_ref == term, Case.collect_request_id == term))
            total = s.execute(select(func.count()).select_from(query.subquery())).scalar_one()
            rows = s.execute(query.order_by(Case.needs_attention.desc(), Case.created_at.desc())
                             .limit(min(limit, 200)).offset(offset)).all()
            now = utcnow()
            return {
                "total": total,
                "cases": [
                    {"id": c.id, "state": c.state, "user_id": uid, "amount": rupees(c.amount_paise),
                     "wrong_handle": mask_handle(c.payee_handle), "created_at": c.created_at.isoformat(),
                     "age_hours": round((now - c.created_at).total_seconds() / 3600, 1),
                     "needs_attention": c.needs_attention, "reminders": c.reminders}
                    for c, uid in rows
                ],
            }

    def case_detail(self, partner: Partner, case_id: str) -> dict:
        with self.engine.sessions() as s:
            case = s.get(Case, case_id)
            if not case or case.partner_id != partner.id:
                raise NotFound(case_id)
            view = self.engine.view(s, case)
            view["user_id"] = s.get(User, case.user_id).external_id
            view["timers"] = [
                {"id": t.id, "kind": t.kind, "status": t.status, "due_at": t.due_at.isoformat(),
                 "attempts": t.attempts, "last_error": t.last_error}
                for t in s.execute(select(Timer).where(Timer.case_id == case_id).order_by(Timer.created_at)).scalars()
            ]
            hooks = s.execute(
                select(WebhookDelivery).where(WebhookDelivery.partner_id == partner.id)
                .order_by(WebhookDelivery.created_at.desc()).limit(500)
            ).scalars()
            view["webhooks"] = [
                {"id": w.id, "type": w.event_type, "status": w.status, "attempts": w.attempts,
                 "last_error": w.last_error, "created_at": w.created_at.isoformat()}
                for w in hooks if (w.payload or {}).get("case_id") == case_id
            ]
            return view

    def _open_case_for(self, s, partner: Partner, case_id: str) -> Case:
        case = self.engine._lock_case(s, case_id)  # noqa: SLF001
        if case.partner_id != partner.id:
            raise NotFound(case_id)
        return case

    def add_note(self, partner: Partner, staff: str, case_id: str, text: str) -> dict:
        with self.engine.sessions.begin() as s:
            case = self._open_case_for(s, partner, case_id)
            self.engine._audit(s, case, "staff", "note", text, staff=staff)  # noqa: SLF001
        return self.case_detail(partner, case_id)

    def retry(self, partner: Partner, staff: str, case_id: str) -> dict:
        with self.engine.sessions.begin() as s:
            case = self._open_case_for(s, partner, case_id)
            if case.state not in OPEN:
                raise NotAllowed(f"Case is {case.state}")
            ids = s.execute(select(Timer.id).where(Timer.case_id == case_id, Timer.status == "failed")).scalars().all()
            if not ids:
                raise NotAllowed("Nothing to retry")
            s.execute(update(Timer).where(Timer.id.in_(ids))
                      .values(status="pending", attempts=0, due_at=utcnow(), last_error=None))
            case.needs_attention = False
            self.engine._audit(s, case, "staff", "retried", "Support retried the failed action", staff=staff)  # noqa: SLF001
        for tid in ids:
            self.engine.run_timer(tid)
        return self.case_detail(partner, case_id)

    def close(self, partner: Partner, staff: str, role: str, case_id: str, outcome: str, note: str) -> dict:
        if role != "admin":
            raise Forbidden("Only admins can close cases")
        if outcome not in CLOSE_OUTCOMES:
            raise NotAllowed(f"Outcome must be one of {sorted(CLOSE_OUTCOMES)}")
        with self.engine.sessions.begin() as s:
            case = self._open_case_for(s, partner, case_id)
            if case.state not in OPEN:
                raise NotAllowed(f"Case is already {case.state}")
            if outcome == "resolved_offline" and case.dispute_ref:
                self.engine._adapter(partner).withdraw_dispute(  # noqa: SLF001
                    case.dispute_ref, "resolved by support", key=f"{case.id}:withdraw")
            self.engine._audit(s, case, "staff", "closed_by_staff",  # noqa: SLF001
                               f"Closed by support ({outcome.replace('_', ' ')}): {note}", staff=staff)
            self.engine._close(s, case, CLOSE_OUTCOMES[outcome], outcome)  # noqa: SLF001
        return self.case_detail(partner, case_id)

    # ---------- fraud reports ----------

    def fraud_reports(self, partner: Partner, status: str | None = None) -> list[dict]:
        with self.engine.sessions() as s:
            q = (select(FraudReport, User.external_id).join(User, User.id == FraudReport.user_id)
                 .where(FraudReport.partner_id == partner.id).order_by(FraudReport.created_at.desc()).limit(200))
            if status:
                q = q.where(FraudReport.status == status)
            return [self._fraud_row(r, uid) for r, uid in s.execute(q).all()]

    @staticmethod
    def _fraud_row(r: FraudReport, uid: str) -> dict[str, Any]:
        return {"id": r.id, "user_id": uid, "message": r.message, "status": r.status, "assigned_to": r.assigned_to,
                "resolution": r.resolution, "created_at": r.created_at.isoformat(),
                "age_minutes": int((utcnow() - r.created_at) / timedelta(minutes=1))}

    def update_fraud(self, partner: Partner, staff: str, report_id: str, status: str, resolution: str | None) -> dict:
        if status not in FRAUD_STATUSES:
            raise NotAllowed(f"Status must be one of {FRAUD_STATUSES}")
        with self.engine.sessions.begin() as s:
            r = s.get(FraudReport, report_id)
            if not r or r.partner_id != partner.id:
                raise NotFound(report_id)
            r.status, r.assigned_to = status, staff
            if resolution:
                r.resolution = resolution
            uid = s.get(User, r.user_id).external_id
            return self._fraud_row(r, uid)

    # ---------- webhooks ----------

    def webhooks(self, partner: Partner, status: str | None = None) -> list[dict]:
        with self.engine.sessions() as s:
            q = (select(WebhookDelivery).where(WebhookDelivery.partner_id == partner.id)
                 .order_by(WebhookDelivery.created_at.desc()).limit(200))
            if status:
                q = q.where(WebhookDelivery.status == status)
            return [
                {"id": w.id, "type": w.event_type, "status": w.status, "attempts": w.attempts,
                 "last_error": w.last_error, "case_id": (w.payload or {}).get("case_id"),
                 "created_at": w.created_at.isoformat(),
                 "delivered_at": w.delivered_at.isoformat() if w.delivered_at else None}
                for w in s.execute(q).scalars()
            ]

    def redeliver(self, partner: Partner, delivery_id: str) -> dict:
        with self.engine.sessions.begin() as s:
            w = s.get(WebhookDelivery, delivery_id)
            if not w or w.partner_id != partner.id:
                raise NotFound(delivery_id)
            if w.status == "delivered":
                raise NotAllowed("Already delivered")
            w.status, w.attempts, w.next_attempt_at, w.last_error = "pending", 0, utcnow(), None
        ok = self.sender.deliver(delivery_id)
        return {"id": delivery_id, "delivered": ok}
