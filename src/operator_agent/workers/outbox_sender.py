"""Outbox sender — claims rows with lease, applies per-row suppression, sends."""
from __future__ import annotations

from typing import Any

from operator_agent.persistence.repositories import Repositories


async def send_once(repos: Repositories, *, sender_fn) -> list[dict[str, Any]]:
    """Claim a batch from outbox, check suppression, and call sender_fn.

    sender_fn is injected (email sandbox, notification sender, etc.).
    Returns a list of results.
    """
    if await repos.is_kill_switch_on():
        return []

    batch = await repos.claim_outbox()
    results: list[dict[str, Any]] = []
    for row in batch:
        recipient = row["payload"].get("to") or row["payload"].get("contact")
        if recipient and await repos.is_suppressed(recipient):
            await repos.mark_outbox_failed(row["id"], "suppressed")
            results.append({"id": row["id"], "status": "suppressed"})
            continue
        try:
            await sender_fn(row)
            await repos.mark_outbox_sent(row["id"])
            results.append({"id": row["id"], "status": "sent"})
        except Exception as exc:
            await repos.mark_outbox_failed(row["id"], str(exc))
            results.append({"id": row["id"], "status": "failed", "error": str(exc)})
    return results
