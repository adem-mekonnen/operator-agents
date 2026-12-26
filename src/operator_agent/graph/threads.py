"""Thread ID helpers for LangGraph checkpointer."""
from __future__ import annotations


def prospect_thread(prospect_id: str) -> str:
    return f"prospect:{prospect_id}"


def pilot_thread(deal_id: str) -> str:
    return f"pilot:{deal_id}"
