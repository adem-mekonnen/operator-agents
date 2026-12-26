"""One shared agent executor loop.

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
