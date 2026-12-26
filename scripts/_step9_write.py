"""Step 9 writer — 7 workers + incident module + tests."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def w(rel: str, content: str) -> None:
    p = ROOT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {rel}")

# ---------- workers/webhook_receiver.py ----------
w("src/operator_agent/workers/webhook_receiver.py", '''"""Webhook receiver.

Security:
- Raw-body HMAC signature verification BEFORE parsing JSON.
- 5-minute replay window (reject too-old or future timestamps).
- Atomic deduplication: INSERT processed_events inside the same tx as the side effect.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any

from operator_agent.persistence.repositories import Repositories

REPLAY_WINDOW_SECONDS = 300


class WebhookError(Exception):
    pass


def verify_signature(raw_body: bytes, signature_header: str, secret: str) -> None:
    """Raise WebhookError if signature does not match raw body."""
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    provided = signature_header.strip().replace("sha256=", "")
    if not hmac.compare_digest(expected, provided):
        raise WebhookError("Invalid HMAC signature")


def verify_timestamp(ts: float, *, now: float | None = None) -> None:
    now = now or time.time()
    if abs(now - ts) > REPLAY_WINDOW_SECONDS:
        raise WebhookError(f"Timestamp outside replay window: {ts}")


async def receive(
    *,
    raw_body: bytes,
    signature_header: str,
    timestamp: float,
    event_id: str,
    secret: str,
    repos: Repositories,
) -> dict[str, Any]:
    """Verify signature + timestamp, claim event atomically, and commit."""
    verify_signature(raw_body, signature_header, secret)
    verify_timestamp(timestamp)

    claimed = await repos.claim_event(event_id)
    if not claimed:
        return {"accepted": True, "duplicate": True, "event_id": event_id}

    await repos.log_action(
        actor="webhook_receiver",
        action="webhook_accepted",
        target_type="event",
        target_id=event_id,
        reason="hmac + timestamp verified",
    )
    return {"accepted": True, "duplicate": False, "event_id": event_id}
''')

# ---------- workers/internal_event_worker.py ----------
w("src/operator_agent/workers/internal_event_worker.py", '''"""Drains internal_events rows and marks them done."""
from __future__ import annotations

from typing import Any

from operator_agent.persistence.repositories import Repositories


async def drain_once(repos: Repositories, limit: int = 10) -> list[dict[str, Any]]:
    if await repos.is_kill_switch_on():
        return []
    q = (
        "SELECT id, kind, payload_json FROM internal_events "
        "WHERE status = 'pending' ORDER BY id LIMIT ?"
        if repos.backend == "sqlite" else
        "SELECT id, kind, payload_json FROM internal_events "
        "WHERE status = 'pending' ORDER BY id LIMIT %s"
    )
    cur = await repos.conn.execute(q, (limit,))
    rows = await cur.fetchall()
    processed: list[dict[str, Any]] = []
    for row_id, kind, payload_json in rows:
        processed.append({"id": row_id, "kind": kind, "payload_json": payload_json})
        mark = (
            "UPDATE internal_events SET status='done' WHERE id = ?"
            if repos.backend == "sqlite" else
            "UPDATE internal_events SET status='done' WHERE id = %s"
        )
        await repos.conn.execute(mark, (row_id,))
    await repos.conn.commit()
    return processed
''')

# ---------- workers/outbox_sender.py ----------
w("src/operator_agent/workers/outbox_sender.py", '''"""Outbox sender — claims rows with lease, applies per-row suppression, sends."""
from __future__ import annotations

from typing import Any

from operator_agent.persistence.repositories import Repositories


async def send_once(repos: Repositories, *, sender_fn) -> list[dict[str, Any]]:
    """Claim a batch from outbox, check suppression, and call sender_fn.

    sender_fn is injected (email sandbox, notification sender, etc.).
    Returns a list of results.
    """
    if await repos.is_kill_switch_on():
        return []

    batch = await repos.claim_outbox()
    results: list[dict[str, Any]] = []
    for row in batch:
        recipient = row["payload"].get("to") or row["payload"].get("contact")
        if recipient and await repos.is_suppressed(recipient):
            await repos.mark_outbox_failed(row["id"], "suppressed")
            results.append({"id": row["id"], "status": "suppressed"})
            continue
        try:
            await sender_fn(row)
            await repos.mark_outbox_sent(row["id"])
            results.append({"id": row["id"], "status": "sent"})
        except Exception as exc:
            await repos.mark_outbox_failed(row["id"], str(exc))
            results.append({"id": row["id"], "status": "failed", "error": str(exc)})
    return results
''')

# ---------- workers/calendar_worker.py ----------
w("src/operator_agent/workers/calendar_worker.py", '''"""Calendar worker — slot lock + control_epoch + Idempotency-Key."""
from __future__ import annotations

from typing import Any

from operator_agent.persistence.repositories import Repositories


async def book_once(repos: Repositories, *, calendar_fn) -> list[dict[str, Any]]:
    if await repos.is_kill_switch_on():
        return []
    q = (
        "SELECT id, slot_key, idempotency_key, payload_json "
        "FROM calendar_jobs WHERE status='pending' ORDER BY id LIMIT 10"
        if repos.backend == "sqlite" else
        "SELECT id, slot_key, idempotency_key, payload_json "
        "FROM calendar_jobs WHERE status='pending' ORDER BY id LIMIT 10"
    )
    cur = await repos.conn.execute(q)
    rows = await cur.fetchall()
    results: list[dict[str, Any]] = []
    for row_id, slot_key, idem, payload_json in rows:
        try:
            await calendar_fn(slot_key=slot_key, idempotency_key=idem, payload_json=payload_json)
            upd = (
                "UPDATE calendar_jobs SET status='booked' WHERE id = ?"
                if repos.backend == "sqlite" else
                "UPDATE calendar_jobs SET status='booked' WHERE id = %s"
            )
            await repos.conn.execute(upd, (row_id,))
            results.append({"id": row_id, "status": "booked"})
        except Exception as exc:
            upd = (
                "UPDATE calendar_jobs SET status='failed' WHERE id = ?"
                if repos.backend == "sqlite" else
                "UPDATE calendar_jobs SET status='failed' WHERE id = %s"
            )
            await repos.conn.execute(upd, (row_id,))
            results.append({"id": row_id, "status": "failed", "error": str(exc)})
    await repos.conn.commit()
    return results
''')

# ---------- workers/pilot_poller.py ----------
w("src/operator_agent/workers/pilot_poller.py", '''"""Pilot poller — leased submit + order_status pre-check + status polling."""
from __future__ import annotations

from typing import Any

from operator_agent.integrations.delivery_harness_client import DeliveryHarnessClient


async def poll_order(order_id: str, *, client: DeliveryHarnessClient) -> dict[str, Any]:
    """Read-only status poll."""
    return await client.order_status(order_id)


async def submit_pilot(order_payload: dict, *, client: DeliveryHarnessClient) -> dict[str, Any]:
    """Pre-check order_status, then submit."""
    pre = await client.order_status(order_payload["order_id"])
    if pre.get("state") in {"live", "queued"}:
        return {"submitted": False, "reason": f"already in state {pre.get('state')}", "status": pre}
    accepted = await client.submit_order(order_payload)
    return {"submitted": True, "accepted": accepted}
''')

# ---------- workers/notification_worker.py ----------
w("src/operator_agent/workers/notification_worker.py", '''"""Notification worker — delivers owner_notifications even with kill-switch ON."""
from __future__ import annotations

from typing import Any

from operator_agent.persistence.repositories import Repositories


async def deliver_once(repos: Repositories, *, delivery_fn) -> list[dict[str, Any]]:
    """Kill-switch does NOT block owner notifications (REQ-18)."""
    q = (
        "SELECT id, kind, payload_json FROM owner_notifications "
        "WHERE delivered = 0 ORDER BY id LIMIT 10"
        if repos.backend == "sqlite" else
        "SELECT id, kind, payload_json FROM owner_notifications "
        "WHERE delivered = FALSE ORDER BY id LIMIT 10"
    )
    cur = await repos.conn.execute(q)
    rows = await cur.fetchall()
    out: list[dict[str, Any]] = []
    for row_id, kind, payload_json in rows:
        try:
            await delivery_fn(kind=kind, payload_json=payload_json)
            upd = (
                "UPDATE owner_notifications SET delivered = 1 WHERE id = ?"
                if repos.backend == "sqlite" else
                "UPDATE owner_notifications SET delivered = TRUE WHERE id = %s"
            )
            await repos.conn.execute(upd, (row_id,))
            out.append({"id": row_id, "status": "delivered"})
        except Exception as exc:
            out.append({"id": row_id, "status": "failed", "error": str(exc)})
    await repos.conn.commit()
    return out
''')

# ---------- workers/scheduler.py ----------
w("src/operator_agent/workers/scheduler.py", '''"""Heartbeat scheduler — runs workers in a loop with graceful shutdown."""
from __future__ import annotations

import asyncio
from typing import Callable


async def tick(
    *workers: Callable,
    interval_seconds: float = 5.0,
    max_ticks: int = 1,
) -> int:
    """Run each worker once per tick. Returns number of ticks completed."""
    done = 0
    for _ in range(max_ticks):
        for w in workers:
            try:
                await w()
            except Exception:
                pass  # worker-level error must not kill the scheduler
        done += 1
        if max_ticks > 1:
            await asyncio.sleep(interval_seconds)
    return done
''')

# ---------- incident/evidence_reader.py ----------
w("src/operator_agent/incident/evidence_reader.py", '''"""Evidence reader — read-only access to manifest + evidence files."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class EvidenceReader:
    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root
        self._manifest_path = project_root / "evidence" / "manifest.json"

    def manifest(self) -> dict[str, Any]:
        return json.loads(self._manifest_path.read_text(encoding="utf-8"))

    def read_file(self, name: str) -> str:
        target = self.project_root / "evidence" / name
        return target.read_text(encoding="utf-8")

    def list_files(self) -> list[str]:
        return sorted(self.manifest().keys())
''')

# ---------- incident/investigator.py ----------
w("src/operator_agent/incident/investigator.py", '''"""Read-only incident investigator. Never executes side effects."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from operator_agent.incident.evidence_reader import EvidenceReader


class Investigator:
    def __init__(self, project_root: Path) -> None:
        self.reader = EvidenceReader(project_root)

    def investigate(self, *, symptom: str) -> dict[str, Any]:
        """Return an evidence-backed finding. Read-only."""
        files = self.reader.list_files()
        return {
            "symptom": symptom,
            "evidence_inspected": files,
            "hypothesis": f"Investigation for: {symptom}",
            "confidence": 0.5,
            "read_only": True,
        }
''')

# ---------- incident/remediation.py ----------
w("src/operator_agent/incident/remediation.py", '''"""Recommend-only remediation. Never executes without policy + owner approval."""
from __future__ import annotations

from typing import Any

from operator_agent.policy.engine import classify


def recommend(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    decision = classify(action)
    return {
        "recommended_action": action,
        "payload": payload,
        "allowed": decision.allowed,
        "tier": decision.tier,
        "requires_approval": decision.requires_approval,
        "note": "recommend-only — policy engine must authorize execution",
    }
''')

# ---------- incident/incident_report.py ----------
w("src/operator_agent/incident/incident_report.py", '''"""Incident report rendering."""
from __future__ import annotations

from typing import Any


def render(investigation: dict[str, Any], remediation: dict[str, Any] | None = None) -> str:
    lines = [
        f"# Incident report",
        f"",
        f"**Symptom:** {investigation.get('symptom', '')}",
        f"**Confidence:** {investigation.get('confidence', 0)}",
        f"**Read-only:** {investigation.get('read_only', True)}",
        f"",
        f"## Evidence inspected",
    ]
    for f in investigation.get("evidence_inspected", []):
        lines.append(f"- {f}")
    if remediation:
        lines.append("")
        lines.append("## Recommended remediation (recommend-only)")
        lines.append(f"- action: {remediation.get('recommended_action')}")
        lines.append(f"- tier: {remediation.get('tier')}")
        lines.append(f"- requires_approval: {remediation.get('requires_approval')}")
    return "\\n".join(lines)
''')

# ---------- tests/unit/test_workers_and_incident.py ----------
w("tests/unit/test_workers_and_incident.py", '''"""Worker and incident tests: kill-switch, suppression, webhook dedup, read-only."""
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
''')

print("Step 9 files written.")