"""Inspect WorldClient method signatures — offline check."""
from __future__ import annotations

import inspect

from operator_agent.tools_mcp.world_client import WorldClient

NAMES = (
    "teamchat_request_approval",
    "teamchat_get_approval",
    "crm_create_quote",
    "crm_submit_delivery_order",
    "calendar_book_call",
    "crm_record_opt_out",
    "crm_get_delivery_order",
    "ask_person",
    "policy_list",
    "policy_read",
)

for name in NAMES:
    m = getattr(WorldClient, name, None)
    if m is None:
        print(f"{name:30s} -> MISSING")
    else:
        try:
            sig = str(inspect.signature(m))
        except (ValueError, TypeError) as exc:
            sig = f"<no signature: {exc}>"
        print(f"{name:30s} -> {sig}")