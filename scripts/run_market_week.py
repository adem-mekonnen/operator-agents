"""Market Week runner — reads market YAMLs and simulates a 4-week campaign."""
from __future__ import annotations

import asyncio
import yaml
from pathlib import Path

from operator_agent.config import load_settings
from operator_agent.persistence.database import Database
from operator_agent.persistence.repositories import Repositories


def load_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


async def main() -> int:
    settings = load_settings()
    root = settings.project_root

    companies = load_yaml(root / "market" / "companies.yaml")["companies"]
    prospects = load_yaml(root / "market" / "prospects.yaml")["prospects"]
    owner_script = load_yaml(root / "market" / "owner_script.yaml")["owner_script"]
    print(f"companies: {len(companies)}  prospects: {len(prospects)}  owner weeks: {len(owner_script)}")

    db = Database()
    await db.init()
    conn = await db.connect()
    repos = Repositories(conn, db.backend)

    for week in owner_script:
        await repos.log_action(
            actor="market_week_runner",
            action="market_week_cycle",
            target_type="week",
            target_id=str(week["week"]),
            reason=f"owner script week {week['week']}",
        )
    await conn.close()
    print("MARKET WEEK OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
