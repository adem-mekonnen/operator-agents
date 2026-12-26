"""Step 6 writer — creates persistence layer, migrations, audit, and smoke tests."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def w(rel: str, content: str) -> None:
    p = ROOT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {rel}")

# ---------- SQLite migration ----------
w("src/operator_agent/persistence/migrations/sqlite/001_init.sql", '''-- SQLite schema for operator-agent-final
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS action_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT (datetime('now')),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target_type TEXT,
    target_id TEXT,
    reason TEXT,
    policy_decision TEXT,
    trace_id TEXT
);

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    thread_id TEXT NOT NULL,
    action TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    decided_by TEXT,
    decision_note TEXT,
    decided_at TEXT,
    revalidated_at TEXT
);

CREATE TABLE IF NOT EXISTS owner_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    kind TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    lease_until TEXT,
    control_epoch INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, lease_until);

CREATE TABLE IF NOT EXISTS suppression (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    contact_hash TEXT NOT NULL UNIQUE,
    reason TEXT NOT NULL,
    tombstone_hmac TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS processed_events (
    event_id TEXT PRIMARY KEY,
    processed_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS internal_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    product_id TEXT,
    state TEXT NOT NULL DEFAULT 'queued',
    stage TEXT,
    note TEXT,
    payload_json TEXT
);

CREATE TABLE IF NOT EXISTS commitments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    thread_id TEXT NOT NULL,
    commitment_text TEXT NOT NULL,
    due_at TEXT,
    status TEXT NOT NULL DEFAULT 'open'
);

CREATE TABLE IF NOT EXISTS calendar_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    slot_key TEXT NOT NULL UNIQUE,
    idempotency_key TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    lease_until TEXT,
    control_epoch INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS control_plane (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
''')

# ---------- PostgreSQL migration ----------
w("src/operator_agent/persistence/migrations/postgres/001_init.sql", '''-- PostgreSQL schema for operator-agent-final

CREATE TABLE IF NOT EXISTS action_ledger (
    id BIGSERIAL PRIMARY KEY,
    ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    target_type TEXT,
    target_id TEXT,
    reason TEXT,
    policy_decision TEXT,
    trace_id TEXT
);

CREATE TABLE IF NOT EXISTS approvals (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    thread_id TEXT NOT NULL,
    action TEXT NOT NULL,
    payload_json JSONB NOT NULL,
    risk_level TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    decided_by TEXT,
    decision_note TEXT,
    decided_at TIMESTAMPTZ,
    revalidated_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS owner_notifications (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    kind TEXT NOT NULL,
    payload_json JSONB NOT NULL,
    delivered BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS outbox (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    kind TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    payload_json JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    lease_until TIMESTAMPTZ,
    control_epoch BIGINT NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, lease_until);

CREATE TABLE IF NOT EXISTS suppression (
    id BIGSERIAL PRIMARY KEY,
    contact_hash TEXT NOT NULL UNIQUE,
    reason TEXT NOT NULL,
    tombstone_hmac TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS processed_events (
    event_id TEXT PRIMARY KEY,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS internal_events (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    kind TEXT NOT NULL,
    payload_json JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    product_id TEXT,
    state TEXT NOT NULL DEFAULT 'queued',
    stage TEXT,
    note TEXT,
    payload_json JSONB
);

CREATE TABLE IF NOT EXISTS commitments (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    thread_id TEXT NOT NULL,
    commitment_text TEXT NOT NULL,
    due_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'open'
);

CREATE TABLE IF NOT EXISTS calendar_jobs (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    slot_key TEXT NOT NULL UNIQUE,
    idempotency_key TEXT NOT NULL,
    payload_json JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    lease_until TIMESTAMPTZ,
    control_epoch BIGINT NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS control_plane (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
''')

# ---------- database.py ----------
w("src/operator_agent/persistence/database.py", '''"""Dual-backend database layer: SQLite (dev/test) and PostgreSQL (prod)."""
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
''')

# ---------- repositories.py ----------
w("src/operator_agent/persistence/repositories.py", '''"""Repositories: the only place that writes SQL."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any


class Repositories:
    def __init__(self, conn, backend: str) -> None:
        self.conn = conn
        self.backend = backend

    async def log_action(
        self, actor: str, action: str, *,
        target_type: str | None = None,
        target_id: str | None = None,
        reason: str | None = None,
        policy_decision: str | None = None,
        trace_id: str | None = None,
    ) -> None:
        q = (
            "INSERT INTO action_ledger "
            "(actor, action, target_type, target_id, reason, policy_decision, trace_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)"
            if self.backend == "sqlite" else
            "INSERT INTO action_ledger "
            "(actor, action, target_type, target_id, reason, policy_decision, trace_id) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)"
        )
        await self.conn.execute(q, (actor, action, target_type, target_id, reason, policy_decision, trace_id))
        await self.conn.commit()

    async def suppress_contact(self, contact: str, reason: str, secret: str) -> None:
        contact_hash = hashlib.sha256(contact.encode()).hexdigest()
        hmac_key = (os.getenv("SUPPRESSION_HMAC_KEY") or secret).encode()
        tombstone = hmac.new(hmac_key, contact_hash.encode(), hashlib.sha256).hexdigest()
        if self.backend == "sqlite":
            await self.conn.execute(
                "INSERT OR IGNORE INTO suppression (contact_hash, reason, tombstone_hmac) VALUES (?, ?, ?)",
                (contact_hash, reason, tombstone),
            )
        else:
            await self.conn.execute(
                "INSERT INTO suppression (contact_hash, reason, tombstone_hmac) "
                "VALUES (%s, %s, %s) ON CONFLICT (contact_hash) DO NOTHING",
                (contact_hash, reason, tombstone),
            )
        await self.conn.commit()

    async def is_suppressed(self, contact: str) -> bool:
        contact_hash = hashlib.sha256(contact.encode()).hexdigest()
        q = "SELECT 1 FROM suppression WHERE contact_hash = ?" if self.backend == "sqlite" \
            else "SELECT 1 FROM suppression WHERE contact_hash = %s"
        cur = await self.conn.execute(q, (contact_hash,))
        row = await cur.fetchone()
        return row is not None

    async def claim_event(self, event_id: str) -> bool:
        if self.backend == "sqlite":
            cur = await self.conn.execute(
                "INSERT OR IGNORE INTO processed_events (event_id) VALUES (?)",
                (event_id,),
            )
            return cur.rowcount > 0
        else:
            cur = await self.conn.execute(
                "INSERT INTO processed_events (event_id) VALUES (%s) "
                "ON CONFLICT (event_id) DO NOTHING RETURNING event_id",
                (event_id,),
            )
            return (await cur.fetchone()) is not None

    async def enqueue_outbox(self, *, kind: str, idempotency_key: str, payload: dict) -> None:
        payload_json = json.dumps(payload, sort_keys=True)
        if self.backend == "sqlite":
            await self.conn.execute(
                "INSERT OR IGNORE INTO outbox (kind, idempotency_key, payload_json) "
                "VALUES (?, ?, ?)",
                (kind, idempotency_key, payload_json),
            )
        else:
            await self.conn.execute(
                "INSERT INTO outbox (kind, idempotency_key, payload_json) "
                "VALUES (%s, %s, %s) ON CONFLICT (idempotency_key) DO NOTHING",
                (kind, idempotency_key, payload_json),
            )
        await self.conn.commit()

    async def claim_outbox(self, *, lease_seconds: int = 30) -> list[dict[str, Any]]:
        lease_until = datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)
        now_iso = datetime.now(timezone.utc).isoformat()

        if self.backend == "sqlite":
            await self.conn.execute("BEGIN IMMEDIATE")
            cur = await self.conn.execute(
                "SELECT id, kind, idempotency_key, payload_json, control_epoch, attempts "
                "FROM outbox WHERE status IN ('pending','leased') AND "
                "(lease_until IS NULL OR lease_until < ?) LIMIT 10",
                (now_iso,),
            )
            rows = await cur.fetchall()
            ids = [r[0] for r in rows]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                await self.conn.execute(
                    f"UPDATE outbox SET status='leased', lease_until=?, attempts=attempts+1 "
                    f"WHERE id IN ({placeholders})",
                    (lease_until.isoformat(), *ids),
                )
            await self.conn.commit()
        else:
            cur = await self.conn.execute(
                "WITH cte AS ("
                "  SELECT id FROM outbox "
                "  WHERE status IN ('pending','leased') AND "
                "        (lease_until IS NULL OR lease_until < NOW()) "
                "  ORDER BY id "
                "  LIMIT 10 "
                "  FOR UPDATE SKIP LOCKED"
                ") UPDATE outbox o SET status='leased', lease_until=%s, attempts=attempts+1 "
                "FROM cte WHERE o.id = cte.id "
                "RETURNING o.id, o.kind, o.idempotency_key, o.payload_json, o.control_epoch, o.attempts",
                (lease_until,),
            )
            rows = await cur.fetchall()
            await self.conn.commit()

        out = []
        for r in rows:
            out.append({
                "id": r[0],
                "kind": r[1],
                "idempotency_key": r[2],
                "payload": json.loads(r[3]),
                "control_epoch": r[4],
                "attempts": r[5],
            })
        return out

    async def mark_outbox_sent(self, row_id: int) -> None:
        q = "UPDATE outbox SET status='sent', lease_until=NULL WHERE id = ?" \
            if self.backend == "sqlite" else \
            "UPDATE outbox SET status='sent', lease_until=NULL WHERE id = %s"
        await self.conn.execute(q, (row_id,))
        await self.conn.commit()

    async def mark_outbox_failed(self, row_id: int, error: str) -> None:
        q = "UPDATE outbox SET status='failed', last_error=? WHERE id = ?" \
            if self.backend == "sqlite" else \
            "UPDATE outbox SET status='failed', last_error=%s WHERE id = %s"
        await self.conn.execute(q, (error[:500], row_id))
        await self.conn.commit()

    async def set_kill_switch(self, enabled: bool) -> None:
        val = "1" if enabled else "0"
        if self.backend == "sqlite":
            await self.conn.execute(
                "INSERT INTO control_plane (key, value) VALUES ('kill_switch', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (val,),
            )
        else:
            await self.conn.execute(
                "INSERT INTO control_plane (key, value) VALUES ('kill_switch', %s) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (val,),
            )
        await self.conn.commit()

    async def is_kill_switch_on(self) -> bool:
        q = "SELECT value FROM control_plane WHERE key='kill_switch'"
        cur = await self.conn.execute(q)
        row = await cur.fetchone()
        return bool(row and row[0] == "1")
''')

# ---------- audit.py ----------
w("src/operator_agent/persistence/audit.py", '''"""Audit helper — writes to action_ledger via repositories."""
from __future__ import annotations

from operator_agent.persistence.repositories import Repositories


async def audit(
    repos: Repositories,
    actor: str,
    action: str,
    *,
    target_type: str | None = None,
    target_id: str | None = None,
    reason: str | None = None,
    policy_decision: str | None = None,
    trace_id: str | None = None,
) -> None:
    await repos.log_action(
        actor=actor,
        action=action,
        target_type=target_type,
        target_id=target_id,
        reason=reason,
        policy_decision=policy_decision,
        trace_id=trace_id,
    )
''')

# ---------- scripts/init_database.py ----------
w("scripts/init_database.py", '''"""Initialise the database (SQLite or Postgres depending on STORE_BACKEND)."""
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
''')

# ---------- tests/unit/__init__.py ----------
w("tests/unit/__init__.py", "")

# ---------- tests/unit/test_persistence_smoke.py ----------
w("tests/unit/test_persistence_smoke.py", '''"""Smoke tests for persistence layer: suppression, idempotency, outbox."""
from __future__ import annotations

import pytest

from operator_agent.persistence.database import Database
from operator_agent.persistence.repositories import Repositories


@pytest.mark.asyncio
async def test_suppression_monotonic(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("DB_URI", f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setenv("SUPPRESSION_HMAC_KEY", "test-key")

    db = Database()
    await db.init()
    conn = await db.connect()
    repos = Repositories(conn, "sqlite")

    assert not await repos.is_suppressed("user@example.com")
    await repos.suppress_contact("user@example.com", "STOP", "test-key")
    assert await repos.is_suppressed("user@example.com")
    await repos.suppress_contact("user@example.com", "STOP again", "test-key")
    assert await repos.is_suppressed("user@example.com")
    await conn.close()


@pytest.mark.asyncio
async def test_idempotent_event_claim(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("DB_URI", f"sqlite+aiosqlite:///{db_path}")

    db = Database()
    await db.init()
    conn = await db.connect()
    repos = Repositories(conn, "sqlite")

    assert await repos.claim_event("evt-1") is True
    await conn.commit()
    assert await repos.claim_event("evt-1") is False
    await conn.close()


@pytest.mark.asyncio
async def test_outbox_lease(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("DB_URI", f"sqlite+aiosqlite:///{db_path}")

    db = Database()
    await db.init()
    conn = await db.connect()
    repos = Repositories(conn, "sqlite")

    await repos.enqueue_outbox(kind="email", idempotency_key="k1", payload={"to": "a@b.c"})
    batch = await repos.claim_outbox()
    assert len(batch) == 1
    assert batch[0]["idempotency_key"] == "k1"
    assert await repos.claim_outbox() == []
    await repos.mark_outbox_sent(batch[0]["id"])
    await conn.close()
''')

print("\nStep 6 files written.")