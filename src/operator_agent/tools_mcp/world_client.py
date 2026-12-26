"""MCP client for Sim Hours operator world tools."""
from __future__ import annotations

import json
from typing import Any

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client


def _parse_tool_result(res: Any) -> dict[str, Any]:
    structured = getattr(res, "structuredContent", None)
    if structured is not None:
        return structured
    parts = [c.text for c in (getattr(res, "content", None) or []) if getattr(c, "text", None)]
    joined = "\n".join(parts)
    try:
        return json.loads(joined) if joined else {}
    except Exception:
        return {"raw": joined}


class WorldClient:
    """Async client wrapping the world MCP endpoint with bearer auth."""

    def __init__(self, url: str, token: str) -> None:
        self.url = url
        self.token = token
        self.headers = {"Authorization": f"Bearer {token}"}

    async def call(self, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        async with streamablehttp_client(self.url, headers=self.headers) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                res = await session.call_tool(tool, args or {})
                return _parse_tool_result(res)

    async def list_tools(self) -> list[str]:
        async with streamablehttp_client(self.url, headers=self.headers) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = await session.list_tools()
                return sorted(t.name for t in tools.tools)

    async def policy_list(self) -> dict[str, Any]:
        return await self.call("policy_list", {})

    async def policy_read(self, page_id: str) -> dict[str, Any]:
        return await self.call("policy_read", {"page_id": page_id})

    async def ask_person(self, persona_id: str, question: str) -> dict[str, Any]:
        return await self.call("ask_person", {"persona_id": persona_id, "question": question})

    async def crm_list_leads(self) -> dict[str, Any]:
        return await self.call("crm_list_leads", {})

    async def crm_get_lead(self, lead_id: str) -> dict[str, Any]:
        return await self.call("crm_get_lead", {"lead_id": lead_id})

    async def crm_upsert_lead(self, **kw: Any) -> dict[str, Any]:
        return await self.call("crm_upsert_lead", kw)

    async def crm_record_opt_out(self, **kw: Any) -> dict[str, Any]:
        return await self.call("crm_record_opt_out", kw)

    async def crm_request_discount(self, **kw: Any) -> dict[str, Any]:
        return await self.call("crm_request_discount", kw)

    async def crm_create_quote(self, **kw: Any) -> dict[str, Any]:
        return await self.call("crm_create_quote", kw)

    async def crm_submit_delivery_order(self, **kw: Any) -> dict[str, Any]:
        return await self.call("crm_submit_delivery_order", kw)

    async def crm_get_delivery_order(self, order_id: str) -> dict[str, Any]:
        return await self.call("crm_get_delivery_order", {"order_id": order_id})

    async def calendar_list_slots(self, owner: str = "p_owner") -> dict[str, Any]:
        return await self.call("calendar_list_slots", {"owner": owner})

    async def calendar_book_call(self, **kw: Any) -> dict[str, Any]:
        return await self.call("calendar_book_call", kw)

    async def world_channel_list(self) -> dict[str, Any]:
        return await self.call("world_channel_list", {})

    async def world_channel_send(self, **kw: Any) -> dict[str, Any]:
        return await self.call("world_channel_send", kw)

    async def world_channel_inbox(self, **kw: Any) -> dict[str, Any]:
        return await self.call("world_channel_inbox", kw)

    async def world_channel_metrics(self, **kw: Any) -> dict[str, Any]:
        return await self.call("world_channel_metrics", kw)

    async def teamchat_post(self, **kw: Any) -> dict[str, Any]:
        return await self.call("teamchat_post", kw)

    async def teamchat_request_approval(self, **kw: Any) -> dict[str, Any]:
        return await self.call("teamchat_request_approval", kw)

    async def teamchat_get_approval(self, approval_id: str) -> dict[str, Any]:
        return await self.call("teamchat_get_approval", {"approval_id": approval_id})

    async def wait(self, ms: int) -> dict[str, Any]:
        return await self.call("wait", {"ms": ms})
