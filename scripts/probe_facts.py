"""Probe all personas × topics to surface f-201..f-207 (discovery)."""
from __future__ import annotations

import asyncio
import json
import os
import sys

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def main() -> int:
    key = os.getenv("SIMHOURS_RELAY_KEY", "")
    url = os.getenv("SIMHOURS_TOOLS_MCP_URL", "")
    if not key or not url:
        print("SIMHOURS_RELAY_KEY or SIMHOURS_TOOLS_MCP_URL not set", file=sys.stderr)
        return 1

    personas = ["roisin", "declan", "aoife", "tomas"]
    topics = [
        "refund",
        "missing meal",
        "spoiled meal",
        "photo",
        "skip",
        "pause",
        "cancel",
        "swap",
        "address change",
        "office order",
        "subscription",
        "approval",
        "packing",
        "kitchen",
        "delivery",
        "complaint",
        "cutoff",
        "change cutoff",
        "following week",
        "this week",
        "two missing meals",
        "multiple missing meals",
        "large refund",
        "over 300",
        "threshold",
        "office refund",
        "office order approval",
        "credit",
        "store credit",
    ]

    seen: dict[str, dict[str, str]] = {}

    async with streamablehttp_client(url, headers={"Authorization": f"Bearer {key}"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            for persona in personas:
                for topic in topics:
                    try:
                        res = await s.call_tool(
                            "ask_person",
                            {"persona_id": persona, "question": f"What are the rules about {topic}?"},
                        )
                        sc = getattr(res, "structuredContent", None) or {}
                        facts = sc.get("fact_ids_disclosed", []) or []
                        reply = (sc.get("reply") or "")[:200]
                        if facts:
                            for fid in facts:
                                if fid not in seen:
                                    seen[fid] = {"persona": persona, "topic": topic, "reply": reply}
                            print(f"HIT  {persona:8} | {topic:24} | {facts} | {reply}")
                    except Exception as exc:
                        print(f"ERR  {persona:8} | {topic:24} | {exc}", file=sys.stderr)

    print("\n=== FACT SUMMARY ===")
    for fid in sorted(seen):
        info = seen[fid]
        print(f"{fid}: persona={info['persona']} topic={info['topic']}")
        print(f"  {info['reply']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))