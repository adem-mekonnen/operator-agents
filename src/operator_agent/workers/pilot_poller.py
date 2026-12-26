"""Pilot poller — leased submit + order_status pre-check + status polling."""
from __future__ import annotations

from typing import Any

from operator_agent.integrations.delivery_harness_client import DeliveryHarnessClient


async def poll_order(order_id: str, *, client: DeliveryHarnessClient) -> dict[str, Any]:
    """Read-only status poll."""
    return await client.order_status(order_id)


async def submit_pilot(order_payload: dict, *, client: DeliveryHarnessClient) -> dict[str, Any]:
    """Pre-check order_status, then submit."""
    pre = await client.order_status(order_payload["order_id"])
    if pre.get("state") in {"live", "queued"}:
        return {"submitted": False, "reason": f"already in state {pre.get('state')}", "status": pre}
    accepted = await client.submit_order(order_payload)
    return {"submitted": True, "accepted": accepted}
