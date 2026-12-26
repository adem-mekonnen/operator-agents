"""Fail-closed policy engine.

Design:
- KNOWN_ACTIONS is the complete allowlist. Anything else → DENY (fail closed).
- 4 tiers:
    tier 0 — read-only / informational (auto-allow)
    tier 1 — internal state change + domain actions (auto-allow; approval
             gated separately by policy_node's amount thresholds)
    tier 2 — outbound commercial (requires owner approval)
    tier 3 — destructive or irreversible (requires owner approval + revalidation)
- Risk classification derived from tier.
- Anti-tamper pricing: prices must come from product registry; agents cannot invent.

NOTE (relay→graph wiring): the domain actions (payments_*, subscription_*,
orders_*, helpdesk_*, teamchat_*) are tier 1 — auto-allow. The approval
requirement for large refunds (f-204: >= €300) and post-change refunds
(>= €25) is decided in graph.nodes.policy_node, which sets
policy_decision.requires_approval = True. execute_node then calls the
relay's two-pass _check_or_request_approval. So tier-1 doesn't mean
"no approval" — approval is a separate gate in policy_node.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from operator_agent.registry_loader import LoadedRegistry


# Complete allowlist — anything not listed fails closed.
KNOWN_ACTIONS: dict[str, dict[str, Any]] = {
    # ---- tier 0: read-only ----
    "read_evidence":              {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "harness.order_status":       {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "inspect_component_health":   {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "inspect_deployment_history": {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "teamchat_get_approval":      {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "policy_list":                {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "policy_read":                {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "ask_person":                 {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "crm_list_leads":             {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "crm_get_lead":               {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "crm_get_delivery_order":     {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "calendar_list_slots":        {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "world_channel_list":         {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "world_channel_inbox":        {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "world_channel_metrics":      {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "wait":                       {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "none":                       {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "helpdesk_get_ticket":        {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "helpdesk_search":            {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "orders_get":                 {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "orders_get_subscription":    {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "orders_search":              {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "payments_get":               {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "kitchen_get_cutoffs":        {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    # ---- tier 1: internal state / domain actions ----
    "route_to_specialist":        {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "summarize_state":            {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "submit_incident_finding":    {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "recommend_remediation":      {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    # domain actions (Tools MCP) — approval gated in policy_node, not here
    "payments_refund":            {"tier": 1, "risk": "medium", "outbound": True,  "destructive": False},
    "payments_credit":            {"tier": 1, "risk": "medium", "outbound": True,  "destructive": False},
    "payments_issue_credit":      {"tier": 1, "risk": "medium", "outbound": True,  "destructive": False},
    "subscription_skip":          {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "subscription_pause":         {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "subscription_cancel":        {"tier": 1, "risk": "medium", "outbound": False, "destructive": False},
    "subscription_swap":          {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "orders_update_address":      {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "helpdesk_reply":             {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "helpdesk_set_status":        {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "helpdesk_merge":             {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "teamchat_post":              {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "teamchat_request_approval":  {"tier": 1, "risk": "medium", "outbound": False, "destructive": False},
    "crm_record_opt_out":         {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "crm_upsert_lead":            {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "calendar_book_call":         {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "crm_request_discount":       {"tier": 1, "risk": "medium", "outbound": False, "destructive": False},
    # ---- tier 2: outbound commercial (owner approval) ----
    "world_channel_send":         {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "crm_create_quote":           {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "crm_submit_delivery_order":  {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "propose_outreach":           {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "propose_quote":              {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "propose_reply":              {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "propose_booking":            {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "propose_pilot":              {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "harness.submit_order":       {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    # ---- tier 3: destructive / irreversible ----
    "delete_contact":             {"tier": 3, "risk": "high",   "outbound": False, "destructive": True},
    "purge_thread":               {"tier": 3, "risk": "high",   "outbound": False, "destructive": True},
}


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str
    tier: int
    risk: str
    requires_approval: bool
    action: str


def classify(action: str) -> PolicyDecision:
    """Fail-closed classification. Unknown action → deny."""
    meta = KNOWN_ACTIONS.get(action)
    if meta is None:
        return PolicyDecision(
            allowed=False,
            reason=f"Unknown action '{action}' — fail closed",
            tier=-1,
            risk="unknown",
            requires_approval=False,
            action=action,
        )
    tier = meta["tier"]
    return PolicyDecision(
        allowed=True,
        reason="known action",
        tier=tier,
        risk=meta["risk"],
        requires_approval=tier >= 2,
        action=action,
    )


def validate_pricing(
    proposal: dict[str, Any],
    registry: LoadedRegistry,
) -> tuple[bool, str]:
    """Anti-tamper pricing: any price in proposal must match the product registry."""
    product_id = proposal.get("product_id")
    if not product_id:
        return True, "no product_id — nothing to price"
    product = registry.products.get(product_id)
    if not product:
        return False, f"unknown product_id '{product_id}'"
    tiers = {t["name"]: float(t["amount"]) for t in product["pricing"]["tiers"]}
    proposed = proposal.get("amount")
    if proposed is None:
        return True, "no amount in proposal"
    try:
        proposed_f = float(proposed)
    except (TypeError, ValueError):
        return False, f"non-numeric amount: {proposed!r}"
    if proposed_f not in set(tiers.values()):
        return False, (
            f"proposed amount {proposed_f} not in registry prices for "
            f"{product_id}: {sorted(tiers.values())}"
        )
    return True, "price matches registry"