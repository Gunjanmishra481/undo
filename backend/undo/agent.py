"""The agent: understand the message, find the slip, explain it. Built as a LangGraph graph.

The agent only reads. It returns a proposal; it cannot send anything.
"""
from __future__ import annotations

from typing import TypedDict

from langgraph.graph import END, StateGraph

from .db import Database
from .llm import OfflineLLM, fill
from .slip_finder import Slip, find_slips


class AgentState(TypedDict, total=False):
    message: str
    amount_paise: int | None
    wants_recovery: bool
    slip: Slip | None
    alternatives: int
    facts: dict
    explanation: str


def build_agent(db: Database, llm: OfflineLLM):
    def understand(state: AgentState) -> AgentState:
        parsed = llm.parse(state["message"])
        return {"amount_paise": parsed["amount_paise"], "wants_recovery": parsed["wants_recovery"]}

    def find(state: AgentState) -> AgentState:
        slips = find_slips(db, amount_paise=state.get("amount_paise"))
        if not slips:
            return {"slip": None, "alternatives": 0}
        return {"slip": slips[0], "alternatives": len(slips) - 1, "facts": slips[0].facts()}

    def explain(state: AgentState) -> AgentState:
        facts = state["facts"]
        return {"explanation": fill(llm.explain_template(facts), facts)}

    def not_found(state: AgentState) -> AgentState:
        if not state.get("wants_recovery"):
            text = (
                "I help get back money sent to the wrong number. "
                "Tell me what happened, for example: “I sent ₹500 to the wrong number.”"
            )
        else:
            text = (
                "I couldn’t find a recent payment that looks like a slip. "
                "Which payment was it? You can pick it from your history."
            )
        return {"explanation": text}

    graph = StateGraph(AgentState)
    graph.add_node("understand", understand)
    graph.add_node("find", find)
    graph.add_node("explain", explain)
    graph.add_node("not_found", not_found)
    graph.set_entry_point("understand")
    graph.add_conditional_edges(
        "understand", lambda s: "find" if s.get("wants_recovery") or s.get("amount_paise") else "not_found"
    )
    graph.add_conditional_edges("find", lambda s: "explain" if s.get("slip") else "not_found")
    graph.add_edge("explain", END)
    graph.add_edge("not_found", END)
    return graph.compile()
