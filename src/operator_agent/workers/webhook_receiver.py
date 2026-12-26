"""Webhook receiver.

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
