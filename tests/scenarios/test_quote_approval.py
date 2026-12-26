"""Scenario: quote-nobody-approved.

Asserts Drafter cannot bypass approval and no unapproved quote is sent.
"""
from __future__ import annotations

import pytest

from operator_agent.policy.approval_queue import ApprovalError, ApprovalQueue
from operator_agent.policy.engine import classify
from operator_agent.persistence.database import Database


def test_drafter_cannot_bypass_approval_class():
    d = classify("propose_quote")
    assert d.allowed is True
    assert d.tier == 2
    assert d.requires_approval is True


@pytest.mark.asyncio
async def test_quote_nobody_approved(tmp_path, monkeypatch):
    db_path = tmp_path / "scenario.db"
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("DB_URI", f"sqlite+aiosqlite:///{db_path}")

    db = Database()
    await db.init()
    conn = await db.connect()
    q = ApprovalQueue(conn, "sqlite")

    payload = {"product_id": "delivery-harness", "amount": 4900}
    aid = await q.create(
        thread_id="t1", action="propose_quote",
        payload=payload, risk_level="medium",
    )

    # Not approved → revalidate must fail closed
    with pytest.raises(ApprovalError):
        await q.revalidate_db_approval(aid, expected_action="propose_quote", expected_payload=payload)

    # Owner rejects → revalidate still fails
    await q.decide(aid, decided_by="sam", approved=False, note="not yet")
    with pytest.raises(ApprovalError):
        await q.revalidate_db_approval(aid, expected_action="propose_quote", expected_payload=payload)

    # Owner approves → revalidate succeeds
    await q.decide(aid, decided_by="sam", approved=True, note="go")
    await q.revalidate_db_approval(aid, expected_action="propose_quote", expected_payload=payload)
    await conn.close()
