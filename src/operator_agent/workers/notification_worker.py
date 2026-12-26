"""Notification worker — delivers owner_notifications even with kill-switch ON."""
from __future__ import annotations

from typing import Any

from operator_agent.persistence.repositories import Repositories


async def deliver_once(repos: Repositories, *, delivery_fn) -> list[dict[str, Any]]:
    """Kill-switch does NOT block owner notifications (REQ-18)."""
    q = (
        "SELECT id, kind, payload_json FROM owner_notifications "
        "WHERE delivered = 0 ORDER BY id LIMIT 10"
        if repos.backend == "sqlite" else
        "SELECT id, kind, payload_json FROM owner_notifications "
        "WHERE delivered = FALSE ORDER BY id LIMIT 10"
    )
    cur = await repos.conn.execute(q)
    rows = await cur.fetchall()
    out: list[dict[str, Any]] = []
    for row_id, kind, payload_json in rows:
        try:
            await delivery_fn(kind=kind, payload_json=payload_json)
            upd = (
                "UPDATE owner_notifications SET delivered = 1 WHERE id = ?"
                if repos.backend == "sqlite" else
                "UPDATE owner_notifications SET delivered = TRUE WHERE id = %s"
            )
            await repos.conn.execute(upd, (row_id,))
            out.append({"id": row_id, "status": "delivered"})
        except Exception as exc:
            out.append({"id": row_id, "status": "failed", "error": str(exc)})
    await repos.conn.commit()
    return out
