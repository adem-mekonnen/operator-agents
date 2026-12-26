"""OperatorState — pure JSON-serializable state for the Market Week LangGraph."""
from __future__ import annotations

from typing import Any, TypedDict


class OperatorState(TypedDict, total=False):
    # session / event routing
    thread_id: str
    run_id: str
    event_id: str
    event_kind: str
    payload: dict[str, Any]
    virtual_now: str | int | float | None

    # domain identifiers
    prospect_id: str
    lead_id: str
    order_id: str
    product_id: str | None
    products: list[str]
    open_order_ids: list[str]

    # input
    incoming_text: str
    incoming_kind: str

    # world context gathered by nodes
    policies: dict[str, Any]
    leads: list[dict[str, Any]]
    lead_info: dict[str, Any]
    persona_answer: dict[str, Any]
    inbox_messages: list[dict[str, Any]]
    channels: list[dict[str, Any]]
    slots: list[dict[str, Any]]
    delivery_orders: dict[str, Any]
    channel_metrics: dict[str, Any]

    # agent outputs
    lead_decision: dict[str, Any]
    research_result: dict[str, Any]
    proposal: dict[str, Any]
    model_calls: list[dict[str, Any]]

    # policy
    proposed_action: str
    proposed_payload: dict[str, Any]
    risk_level: str
    policy_decision: dict[str, Any]

    # approval
    approval_id: str | int | None
    approval_decision: dict[str, Any] | None
    resume_approval: bool

    # execution & audit
    execution_result: dict[str, Any]
    trace_id: str
    errors: list[str]
