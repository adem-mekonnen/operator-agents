"""Verify the MCP Harness Server is reachable and exposes the two tools."""
from __future__ import annotations

import asyncio
import sys

from operator_agent.integrations.mcp.client import get_harness_tools


async def main() -> int:
    try:
        tools = await get_harness_tools()
    except BaseException as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        if hasattr(exc, "exceptions"):
            for sub in exc.exceptions:
                print(f"  sub: {type(sub).__name__}: {sub}", file=sys.stderr)
        return 1

    names = sorted(t.name for t in tools)
    print(f"tools discovered: {names}")

    missing = {"submit_order", "order_status"} - set(names)
    if missing:
        print(f"FAIL: missing tools {sorted(missing)}", file=sys.stderr)
        return 1

    print("OK: MCP harness tools discovered")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))