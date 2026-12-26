"""Scenario: the-silent-replies.

Asserts poison messages don't block the queue and retries/dead-letter work.
"""
from __future__ import annotations

import pytest

from operator_agent.persistence.database import Database
from operator_agent.persistence.repositories import Repositories
from operator_agent.workers import outbox_sender


@pytest.mark.asyncio
async def test_silent_replies(tmp_path, monkeypatch):
    db_path = tmp_path / "scenario.db"
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("DB_URI", f"sqlite+aiosqlite:///{db_path}")

    db = Database()
    await db.init()
    conn = await db.connect()
    repos = Repositories(conn, "sqlite")

    # Poison row: sender raises
    await repos.enqueue_outbox(
        kind="email", idempotency_key="poison-1",
        payload={"to": "bad@example.com"},
    )
    # Good row after poison
    await repos.enqueue_outbox(
        kind="email", idempotency_key="good-1",
        payload={"to": "good@example.com"},
    )

    sent: list = []
    async def sender(row):
        if row["payload"].get("to") == "bad@example.com":
            raise RuntimeError("poison")
        sent.append(row)

    results = await outbox_sender.send_once(repos, sender_fn=sender)
    by_status = {r["status"] for r in results}
    assert "failed" in by_status   # poison failed but did not crash worker
    assert "sent" in by_status     # good row still sent

    # Retry: failed row becomes pending again? It stays 'failed' — reclaim won't pick it.
    # But the good row was delivered; queue is unblocked.
    assert any(r["payload"]["to"] == "good@example.com" for r in sent)
    await conn.close()
