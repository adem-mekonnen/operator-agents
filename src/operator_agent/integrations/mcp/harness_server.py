"""MCP Server exposing Factory Contract v1 as MCP tools.

Transport: Streamable HTTP.
Run: uv run python -m operator_agent.integrations.mcp.harness_server

The MCP server imports the harness in-process. The harness is never modified.
"""
from __future__ import annotations

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from operator_agent.config import load_settings
from operator_agent.integrations.delivery_harness_client import (
    DeliveryHarnessClient,
    DeliveryHarnessError,
)

_settings = load_settings()

# MCP SDK 1.30: local-dev configuration.
# DNS-rebinding protection disabled — appropriate for loopback-only dev.
mcp = FastMCP(
    "DeliveryHarness",
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=False,
    ),
)

# Force loopback bind. If .env is absent, config.py defaults to 0.0.0.0,
# which triggers MCP's DNS-rebinding allowlist and rejects the client.
mcp.settings.host = "127.0.0.1"
mcp.settings.port = _settings.harness_mcp_port
mcp.settings.streamable_http_path = _settings.harness_mcp_path

_client = DeliveryHarnessClient()


@mcp.tool()
async def submit_order(order_payload: dict) -> dict:
    """Submit an order to the Week 2 Delivery Harness (Factory Contract v1).

    Required in order_payload: 'order_id'.
    Returns the harness response dict.
    """
    try:
        return await _client.submit_order(order_payload)
    except DeliveryHarnessError as exc:
        return {"error": str(exc)}


@mcp.tool()
async def order_status(order_id: str) -> dict:
    """Query order status from the Week 2 Delivery Harness."""
    try:
        return await _client.order_status(order_id)
    except DeliveryHarnessError as exc:
        return {"error": str(exc)}


@mcp.resource("harness://contract")
def contract_info() -> str:
    """Expose the Factory Contract v1 metadata (no secrets)."""
    try:
        desc = _client.describe()
    except DeliveryHarnessError as exc:
        desc = {"error": str(exc)}
    return (
        f"Factory Contract v1\n"
        f"harness_root={_client._factory.__file__ if hasattr(_client, '_factory') else 'unknown'}\n"
        f"describe={desc}\n"
        f"mcp_endpoint=http://127.0.0.1:{_settings.harness_mcp_port}{_settings.harness_mcp_path}\n"
    )


if __name__ == "__main__":
    mcp.run(transport="streamable-http")