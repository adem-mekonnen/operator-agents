"""Build the Market Week five-agent Operator StateGraph."""
from __future__ import annotations

from functools import partial
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from operator_agent.graph.nodes import (
    approval_node,
    conversation_node,
    drafter_node,
    execute_node,
    lead_node,
    operations_node,
    policy_node,
    research_node,
)
from operator_agent.graph.state import OperatorState
from operator_agent.registry_loader import LoadedRegistry


def _route_from_lead(state: dict[str, Any]) -> str:
    route_to = (state.get("lead_decision") or {}).get("route_to") or "research"
    if route_to == "lead":
        return END
    if route_to in ("research", "drafter", "conversation", "operations"):
        return route_to
    return "research"


def _route_from_policy(state: dict[str, Any]) -> str:
    pd = state.get("policy_decision") or {}
    if not pd.get("allowed"):
        return END
    return "execute"


def build_graph(registry: LoadedRegistry, checkpointer: Any | None = None):
    g = StateGraph(OperatorState)

    g.add_node("lead", partial(lead_node, registry=registry))
    g.add_node("research", partial(research_node, registry=registry))
    g.add_node("drafter", partial(drafter_node, registry=registry))
    g.add_node("conversation", partial(conversation_node, registry=registry))
    g.add_node("operations", partial(operations_node, registry=registry))
    g.add_node("policy", partial(policy_node, registry=registry))
    g.add_node("approval", approval_node)
    g.add_node("execute", execute_node)

    g.add_edge(START, "lead")
    g.add_conditional_edges(
        "lead",
        _route_from_lead,
        {
            "research": "research",
            "drafter": "drafter",
            "conversation": "conversation",
            "operations": "operations",
            END: END,
        },
    )
    g.add_edge("research", "drafter")
    g.add_edge("drafter", "policy")
    g.add_edge("conversation", "policy")
    g.add_edge("operations", "policy")
    g.add_conditional_edges(
        "policy",
        _route_from_policy,
        {"execute": "execute", END: END},
    )
    g.add_edge("execute", END)

    return g.compile(checkpointer=checkpointer or MemorySaver())
