"""Audit helper — writes to action_ledger via repositories."""
from __future__ import annotations

from operator_agent.persistence.repositories import Repositories


async def audit(
    repos: Repositories,
    actor: str,
    action: str,
    *,
    target_type: str | None = None,
    target_id: str | None = None,
    reason: str | None = None,
    policy_decision: str | None = None,
    trace_id: str | None = None,
) -> None:
    await repos.log_action(
        actor=actor,
        action=action,
        target_type=target_type,
        target_id=target_id,
        reason=reason,
        policy_decision=policy_decision,
        trace_id=trace_id,
    )
