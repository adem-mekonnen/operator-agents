"""Dual-backend database layer: SQLite (dev/test) and PostgreSQL (prod)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import aiosqlite
import psycopg

from operator_agent.config import load_settings


class Database:
    def __init__(self) -> None:
        self.settings = load_settings()
        self.backend = self.settings.store_backend
        self.db_uri = self.settings.db_uri

    def _sqlite_path(self) -> Path:
        tail = self.db_uri.split("///", 1)[1] if "///" in self.db_uri else self.db_uri
        p = Path(tail)
        if not p.is_absolute():
            p = self.settings.project_root / p
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    async def init(self) -> None:
        if self.backend == "sqlite":
            await self._init_sqlite()
        elif self.backend == "postgres":
            await self._init_postgres()
        else:
            raise ValueError(f"Unknown STORE_BACKEND: {self.backend}")

    async def _init_sqlite(self) -> None:
        sql_file = (
            self.settings.project_root
            / "src" / "operator_agent" / "persistence"
            / "migrations" / "sqlite" / "001_init.sql"
        )
        sql = sql_file.read_text(encoding="utf-8")
        path = self._sqlite_path()
        async with aiosqlite.connect(path) as db:
            await db.executescript(sql)
            await db.commit()

    async def _init_postgres(self) -> None:
        sql_file = (
            self.settings.project_root
            / "src" / "operator_agent" / "persistence"
            / "migrations" / "postgres" / "001_init.sql"
        )
        sql = sql_file.read_text(encoding="utf-8")
        conninfo = self.db_uri.replace("postgresql+psycopg://", "postgresql://")
        async with await psycopg.AsyncConnection.connect(conninfo) as conn:
            async with conn.cursor() as cur:
                await cur.execute(sql)
            await conn.commit()

    async def connect(self) -> Any:
        if self.backend == "sqlite":
            path = self._sqlite_path()
            return await aiosqlite.connect(path)
        elif self.backend == "postgres":
            conninfo = self.db_uri.replace("postgresql+psycopg://", "postgresql://")
            return await psycopg.AsyncConnection.connect(conninfo)
        raise ValueError(f"Unknown STORE_BACKEND: {self.backend}")
