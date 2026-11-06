"""The agent: understand the message, find the slip, explain it. Built as a LangGraph graph.

The agent only reads (through the partner adapter) and returns a finding. It cannot act.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from .llm import OfflineLLM, fill
from .partners.base import PartnerAdapter
from .slip import Slip, find_slips


class AgentState(TypedDict, total=False):
    adapter: Any  # the user's partner adapter (read-only use)
    user: str
    message: str
    amount_paise: int | None
    wants_recovery: bool
    fraud: bool
    slip: Slip | None
    alternatives: int
    facts: dict
    explanation: str
    outcome: str  # "slip" | "fraud" | "not_found" | "off_topic"


def facts_for(slip: Slip) -> dict:
    return {
        "txn_id": slip.payment.txn_id,
        "amount_paise": slip.payment.amount_paise,
        "paid_at": slip.payment.paid_at,
        "payee_handle": slip.payment.payee_handle,
        "payee_name": slip.payment.payee_name,
        "intended_handle": slip.payee.handle,
        "intended_name": slip.payee.name,
        "intended_label": slip.payee.label,
        "slip_kind": slip.kind,
        "positions": list(slip.positions),
    }


def build_agent(llm: OfflineLLM, adapter_for_user, lookback_days: int):
    """adapter_for_user(state) -> PartnerAdapter for that user's partner."""

    def understand(state: AgentState) -> AgentState:
        p = llm.parse(state["message"])
        return {"amount_paise": p["amount_paise"], "wants_recovery": p["wants_recovery"], "fraud": p["fraud"]}

    def route(state: AgentState) -> str:
        if state.get("fraud"):
            return "fraud"
        return "find" if state.get("wants_recovery") or state.get("amount_paise") else "off_topic"

    def find(state: AgentState) -> AgentState:
        adapter: PartnerAdapter = adapter_for_user(state)
        since = datetime.now(timezone.utc) - timedelta(days=lookback_days)
        slips = find_slips(adapter.recent_payments(state["user"], since), adapter.saved_payees(state["user"]),
                           state.get("amount_paise"))
        if not slips:
            return {"slip": None, "alternatives": 0}
        return {"slip": slips[0], "alternatives": len(slips) - 1, "facts": facts_for(slips[0])}

    def explain(state: AgentState) -> AgentState:
        return {"explanation": fill(llm.explain_template(state["facts"]), state["facts"]), "outcome": "slip"}

    def fraud(state: AgentState) -> AgentState:
        return {
            "outcome": "fraud",
            "explanation": (
                "This sounds like fraud rather than a typo, so I’m handing it to a person on the support team now. "
                "Please also call the national cyber-fraud helpline 1930 or report at cybercrime.gov.in, "
                "as quickly as you can: the first hours matter most. Never share an OTP or PIN with anyone."
            ),
        }

    def not_found(state: AgentState) -> AgentState:
        return {
            "outcome": "not_found",
            "explanation": "I couldn’t find a recent payment that looks like a slip. Which payment was it? "
                           "You can pick it from your history.",
        }

    def off_topic(state: AgentState) -> AgentState:
        return {
            "outcome": "off_topic",
            "explanation": "I help get back money sent to the wrong number or UPI ID. Tell me what happened, "
                           "for example: “I sent ₹500 to the wrong number.”",
        }

    g = StateGraph(AgentState)
    for name, fn in [("understand", understand), ("find", find), ("explain", explain),
                     ("fraud", fraud), ("not_found", not_found), ("off_topic", off_topic)]:
        g.add_node(name, fn)
    g.set_entry_point("understand")
    g.add_conditional_edges("understand", route)
    g.add_conditional_edges("find", lambda s: "explain" if s.get("slip") else "not_found")
    for end in ("explain", "fraud", "not_found", "off_topic"):
        g.add_edge(end, END)
    return g.compile()
