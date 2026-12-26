"""Smoke tests for persistence layer: suppression, idempotency, outbox."""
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
