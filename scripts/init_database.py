"""Initialise the database (SQLite or Postgres depending on STORE_BACKEND)."""
from __future__ import annotations

import asyncio
import sys

from operator_agent.config import load_settings
from operator_agent.persistence.database import Database


async def main() -> int:
    settings = load_settings()
    db = Database()
    try:
        await db.init()
    except Exception as exc:
        print(f"INIT FAILED: {exc}", file=sys.stderr)
        return 1
    print(f"INIT OK: backend={settings.store_backend} uri={settings.db_uri}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
