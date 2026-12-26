"""Probe more topic variants for Róisín, Tomás, Declan — f-202/205/206/207."""
from __future__ import annotations
import asyncio, json, os, sys
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client

# Only the personas that haven't revealed all facts yet + more topics
PERSONAS = ["roisin", "tomas", "declan", "aoife"]
TOPICS = [
    # multi-item / approval edge cases
    "two meals missing", "two missing meals", "both meals missing",
    "multiple missing", "more than one meal", "two items",
    "refund over twenty five", "refund over 25", "refund under 300",
    "refund between 25 and 300", "mid-value refund", "small refund",
    "refund needs approval", "refund approval", "approval flow",
    "escalate", "escalation", "which refunds need approval",
    # customer/office/subscription
    "office customer", "office customers", "office account",
    "business account", "corporate account", "team order",
    "office subscription", "bulk order", "large order",
    "subscription refund", "cancel and refund", "cancellation",
    # kitchen / packing
    "packing exception", "packing exceptions", "missing from the box",
    "item missing from box", "not packed", "didn't pack",
    "kitchen mistake", "kitchen error", "wrong item",
    # spoiled / photo edge cases
    "spoiled without photo", "no photo", "asked for photo",
    "photo requirement", "spoiled item approval",
    # address / delivery
    "address update", "address change cutoff", "delivery change",
    "following week", "this week", "next week",
    # swaps and other
    "swap meal", "meal swap", "swap next box",
    "refund policy", "refund rules", "refund thresholds",
    "who approves refunds", "how do refunds work",
    # broad-ish but pointed
    "what rules do you have about refunds",
    "what should I know about approvals",
    "which refunds need your approval",
    "when does a refund need approval",
    "is there a threshold for refunds",
    "what does accounts do",
    "what does the kitchen do",
    "what does customer care do",
]

async def main() -> int:
    key = os.getenv("SIMHOURS_RELAY_KEY", "")
    url = os.getenv("SIMHOURS_TOOLS_MCP_URL", "")
    if not key or not url:
        print("env not set", file=sys.stderr); return 1
    found: dict[str, dict] = {}
    async with streamablehttp_client(url, headers={"Authorization": f"Bearer {key}"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            for persona in PERSONAS:
                for topic in TOPICS:
                    try:
                        res = await s.call_tool("ask_person", {
                            "persona_id": persona,
                            "question": f"What are the rules about {topic}?",
                        })
                        sc = getattr(res, "structuredContent", None) or {}
                        facts = sc.get("fact_ids_disclosed", []) or []
                        reply = (sc.get("reply") or "")[:200]
                        if facts:
                            for fid in facts:
                                found.setdefault(fid, {
                                    "persona": persona, "topic": topic, "reply": reply,
                                })
                            print(f"HIT  {persona:8} | {topic:32} | {facts} | {reply[:120]}")
                    except Exception as exc:
                        print(f"ERR  {persona:8} | {topic:32} | {exc}", file=sys.stderr)
    print("\n=== FACT SUMMARY ===")
    for fid in sorted(found):
        i = found[fid]
        print(f"{fid}: persona={i['persona']} topic={i['topic']}")
        print(f"  {i['reply']}")
    return 0

if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))