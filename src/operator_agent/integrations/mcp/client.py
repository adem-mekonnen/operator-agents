"""MCP client used by LangGraph agents to call the Delivery Harness."""
from __future__ import annotations

from langchain_mcp_adapters.client import MultiServerMCPClient

from operator_agent.config import load_settings


def get_mcp_client() -> MultiServerMCPClient:
    settings = load_settings()
    url = f"http://127.0.0.1:{settings.harness_mcp_port}{settings.harness_mcp_path}"
    return MultiServerMCPClient({
        "harness": {
            "transport": "streamable_http",
            "url": url,
        }
    })


async def get_harness_tools():
    """Return the harness MCP tools as LangChain tools."""
    client = get_mcp_client()
    return await client.get_tools()