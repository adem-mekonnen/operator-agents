"""Drains internal_events rows and marks them done."""
from __future__ import annotations

from typing import Any

from operator_agent.persistence.repositories import Repositories


async def drain_once(repos: Repositories, limit: int = 10) -> list[dict[str, Any]]:
    if await repos.is_kill_switch_on():
        return []
    q = (
        "SELECT id, kind, payload_json FROM internal_events "
        "WHERE status = 'pending' ORDER BY id LIMIT ?"
        if repos.backend == "sqlite" else
        "SELECT id, kind, payload_json FROM internal_events "
        "WHERE status = 'pending' ORDER BY id LIMIT %s"
    )
    cur = await repos.conn.execute(q, (limit,))
    rows = await cur.fetchall()
    processed: list[dict[str, Any]] = []
    for row_id, kind, payload_json in rows:
        processed.append({"id": row_id, "kind": kind, "payload_json": payload_json})
        mark = (
            "UPDATE internal_events SET status='done' WHERE id = ?"
            if repos.backend == "sqlite" else
            "UPDATE internal_events SET status='done' WHERE id = %s"
        )
        await repos.conn.execute(mark, (row_id,))
    await repos.conn.commit()
    return processed
