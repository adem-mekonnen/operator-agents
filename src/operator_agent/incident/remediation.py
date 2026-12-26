"""Recommend-only remediation. Never executes without policy + owner approval."""
from __future__ import annotations

from typing import Any

from operator_agent.policy.engine import classify


def recommend(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    decision = classify(action)
    return {
        "recommended_action": action,
        "payload": payload,
        "allowed": decision.allowed,
        "tier": decision.tier,
        "requires_approval": decision.requires_approval,
        "note": "recommend-only — policy engine must authorize execution",
    }
