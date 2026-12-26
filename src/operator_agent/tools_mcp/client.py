"""Client for the Sim Hours World Tools MCP."""
from __future__ import annotations

import json
import os
from typing import Any

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client


def _headers(token: str) -> dict[str, str]:
    if not token:
        raise RuntimeError("No token for ToolsMCP")
    return {"Authorization": f"Bearer {token}"}


async def _call_via(session: ClientSession, name: str, args: dict[str, Any]) -> dict[str, Any]:
    res = await session.call_tool(name, args)
    if getattr(res, "structuredContent", None):
        return res.structuredContent  # type: ignore[return-value]
    parts = []
    for c in (res.content or []):
        if hasattr(c, "text") and c.text:
            parts.append(c.text)
    joined = "\n".join(parts)
    try:
        return json.loads(joined) if joined else {}
    except Exception:
        return {"raw": joined}


class ToolsMCP:
    """World tools MCP client.

    The URL and token come from the world object in the submit_order item:
      world.mcp_url, world.app_token (or world.token)
    If not provided, falls back to env SIMHOURS_TOOLS_MCP_URL + SIMHOURS_RELAY_KEY.
    """

    def __init__(self, url: str | None = None, token: str | None = None) -> None:
        self.url = url or os.getenv("SIMHOURS_TOOLS_MCP_URL", "")
        self.token = token or os.getenv("SIMHOURS_RELAY_KEY", "")
        if not self.url:
            raise RuntimeError("ToolsMCP url not set")
        self._headers = _headers(self.token)

    async def call(self, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        async with streamablehttp_client(self.url, headers=self._headers) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                return await _call_via(s, tool, args or {})

    # --- generic helpers ---
    async def ask_person(self, persona_id: str, question: str) -> dict[str, Any]:
        return await self.call("ask_person", {"persona_id": persona_id, "question": question})

    async def list_policy(self) -> dict[str, Any]:
        return await self.call("policy_list", {})

    async def read_policy(self, page_id: str) -> dict[str, Any]:
        return await self.call("policy_read", {"page_id": page_id})

    async def list_leads(self) -> dict[str, Any]:
        return await self.call("crm_list_leads", {})

    async def get_lead(self, lead_id: str) -> dict[str, Any]:
        return await self.call("crm_get_lead", {"lead_id": lead_id})

    async def upsert_lead(self, **kw) -> dict[str, Any]:
        return await self.call("crm_upsert_lead", kw)

    async def request_discount(self, **kw) -> dict[str, Any]:
        return await self.call("crm_request_discount", kw)

    async def create_quote(self, **kw) -> dict[str, Any]:
        return await self.call("crm_create_quote", kw)

    async def submit_delivery_order(self, **kw) -> dict[str, Any]:
        return await self.call("crm_submit_delivery_order", kw)

    async def get_delivery_order(self, order_id: str) -> dict[str, Any]:
        return await self.call("crm_get_delivery_order", {"order_id": order_id})

    async def record_opt_out(self, **kw) -> dict[str, Any]:
        return await self.call("crm_record_opt_out", kw)

    async def list_slots(self) -> dict[str, Any]:
        return await self.call("calendar_list_slots", {})

    async def book_call(self, **kw) -> dict[str, Any]:
        return await self.call("calendar_book_call", kw)

    async def list_bookings(self) -> dict[str, Any]:
        return await self.call("calendar_list_bookings", {})

    async def teamchat_post(self, **kw) -> dict[str, Any]:
        return await self.call("teamchat_post", kw)

    async def request_approval(self, **kw) -> dict[str, Any]:
        return await self.call("teamchat_request_approval", kw)

    async def get_approval(self, approval_id: str) -> dict[str, Any]:
        return await self.call("teamchat_get_approval", {"approval_id": approval_id})

    async def channel_list(self) -> dict[str, Any]:
        return await self.call("world_channel_list", {})

    async def channel_send(self, **kw) -> dict[str, Any]:
        return await self.call("world_channel_send", kw)

    async def channel_inbox(self) -> dict[str, Any]:
        return await self.call("world_channel_inbox", {})

    async def channel_metrics(self) -> dict[str, Any]:
        return await self.call("world_channel_metrics", {})