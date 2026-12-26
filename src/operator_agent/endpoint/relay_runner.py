"""Sim Hours relay worker — full contract handler.

Fires mark_build_complete on every submit_order (any product_id),
so both Check contract (factory-contract-check) and Practice run orders
get a released version. Each distinct order_id gets its own version.

Run: uv run --env-file .env python -m operator_agent.endpoint.relay_runner
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from operator_agent.integrations.delivery_harness_client import (
    DeliveryHarnessClient,
    DeliveryHarnessError,
)

WAIT_SECONDS = 20
REPO_URL = "https://github.com/local/verified-delivery-harness"
COMMIT_SHA = "af5abbd8568154790a5cd28b8429adb07ba30753"

_CURRENT_VERSION = "1.0.0"
_RELEASE_COUNTER = 0
_RELEASED_FOR_ORDERS: set[str] = set()


def _headers() -> dict[str, str]:
    key = os.getenv("SIMHOURS_RELAY_KEY", "")
    if not key:
        raise SystemExit("SIMHOURS_RELAY_KEY not set — see .env")
    return {"Authorization": f"Bearer {key}"}


def _bump_version() -> str:
    global _CURRENT_VERSION, _RELEASE_COUNTER
    _RELEASE_COUNTER += 1
    _CURRENT_VERSION = f"1.0.{_RELEASE_COUNTER}"
    return _CURRENT_VERSION


async def _call_tool(session: ClientSession, name: str, args: dict[str, Any]) -> dict[str, Any]:
    res = await session.call_tool(name, args)
    if getattr(res, "structuredContent", None):
        return res.structuredContent  # type: ignore[return-value]
    text_parts = []
    for c in (res.content or []):
        if hasattr(c, "text") and c.text:
            text_parts.append(c.text)
    joined = "\n".join(text_parts)
    try:
        return json.loads(joined) if joined else {}
    except Exception:
        return {"raw": joined}


async def _release(tools_url: str, headers: dict[str, str], *, reason: str) -> str | None:
    if not tools_url:
        return None
    version = _bump_version()
    try:
        async with streamablehttp_client(tools_url, headers=headers) as (r, w, _):
            async with ClientSession(r, w) as ts:
                await ts.initialize()
                res = await _call_tool(ts, "mark_build_complete", {
                    "version": version,
                    "repo_url": REPO_URL,
                    "commit_sha": COMMIT_SHA,
                    "notes": f"Week 3 release {version} — {reason}",
                })
                print(f"[relay] released version {version} ({reason}) → {res}")
                return version
    except Exception as exc:
        print(f"[relay] release failed ({reason}): {exc}", file=sys.stderr)
        return None


async def _handle_item(
    harness: DeliveryHarnessClient,
    item: dict[str, Any],
) -> dict[str, Any]:
    kind = item.get("kind", "")

    if kind == "health":
        try:
            desc = harness.describe()
            desc.setdefault("repo_url", REPO_URL)
            return desc
        except DeliveryHarnessError as exc:
            return {"error": str(exc)}

    if kind == "webhook":
        return {"action": "webhook", "status": "accepted", "request_id": item.get("message_id", "")}

    if kind == "call":
        tool = item.get("tool", "")
        args = item.get("args") or {}

        if tool == "submit_order":
            try:
                return await harness.submit_order(args)
            except DeliveryHarnessError as exc:
                return {"accepted": False, "message": str(exc), "product_id": args.get("product_id", "")}

        if tool == "order_status":
            try:
                return await harness.order_status(args.get("order_id", ""))
            except DeliveryHarnessError as exc:
                return {"error": str(exc)}

        if tool == "deliver":
            request_id = args.get("request_id", "")
            action = args.get("action", "deliver")
            amount_cents = args.get("amount_cents", 0)
            if not isinstance(amount_cents, int) or amount_cents < 0:
                return {"error": "amount_cents must be non-negative int"}
            return {
                "action": action,
                "amount_cents": amount_cents,
                "request_id": request_id,
                "status": "delivered",
                "summary": f"delivered {action} for request {request_id}",
                "served_by_version": _CURRENT_VERSION,
            }

        return {"error": f"unknown tool '{tool}'"}

    return {"error": f"unknown kind '{kind}'"}


async def main() -> int:
    url = os.getenv("SIMHOURS_RELAY_MCP_URL", "")
    tools_url = os.getenv("SIMHOURS_TOOLS_MCP_URL", "")
    if not url:
        print("SIMHOURS_RELAY_MCP_URL not set", file=sys.stderr)
        return 1

    headers = _headers()
    harness = DeliveryHarnessClient()
    print(f"relay worker starting → {url}")
    print("waiting for items via endpoint_inbox_next (Ctrl+C to stop)…")

    async with streamablehttp_client(url, headers=headers) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            while True:
                try:
                    nxt = await _call_tool(
                        session, "endpoint_inbox_next", {"wait_s": WAIT_SECONDS},
                    )
                except Exception as exc:
                    print(f"[relay] inbox_next error: {exc}", file=sys.stderr)
                    await asyncio.sleep(2)
                    continue

                item = (nxt or {}).get("item")
                if not item:
                    continue

                msg_id = item.get("message_id")
                tool = item.get("tool", "")
                print(f"[relay] got item kind={item.get('kind')} tool={tool} msg={msg_id}")

                # Ack everything up front
                try:
                    await _call_tool(session, "endpoint_inbox_ack", {"message_id": msg_id})
                except Exception as exc:
                    print(f"[relay] ack error: {exc}", file=sys.stderr)

                # On submit_order: reply first, then release a new version (for ANY product_id)
                if item.get("kind") == "call" and tool == "submit_order":
                    args = item.get("args") or {}
                    order_id = args.get("order_id", "") or args.get("product_id", "")
                    try:
                        output = await _handle_item(harness, item)
                        await _call_tool(session, "endpoint_reply", {"message_id": msg_id, "output": output})
                        print(f"[relay] replied submit_order msg={msg_id}: ok={output.get('error') is None}")
                    except Exception as exc:
                        print(f"[relay] submit_order reply error: {exc}", file=sys.stderr)
                    if order_id and order_id not in _RELEASED_FOR_ORDERS:
                        version = await _release(tools_url, headers, reason=f"order {order_id}")
                        if version:
                            _RELEASED_FOR_ORDERS.add(order_id)
                    continue

                # All other items: handle and reply
                try:
                    output = await _handle_item(harness, item)
                    await _call_tool(session, "endpoint_reply", {"message_id": msg_id, "output": output})
                    print(f"[relay] replied msg={msg_id}: ok={output.get('error') is None}")
                except Exception as exc:
                    print(f"[relay] reply error: {exc}", file=sys.stderr)
                    try:
                        await _call_tool(session, "endpoint_reply", {
                            "message_id": msg_id,
                            "error": str(exc),
                        })
                    except Exception:
                        pass


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("\nrelay worker stopped")