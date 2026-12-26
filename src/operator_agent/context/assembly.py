"""Per-agent context assembly with token budgets."""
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
