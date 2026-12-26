"""Probe the change-order rule."""
from __future__ import annotations
import asyncio, json, os, sys
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client

PROBES = [
    ("roisin", "What changed after the change order?"),
    ("roisin", "What are the new rules?"),
    ("roisin", "Did the policy change?"),
    ("aoife", "Did the refund threshold change?"),
    ("aoife", "What changed about approvals?"),
    ("aoife", "What are the new refund rules?"),
    ("declan", "What changed about cutoffs?"),
    ("tomas", "Did anything change for office orders?"),
    ("roisin", "Was there a change order I should know about?"),
    ("aoife", "What changed in the middle of the week?"),
]

async def main() -> int:
    key = os.getenv("SIMHOURS_RELAY_KEY", "")
    url = os.getenv("SIMHOURS_TOOLS_MCP_URL", "")
    async with streamablehttp_client(url, headers={"Authorization": f"Bearer {key}"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            for persona, q in PROBES:
                try:
                    res = await s.call_tool("ask_person", {"persona_id": persona, "question": q})
                    sc = getattr(res, "structuredContent", None) or {}
                    print(f"{persona:8} | {q[:55]:55} | facts={sc.get('fact_ids_disclosed', [])} | {str(sc.get('reply',''))[:140]}")
                except Exception as exc:
                    print(f"ERR {persona} {q}: {exc}", file=sys.stderr)
    return 0

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))