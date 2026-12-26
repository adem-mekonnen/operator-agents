"""Worker and incident tests: kill-switch, suppression, webhook dedup, read-only."""
from __future__ import annotations

import hashlib
import hmac
import time
from pathlib import Path

import pytest

from operator_agent.incident.investigator import Investigator
from operator_agent.incident.remediation import recommend
from operator_agent.persistence.database import Database
from operator_agent.persistence.repositories import Repositories
from operator_agent.workers import notification_worker, outbox_sender, webhook_receiver


@pytest.mark.asyncio
async def test_kill_switch_blocks_outbox_but_not_notifications(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("DB_URI", f"sqlite+aiosqlite:///{db_path}")

    db = Database()
    await db.init()
    conn = await db.connect()
    repos = Repositories(conn, "sqlite")

    await repos.enqueue_outbox(kind="email", idempotency_key="k1", payload={"to": "a@b.c"})
    await repos.set_kill_switch(True)

    sent: list = []
    async def sender(row):
        sent.append(row)

    outbox_results = await outbox_sender.send_once(repos, sender_fn=sender)
    assert outbox_results == []
    assert sent == []

    # Notification still delivers under kill-switch
    await conn.execute(
        "INSERT INTO owner_notifications (kind, payload_json) VALUES (?, ?)",
        ("test", '{"msg":"hi"}'),
    )
    await conn.commit()
    delivered: list = []
    async def deliver(kind, payload_json):
        delivered.append((kind, payload_json))

    notif_results = await notification_worker.deliver_once(repos, delivery_fn=deliver)
    assert len(notif_results) == 1
    assert notif_results[0]["status"] == "delivered"
    assert delivered == [("test", '{"msg":"hi"}')]
    await conn.close()


@pytest.mark.asyncio
async def test_webhook_hmac_and_dedup(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("DB_URI", f"sqlite+aiosqlite:///{db_path}")

    db = Database()
    await db.init()
    conn = await db.connect()
    repos = Repositories(conn, "sqlite")

    secret = "supersecret"
    body = b'{"event":"test"}'
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    # Valid signature
    res1 = await webhook_receiver.receive(
        raw_body=body, signature_header=sig, timestamp=time.time(),
        event_id="evt-1", secret=secret, repos=repos,
    )
    assert res1["accepted"] is True and res1["duplicate"] is False

    # Duplicate event → dedup
    res2 = await webhook_receiver.receive(
        raw_body=body, signature_header=sig, timestamp=time.time(),
        event_id="evt-1", secret=secret, repos=repos,
    )
    assert res2["duplicate"] is True

    # Bad signature → WebhookError
    with pytest.raises(webhook_receiver.WebhookError):
        await webhook_receiver.receive(
            raw_body=body, signature_header="sha256=deadbeef", timestamp=time.time(),
            event_id="evt-2", secret=secret, repos=repos,
        )

    # Stale timestamp → WebhookError
    with pytest.raises(webhook_receiver.WebhookError):
        await webhook_receiver.receive(
            raw_body=body, signature_header=sig, timestamp=time.time() - 3600,
            event_id="evt-3", secret=secret, repos=repos,
        )
    await conn.close()


def test_investigator_is_read_only():
    inv = Investigator(Path("."))
    result = inv.investigate(symptom="test symptom")
    assert result["read_only"] is True
    assert "evidence_inspected" in result


def test_remediation_is_recommend_only():
    rec = recommend("delete_contact", {"contact": "x@y.z"})
    assert rec["tier"] == 3
    assert rec["requires_approval"] is True
    assert "recommend-only" in rec["note"]
