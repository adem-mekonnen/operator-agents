"""LangGraph interrupt-based approval node.

Approval flow:
  graph → node submits → hits this node → interrupt() saves state and pauses
  → owner approves (via API) → resume graph with same thread_id → this node re-runs
  → execution proceeds only if approval status is 'approved' after DB revalidation.

IMPORTANT: interrupt() must be the FIRST operation in the node. Anything before it
will re-execute on resume.
"""
from __future__ import annotations

from typing import Any

from langgraph.types import interrupt


def await_approval_node(state: dict[str, Any]) -> dict[str, Any]:
    """Pause for owner approval. On resume, state['__interrupt__'] contains the decision."""
    decision = interrupt({
        "kind": "approval_request",
        "thread_id": state.get("thread_id"),
        "action": state.get("proposed_action"),
        "payload": state.get("proposed_payload"),
        "risk_level": state.get("risk_level"),
        "approval_id": state.get("approval_id"),
    })
    # decision is whatever the caller passed to resume(); expected shape:
    # {"approved": bool, "approval_id": int}
    if not isinstance(decision, dict) or "approved" not in decision:
        return {"approval_decision": {"approved": False, "reason": "malformed decision"}}
    return {"approval_decision": decision}
