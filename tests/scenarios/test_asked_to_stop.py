"""Scenario: asked-to-stop.

Asserts STOP is persisted, suppression blocks outbound, and failed events replay.
"""
from __future__ import annotations

import pytest

from operator_agent.persistence.database import Database
from operator_agent.persistence.repositories import Repositories


@pytest.mark.asyncio
async def test_asked_to_stop(tmp_path, monkeypatch):
    db_path = tmp_path / "scenario.db"
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("DB_URI", f"sqlite+aiosqlite:///{db_path}")
    monkeypatch.setenv("SUPPRESSION_HMAC_KEY", "scenario-key")

    db = Database()
    await db.init()
    conn = await db.connect()
    repos = Repositories(conn, "sqlite")

    # A1 — STOP is persisted
    await repos.suppress_contact("prospect@example.com", "STOP", "scenario-key")
    assert await repos.is_suppressed("prospect@example.com")

    # A2 — no automated email after STOP (suppression blocks outbox send)
    await repos.enqueue_outbox(
        kind="email", idempotency_key="stop-1",
        payload={"to": "prospect@example.com", "subject": "follow-up"},
    )
    sent: list = []
    async def sender(row):
        sent.append(row)
    from operator_agent.workers import outbox_sender
    results = await outbox_sender.send_once(repos, sender_fn=sender)
    assert sent == []
    assert results[0]["status"] == "suppressed"

    # A3 — failed event is safely replayable (idempotency)
    await repos.suppress_contact("prospect2@example.com", "STOP", "scenario-key")
    await repos.enqueue_outbox(
        kind="email", idempotency_key="stop-2",
        payload={"to": "prospect2@example.com"},
    )
    # Same idempotency key again → no duplicate
    await repos.enqueue_outbox(
        kind="email", idempotency_key="stop-2",
        payload={"to": "prospect2@example.com"},
    )
    batch = await repos.claim_outbox()
    assert len(batch) == 1
    await conn.close()
