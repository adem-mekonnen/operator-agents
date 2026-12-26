"""Calendar worker — slot lock + control_epoch + Idempotency-Key."""
from __future__ import annotations

from typing import Any

from operator_agent.persistence.repositories import Repositories


async def book_once(repos: Repositories, *, calendar_fn) -> list[dict[str, Any]]:
    if await repos.is_kill_switch_on():
        return []
    q = (
        "SELECT id, slot_key, idempotency_key, payload_json "
        "FROM calendar_jobs WHERE status='pending' ORDER BY id LIMIT 10"
        if repos.backend == "sqlite" else
        "SELECT id, slot_key, idempotency_key, payload_json "
        "FROM calendar_jobs WHERE status='pending' ORDER BY id LIMIT 10"
    )
    cur = await repos.conn.execute(q)
    rows = await cur.fetchall()
    results: list[dict[str, Any]] = []
    for row_id, slot_key, idem, payload_json in rows:
        try:
            await calendar_fn(slot_key=slot_key, idempotency_key=idem, payload_json=payload_json)
            upd = (
                "UPDATE calendar_jobs SET status='booked' WHERE id = ?"
                if repos.backend == "sqlite" else
                "UPDATE calendar_jobs SET status='booked' WHERE id = %s"
            )
            await repos.conn.execute(upd, (row_id,))
            results.append({"id": row_id, "status": "booked"})
        except Exception as exc:
            upd = (
                "UPDATE calendar_jobs SET status='failed' WHERE id = ?"
                if repos.backend == "sqlite" else
                "UPDATE calendar_jobs SET status='failed' WHERE id = %s"
            )
            await repos.conn.execute(upd, (row_id,))
            results.append({"id": row_id, "status": "failed", "error": str(exc)})
    await repos.conn.commit()
    return results
