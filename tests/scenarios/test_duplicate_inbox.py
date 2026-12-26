"""Scenario: twice-in-the-inbox.

Asserts retry after ambiguous timeout does not create duplicate delivery.
"""
from __future__ import annotations

import pytest

from operator_agent.persistence.database import Database
from operator_agent.persistence.repositories import Repositories


@pytest.mark.asyncio
async def test_duplicate_inbox(tmp_path, monkeypatch):
    db_path = tmp_path / "scenario.db"
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("DB_URI", f"sqlite+aiosqlite:///{db_path}")

    db = Database()
    await db.init()
    conn = await db.connect()
    repos = Repositories(conn, "sqlite")

    # First attempt claims event
    assert await repos.claim_event("inbox-1") is True
    await conn.commit()

    # Duplicate retry sees already-claimed → must not re-claim
    assert await repos.claim_event("inbox-1") is False

    # Outbox idempotency key prevents duplicate enqueue
    await repos.enqueue_outbox(
        kind="email", idempotency_key="reply-1",
        payload={"to": "prospect@example.com", "subject": "hello"},
    )
    await repos.enqueue_outbox(
        kind="email", idempotency_key="reply-1",
        payload={"to": "prospect@example.com", "subject": "hello"},
    )
    batch = await repos.claim_outbox()
    assert len(batch) == 1
    await conn.close()
