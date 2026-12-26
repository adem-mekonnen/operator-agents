"""Crash recovery demo — lease outbox row, do not complete, verify reclaim after lease expires."""
from __future__ import annotations

import asyncio

from operator_agent.persistence.database import Database
from operator_agent.persistence.repositories import Repositories


async def main() -> int:
    db = Database()
    await db.init()
    conn = await db.connect()
    repos = Repositories(conn, db.backend)

    # Enqueue one row, lease it with a short timeout, then simulate "crash" (do not mark sent)
    await repos.enqueue_outbox(
        kind="crash-demo",
        idempotency_key=f"crash-demo-{id(conn)}",
        payload={"note": "simulated crash"},
    )
    first = await repos.claim_outbox(lease_seconds=1)
    print(f"first lease count: {len(first)}")

    # Wait for lease to expire
    await asyncio.sleep(1.5)
    second = await repos.claim_outbox(lease_seconds=30)
    print(f"reclaimed count after lease expiry: {len(second)}")

    if len(second) >= 1:
        await repos.mark_outbox_sent(second[0]["id"])
        print("CRASH RECOVERY OK")
        await conn.close()
        return 0
    print("CRASH RECOVERY FAILED — no reclaim")
    await conn.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
