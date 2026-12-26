"""Run a compressed 4-week Sales cycle — writes memory/week_*.json snapshots."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from operator_agent.config import load_settings
from operator_agent.persistence.database import Database
from operator_agent.persistence.repositories import Repositories


async def run_week(week: int, repos: Repositories) -> dict:
    # Stub cycle: record one action per week into the ledger
    await repos.log_action(
        actor="sales_week_runner",
        action="week_cycle",
        target_type="week",
        target_id=str(week),
        reason=f"compressed week {week} cycle",
    )
    return {"week": week, "actions_logged": 1}


async def main() -> int:
    settings = load_settings()
    db = Database()
    await db.init()
    conn = await db.connect()
    repos = Repositories(conn, db.backend)

    root = settings.project_root
    (root / "memory").mkdir(exist_ok=True)
    for week in range(1, 5):
        snap = await run_week(week, repos)
        (root / "memory" / f"week_{week}.json").write_text(
            json.dumps(snap, indent=2), encoding="utf-8"
        )
        print(f"week {week}: {snap}")
    await conn.close()
    print("SALES WEEK OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
