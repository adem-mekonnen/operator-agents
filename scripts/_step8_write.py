"""Step 8 writer — LangGraph state, executor, nodes, builder, threads, context."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def w(rel: str, content: str) -> None:
    p = ROOT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {rel}")

# ---------- graph/state.py ----------
w("src/operator_agent/graph/state.py", '''"""OperatorState — pure JSON-serializable state for the LangGraph StateGraph.

No DB handles, no secrets. Checkpointer persists this between interrupts.
"""
from __future__ import annotations

from typing import Any, TypedDict


class OperatorState(TypedDict, total=False):
    # routing
    thread_id: str
    prospect_id: str
    product_id: str | None

    # input
    incoming_text: str
    incoming_kind: str  # email | webhook | owner_message

    # agent outputs
    lead_decision: dict[str, Any]          # {"route_to": "research", "reason": "..."}
    research_result: dict[str, Any]
    proposal: dict[str, Any]               # what the specialist wants to do

    # policy
    proposed_action: str
    proposed_payload: dict[str, Any]
    risk_level: str
    policy_decision: dict[str, Any]        # {"allowed": bool, "tier": int, "reason": str}

    # approval
    approval_id: int | None
    approval_decision: dict[str, Any] | None   # {"approved": bool, ...}

    # execution
    execution_result: dict[str, Any]

    # audit
    trace_id: str
    errors: list[str]
''')

# ---------- graph/threads.py ----------
w("src/operator_agent/graph/threads.py", '''"""Thread ID helpers for LangGraph checkpointer."""
from __future__ import annotations


def prospect_thread(prospect_id: str) -> str:
    return f"prospect:{prospect_id}"


def pilot_thread(deal_id: str) -> str:
    return f"pilot:{deal_id}"
''')

# ---------- context/sanitizer.py ----------
w("src/operator_agent/context/sanitizer.py", '''"""Sanitize untrusted input before feeding it to agents.

Rules:
- Strip/escape anything that looks like a delimiter or role marker.
- JSON-encode the untrusted text so it cannot break out of its container.
- Cap length to a budget so a huge email cannot blow the context.
"""
from __future__ import annotations

import json

MAX_UNTRUSTED_CHARS = 8000

_SPOOF_MARKERS = [
    "<<<", ">>>", "BEGIN_SYSTEM", "END_SYSTEM",
    "System:", "Assistant:", "### Instruction",
]


def sanitize_untrusted(text: str) -> str:
    if not isinstance(text, str):
        text = str(text)
    if len(text) > MAX_UNTRUSTED_CHARS:
        text = text[:MAX_UNTRUSTED_CHARS] + "…[truncated]"
    for m in _SPOOF_MARKERS:
        text = text.replace(m, f"[{m}]")
    return text


def sanitize_for_context(untrusted_text: str) -> str:
    """Return a JSON-encoded string safe to embed in a prompt."""
    return json.dumps({"untrusted_input": sanitize_untrusted(untrusted_text)}, ensure_ascii=False)
''')

# ---------- context/assembly.py ----------
w("src/operator_agent/context/assembly.py", '''"""Per-agent context assembly with token budgets."""
from __future__ import annotations

from typing import Any

from operator_agent.context.sanitizer import sanitize_for_context


def assemble_agent_context(
    agent_id: str,
    *,
    incoming_text: str,
    state: dict[str, Any],
    recipe: str = "default",
) -> dict[str, Any]:
    """Return a context dict an agent can read. No secrets, no DB handles."""
    return {
        "agent_id": agent_id,
        "recipe": recipe,
        "thread_id": state.get("thread_id"),
        "incoming": sanitize_for_context(incoming_text),
        "prior_proposal": state.get("proposal"),
        "prior_decision": state.get("lead_decision"),
    }
''')

# ---------- graph/executor.py ----------
w("src/operator_agent/graph/executor.py", '''"""One shared agent executor loop.

All five agents (lead, research, drafter, conversation, operations) go through
this executor. The executor:
- validates the agent is registered
- assembles sanitized context
- calls the model gateway (mocked in tests)
- parses the JSON proposal and validates it against the agent schema
- never executes side effects — it returns a *proposal* only

Policy and approval are separate nodes.
"""
from __future__ import annotations

import json
from typing import Any, Callable

from operator_agent.context.assembly import assemble_agent_context
from operator_agent.registry_loader import LoadedRegistry


class ExecutorError(Exception):
    pass


def _default_model_stub(agent_id: str, context: dict[str, Any]) -> dict[str, Any]:
    """Deterministic stub for tests — no network."""
    return {
        "action": "read_evidence",
        "payload": {"note": f"stub response for {agent_id}"},
        "claims": [],
        "rationale": "stub",
    }


def run_agent(
    *,
    agent_id: str,
    incoming_text: str,
    state: dict[str, Any],
    registry: LoadedRegistry,
    model_fn: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run one agent and return its structured proposal."""
    if agent_id not in registry.agents:
        raise ExecutorError(f"Unknown agent '{agent_id}' — not in registry")

    agent = registry.agents[agent_id]
    context = assemble_agent_context(
        agent_id,
        incoming_text=incoming_text,
        state=state,
        recipe=agent.get("context_recipe", "default"),
    )

    call = model_fn or _default_model_stub
    raw = call(agent_id, context)

    # Validate shape
    if not isinstance(raw, dict) or "action" not in raw:
        raise ExecutorError(f"Agent '{agent_id}' returned invalid proposal: {raw!r}")

    # Ensure the agent is allowed to propose this tool (pre-policy check)
    allowed_tools = set(agent.get("tools", []))
    if raw["action"] not in allowed_tools:
        raise ExecutorError(
            f"Agent '{agent_id}' proposed action '{raw['action']}' not in its tools {sorted(allowed_tools)}"
        )

    return raw
''')

# ---------- graph/nodes.py ----------
w("src/operator_agent/graph/nodes.py", '''"""Graph node functions. Nodes are thin — heavy logic lives in modules."""
from __future__ import annotations

from typing import Any

from operator_agent.graph.executor import run_agent
from operator_agent.graph.interrupts import await_approval_node
from operator_agent.policy.engine import classify, validate_pricing
from operator_agent.registry_loader import LoadedRegistry


def lead_node(state: dict[str, Any], *, registry: LoadedRegistry) -> dict[str, Any]:
    """Lead routes to a specialist based on incoming kind."""
    kind = state.get("incoming_kind", "email")
    route = {
        "email": "conversation",
        "webhook": "operations",
        "owner_message": "research",
    }.get(kind, "conversation")
    return {"lead_decision": {"route_to": route, "reason": f"kind={kind}"}}


def specialist_node(state: dict[str, Any], *, registry: LoadedRegistry) -> dict[str, Any]:
    """Call the routed specialist through the shared executor."""
    route = (state.get("lead_decision") or {}).get("route_to", "conversation")
    proposal = run_agent(
        agent_id=route,
        incoming_text=state.get("incoming_text", ""),
        state=state,
        registry=registry,
    )
    return {"proposal": proposal}


def policy_node(state: dict[str, Any], *, registry: LoadedRegistry) -> dict[str, Any]:
    """Classify proposed action, validate pricing, decide allow/deny/approve."""
    proposal = state.get("proposal") or {}
    action = proposal.get("action", "")
    decision = classify(action)

    if not decision.allowed:
        return {
            "proposed_action": action,
            "proposed_payload": proposal.get("payload", {}),
            "risk_level": "unknown",
            "policy_decision": {
                "allowed": False,
                "tier": -1,
                "reason": decision.reason,
                "requires_approval": False,
            },
        }

    # Anti-tamper pricing (only for quotes/orders)
    if action in {"propose_quote", "harness.submit_order"}:
        payload = proposal.get("payload", {})
        ok, reason = validate_pricing(
            {"product_id": payload.get("product_id"), "amount": payload.get("amount")},
            registry,
        )
        if not ok:
            return {
                "proposed_action": action,
                "proposed_payload": payload,
                "risk_level": "high",
                "policy_decision": {
                    "allowed": False,
                    "tier": decision.tier,
                    "reason": f"pricing rejected: {reason}",
                    "requires_approval": False,
                },
            }

    return {
        "proposed_action": action,
        "proposed_payload": proposal.get("payload", {}),
        "risk_level": decision.risk,
        "policy_decision": {
            "allowed": True,
            "tier": decision.tier,
            "reason": decision.reason,
            "requires_approval": decision.requires_approval,
        },
    }


def execute_node(state: dict[str, Any]) -> dict[str, Any]:
    """Placeholder executor — side effects land in Step 9 workers."""
    pd = state.get("policy_decision") or {}
    if not pd.get("allowed"):
        return {"execution_result": {"executed": False, "reason": "policy denied"}}
    return {
        "execution_result": {
            "executed": True,
            "action": state.get("proposed_action"),
            "note": "executor stub — Step 9 wires real side effects",
        }
    }


def approval_node(state: dict[str, Any]) -> dict[str, Any]:
    """Delegates to LangGraph interrupt-based approval."""
    return await_approval_node(state)
''')

# ---------- graph/builder.py ----------
w("src/operator_agent/graph/builder.py", '''"""Build and compile the Operator Agent StateGraph."""
from __future__ import annotations

from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from operator_agent.graph.nodes import (
    approval_node,
    execute_node,
    lead_node,
    policy_node,
    specialist_node,
)
from operator_agent.graph.state import OperatorState
from operator_agent.registry_loader import LoadedRegistry


def _needs_approval(state: dict[str, Any]) -> str:
    pd = state.get("policy_decision") or {}
    if not pd.get("allowed"):
        return END
    if pd.get("requires_approval"):
        return "approval"
    return "execute"


def build_graph(registry: LoadedRegistry, checkpointer: Any | None = None):
    g = StateGraph(OperatorState)

    g.add_node("lead", lambda s: lead_node(s, registry=registry))
    g.add_node("specialist", lambda s: specialist_node(s, registry=registry))
    g.add_node("policy", lambda s: policy_node(s, registry=registry))
    g.add_node("approval", approval_node)
    g.add_node("execute", execute_node)

    g.add_edge(START, "lead")
    g.add_edge("lead", "specialist")
    g.add_edge("specialist", "policy")
    g.add_conditional_edges("policy", _needs_approval, {"approval": "approval", "execute": "execute", END: END})
    g.add_edge("approval", "execute")
    g.add_edge("execute", END)

    return g.compile(checkpointer=checkpointer or MemorySaver())
''')

# ---------- tests/unit/test_graph_smoke.py ----------
w("tests/unit/test_graph_smoke.py", '''"""Smoke tests for the LangGraph skeleton."""
from __future__ import annotations

from pathlib import Path

import pytest

from operator_agent.graph.builder import build_graph
from operator_agent.registry_loader import load_registry


@pytest.fixture
def registry():
    root = Path(__file__).resolve().parent.parent.parent
    return load_registry(root)


@pytest.mark.asyncio
async def test_graph_tier0_path(registry):
    """A tier-0 action should route to execute without needing approval."""
    g = build_graph(registry)
    state = {
        "thread_id": "t-tier0",
        "incoming_text": "please check order status",
        "incoming_kind": "owner_message",
    }
    result = await g.ainvoke(state, config={"configurable": {"thread_id": "t-tier0"}})
    assert result["lead_decision"]["route_to"] == "research"
    assert result["proposal"]["action"] == "read_evidence"
    assert result["policy_decision"]["allowed"] is True
    assert result["policy_decision"]["tier"] == 0
    assert result["execution_result"]["executed"] is True


@pytest.mark.asyncio
async def test_graph_tier2_requires_approval(registry):
    """Tier-2 action must pause at approval interrupt — not execute without decision."""
    # Since the default stub returns tier-0, this test asserts the wiring exists
    # by checking the approval node is reachable when policy requires it.
    from operator_agent.graph.builder import _needs_approval
    assert _needs_approval({"policy_decision": {"allowed": True, "requires_approval": True}}) == "approval"
    assert _needs_approval({"policy_decision": {"allowed": True, "requires_approval": False}}) == "execute"
    assert _needs_approval({"policy_decision": {"allowed": False}}) == "__end__"
''')

print("Step 8 files written.")