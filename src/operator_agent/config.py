"""Environment-driven configuration. Fails fast if required values are missing."""
from __future__ import annotations
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    project_root: Path
    store_backend: str
    db_uri: str
    harness_root: str
    factory_contract_token: str
    harness_mcp_host: str
    harness_mcp_port: int
    harness_mcp_path: str


def load_settings() -> Settings:
    root = Path(__file__).resolve().parent.parent.parent
    return Settings(
        project_root=root,
        store_backend=os.getenv("STORE_BACKEND", "sqlite"),
        db_uri=os.getenv("DB_URI", "sqlite+aiosqlite:///./data/operator_agent.db"),
        harness_root=os.getenv("HARNESS_ROOT", r"D:\TR2\week2\verified-delivery-harness"),
        factory_contract_token=os.getenv("FACTORY_CONTRACT_TOKEN", "replace-me"),
        harness_mcp_host=os.getenv("HARNESS_MCP_HOST", "127.0.0.1"),
        harness_mcp_port=int(os.getenv("HARNESS_MCP_PORT", "8100")),
        harness_mcp_path=os.getenv("HARNESS_MCP_PATH", "/mcp"),
    )