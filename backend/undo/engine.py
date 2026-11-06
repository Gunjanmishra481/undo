"""The case engine: the only code that sends anything, and only for approved proposals.

States:  awaiting_approval -> return_requested -> awaiting_escalation_approval -> escalated
         any open state -> resolved (recipient returned the money)
         awaiting_approval -> cancelled (user declined)
"""
from __future__ import annotations

import json
import secrets
from typing import Protocol

from .agent import build_agent
from .db import Database, now_iso
from .llm import OfflineLLM, fill
from .money import mask_phone, rupees

OPEN_STATES = ("awaiting_approval", "return_requested", "awaiting_escalation_approval", "escalated")
MAX_REMINDERS = 2


class NotAllowed(Exception):
    """Raised when an action is attempted without the approval it needs."""


class Orchestrator(Protocol):
    def case_opened(self, case_id: str) -> None: ...
    def approved(self, proposal: dict) -> None: ...
    def resolved(self, case_id: str) -> None: ...


class Engine:
    def __init__(self, db: Database, llm: OfflineLLM, payments, disputes, public_url: str) -> None:
        self.db = db
        self.llm = llm
        self.payments = payments
        self.disputes = disputes
        self.public_url = public_url.rstrip("/")
        self.orchestrator: Orchestrator | None = None
        self.agent = build_agent(db, llm)

    # ---------- reading ----------

    def facts(self, case: dict) -> dict:
        p = self.db.one("SELECT * FROM payments WHERE id = ?", case["payment_id"])
        c = self.db.one("SELECT * FROM contacts WHERE id = ?", case["intended_contact_id"])
        return {
            "case_id": case["id"],
            "payment_id": p["id"],
            "amount_paise": p["amount_paise"],
            "paid_at": p["created_at"],
            "wrong_phone": p["payee_phone"],
            "wrong_name": p["payee_name"],
            "intended_name": c["name"],
            "intended_relation": c["relation"],
            "intended_phone": c["phone"],
            "slip_kind": case["slip_kind"],
            "dispute_ref": case.get("dispute_ref") or "",
        }

    def view(self, case_id: str) -> dict:
        case = self.db.one("SELECT * FROM cases WHERE id = ?", case_id)
        if not case:
            raise KeyError(case_id)
        f = self.facts(case)
        proposals = self.db.all(
            "SELECT id, kind, title, body, status, created_at, decided_at FROM proposals"
            " WHERE case_id = ? ORDER BY created_at", case_id,
        )
        events = self.db.all(
            "SELECT seq, ts, actor, kind, summary, detail FROM audit_events WHERE case_id = ? ORDER BY seq",
            case_id,
        )
        for e in events:
            e["detail"] = json.loads(e["detail"])
        return {
            "id": case["id"],
            "state": case["state"],
            "created_at": case["created_at"],
            "user_message": case["user_message"],
            "explanation": case["explanation"],
            "amount": rupees(f["amount_paise"]),
            "wrong_number": mask_phone(f["wrong_phone"]),
            "wrong_name": f["wrong_name"].title(),
            "intended_number": mask_phone(f["intended_phone"]),
            "intended_name": f["intended_name"],
            "intended_relation": f["intended_relation"],
            "slip_kind": case["slip_kind"],
            "recipient_url": f"{self.public_url}/r/{case['recipient_token']}",
            "return_link_url": case["return_link_url"],
            "dispute_ref": case["dispute_ref"],
            "followups": case["followups"],
            "proposals": proposals,
            "events": events,
        }

    def recent_payments(self) -> list[dict]:
        rows = self.db.all("SELECT * FROM payments ORDER BY created_at DESC LIMIT 10")
        names = {c["phone"]: c for c in self.db.all("SELECT * FROM contacts")}
        return [
            {
                "id": r["id"],
                "created_at": r["created_at"],
                "amount": rupees(r["amount_paise"]),
                "to": names[r["payee_phone"]]["name"] if r["payee_phone"] in names else r["payee_name"].title(),
                "number": mask_phone(r["payee_phone"]),
                "note": r["note"],
            }
            for r in rows
        ]

    # ---------- the agent proposes ----------

    def open_case(self, message: str) -> dict:
        result = self.agent.invoke({"message": message})
        slip = result.get("slip")
        if not slip:
            return {"case": None, "reply": result["explanation"]}

        existing = self.db.one(
            "SELECT id FROM cases WHERE payment_id = ? AND state IN (%s)" % ",".join("?" * len(OPEN_STATES)),
            slip.payment["id"], *OPEN_STATES,
        )
        if existing:
            return {"case": self.view(existing["id"]), "reply": "You already have an open case for this payment."}

        case_id = "UD-" + str(secrets.randbelow(9000) + 1000)
        while self.db.one("SELECT 1 FROM cases WHERE id = ?", case_id):
            case_id = "UD-" + str(secrets.randbelow(9000) + 1000)
        facts = dict(slip.facts(), case_id=case_id)

        with self.db.tx() as c:
            c.execute(
                "INSERT INTO cases (id, created_at, user_message, payment_id, intended_contact_id, slip_kind,"
                " explanation, state, recipient_token) VALUES (?,?,?,?,?,?,?,?,?)",
                (case_id, now_iso(), message, slip.payment["id"], slip.contact["id"], slip.kind,
                 result["explanation"], "awaiting_approval", secrets.token_urlsafe(12)),
            )
        self.db.audit(case_id, "user", "case_opened", "Asked for help", message=message)
        self.db.audit(
            case_id, "agent", "payment_matched",
            fill("Matched {AMOUNT} to {WRONG_NUMBER} at {TIME}", facts),
            payment_id=slip.payment["id"], slip=slip.kind, positions=slip.positions,
            intended=mask_phone(slip.contact["phone"]), other_candidates=result.get("alternatives", 0),
        )
        self._propose(
            case_id, "recover",
            "Ask for the money back and raise a UPI dispute",
            fill(
                "Send {WRONG_NAME} a one-tap request to return {AMOUNT}, with up to two reminders, "
                "and file a UPI dispute with the payment as evidence.", facts,
            ),
        )
        if self.orchestrator:
            self.orchestrator.case_opened(case_id)
        return {"case": self.view(case_id), "reply": result["explanation"]}

    def _propose(self, case_id: str, kind: str, title: str, body: str) -> str:
        pid = "pr_" + secrets.token_hex(4)
        with self.db.tx() as c:
            c.execute(
                "INSERT INTO proposals (id, case_id, kind, title, body, status, created_at) VALUES (?,?,?,?,?,?,?)",
                (pid, case_id, kind, title, body, "pending", now_iso()),
            )
        self.db.audit(case_id, "agent", "proposed", title, proposal_id=pid, proposal_kind=kind)
        return pid

    # ---------- the user decides ----------

    def approve(self, proposal_id: str) -> dict:
        prop = self._pending(proposal_id)
        with self.db.tx() as c:
            c.execute("UPDATE proposals SET status='approved', decided_at=? WHERE id=?", (now_iso(), proposal_id))
        self.db.audit(prop["case_id"], "user", "approved", f"Approved: {prop['title']}", proposal_id=proposal_id)
        prop["status"] = "approved"
        if self.orchestrator:
            self.orchestrator.approved(prop)
        else:
            self.execute(prop["case_id"], prop["kind"])
        return self.view(prop["case_id"])

    def reject(self, proposal_id: str) -> dict:
        prop = self._pending(proposal_id)
        with self.db.tx() as c:
            c.execute("UPDATE proposals SET status='rejected', decided_at=? WHERE id=?", (now_iso(), proposal_id))
            if prop["kind"] == "recover":
                c.execute("UPDATE cases SET state='cancelled', closed_at=? WHERE id=?", (now_iso(), prop["case_id"]))
            else:
                c.execute("UPDATE cases SET state='return_requested' WHERE id=?", (prop["case_id"],))
        self.db.audit(prop["case_id"], "user", "rejected", f"Declined: {prop['title']}", proposal_id=proposal_id)
        if prop["kind"] == "recover" and self.orchestrator:
            self.orchestrator.resolved(prop["case_id"])
        return self.view(prop["case_id"])

    def _pending(self, proposal_id: str) -> dict:
        prop = self.db.one("SELECT * FROM proposals WHERE id = ?", proposal_id)
        if not prop:
            raise KeyError(proposal_id)
        if prop["status"] != "pending":
            raise NotAllowed(f"Proposal is already {prop['status']}")
        return prop

    # ---------- the engine acts (approved proposals only) ----------

    def execute(self, case_id: str, kind: str) -> dict:
        prop = self.db.one(
            "SELECT * FROM proposals WHERE case_id = ? AND kind = ? AND status = 'approved'", case_id, kind
        )
        if not prop:
            raise NotAllowed(f"No approved '{kind}' proposal for {case_id}")
        case = self.db.one("SELECT * FROM cases WHERE id = ?", case_id)
        if case["state"] not in OPEN_STATES:
            return self.view(case_id)
        f = self.facts(case)

        if kind == "recover":
            recipient_url = f"{self.public_url}/r/{case['recipient_token']}"
            link = self.payments.create_return_link(case_id, f["amount_paise"], recipient_url)
            ref = self.disputes.file(case_id, f["payment_id"], f["amount_paise"])
            with self.db.tx() as c:
                c.execute(
                    "UPDATE cases SET state='return_requested', return_link_id=?, return_link_url=?, dispute_ref=? WHERE id=?",
                    (link.link_id, link.url, ref, case_id),
                )
            self.db.audit(case_id, "system", "return_requested",
                          fill("Return request for {AMOUNT} sent to {WRONG_NUMBER}", f), link_id=link.link_id)
            self.db.audit(case_id, "system", "dispute_filed", f"UPI dispute filed: {ref}", dispute_ref=ref)

        elif kind == "escalate":
            with self.db.tx() as c:
                c.execute("UPDATE cases SET state='escalated' WHERE id=?", (case_id,))
            self.db.audit(case_id, "system", "escalation_sent",
                          "Escalation sent to the beneficiary bank (simulated in the demo)")

        with self.db.tx() as c:
            c.execute("UPDATE proposals SET status='executed' WHERE id=?", (prop["id"],))
        return self.view(case_id)

    def followup(self, case_id: str) -> dict:
        """Called by the timer. Sends one reminder (covered by the 'recover' approval)
        and drafts an escalation that needs a new approval."""
        case = self.db.one("SELECT * FROM cases WHERE id = ?", case_id)
        if not case or case["state"] != "return_requested":
            return self.view(case_id) if case else {}
        if self.check_returned(case_id):
            return self.view(case_id)
        f = self.facts(case)
        if case["followups"] < MAX_REMINDERS:
            reminder = fill(self.llm.followup_template(f), f, link=case["return_link_url"] or "")
            with self.db.tx() as c:
                c.execute("UPDATE cases SET followups = followups + 1 WHERE id=?", (case_id,))
            self.db.audit(case_id, "system", "reminder_sent", "Reminder sent to the recipient", message=reminder)
        if not self.db.one("SELECT 1 FROM proposals WHERE case_id=? AND kind='escalate'", case_id):
            draft = fill(self.llm.escalation_template(f), f)
            self._propose(case_id, "escalate", "Escalate to the recipient’s bank", draft)
            with self.db.tx() as c:
                c.execute("UPDATE cases SET state='awaiting_escalation_approval' WHERE id=?", (case_id,))
        return self.view(case_id)

    # ---------- the recipient ----------

    def recipient_view(self, token: str) -> dict:
        case = self.db.one("SELECT * FROM cases WHERE recipient_token = ?", token)
        if not case:
            raise KeyError(token)
        f = self.facts(case)
        return {
            "amount": rupees(f["amount_paise"]),
            "sent_on": f["paid_at"],
            "case_id": case["id"],
            "state": case["state"],
            "requested": case["state"] in ("return_requested", "awaiting_escalation_approval", "escalated"),
            "returned": case["state"] == "resolved",
            "pay_url": case["return_link_url"] if self.payments.name != "stub" else None,
        }

    def recipient_return(self, token: str) -> dict:
        case = self.db.one("SELECT * FROM cases WHERE recipient_token = ?", token)
        if not case:
            raise KeyError(token)
        if case["state"] not in ("return_requested", "awaiting_escalation_approval", "escalated"):
            raise NotAllowed("No return has been requested for this payment")
        if self.payments.name == "stub":
            self.payments.mark_paid(case["return_link_id"])
        self.check_returned(case["id"])
        return self.recipient_view(token)

    def check_returned(self, case_id: str) -> bool:
        case = self.db.one("SELECT * FROM cases WHERE id = ?", case_id)
        if not case or not case["return_link_id"] or case["state"] == "resolved":
            return bool(case and case["state"] == "resolved")
        if not self.payments.is_paid(case["return_link_id"]):
            return False
        f = self.facts(case)
        with self.db.tx() as c:
            c.execute("UPDATE cases SET state='resolved', closed_at=? WHERE id=?", (now_iso(), case_id))
            c.execute("UPDATE proposals SET status='withdrawn' WHERE case_id=? AND status='pending'", (case_id,))
        if case["dispute_ref"]:
            self.disputes.close(case["dispute_ref"], "money returned")
        self.db.audit(case_id, "recipient", "money_returned", fill("{AMOUNT} returned. Case closed.", f))
        if self.orchestrator:
            self.orchestrator.resolved(case_id)
        return True
