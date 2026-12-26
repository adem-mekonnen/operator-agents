"""Negative tests for policy engine, evidence guard, approval queue."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from operator_agent.policy.approval_queue import ApprovalError, ApprovalQueue
from operator_agent.policy.engine import (
    classify,
    validate_pricing,
)
from operator_agent.policy.evidence_guard import (
    EvidenceGuardError,
    verify_claim,
)
from operator_agent.persistence.database import Database


# ---------- policy engine ----------

def test_unknown_action_fails_closed():
    d = classify("delete_everything")
    assert d.allowed is False
    assert d.tier == -1
    assert "fail closed" in d.reason


def test_known_tier2_requires_approval():
    d = classify("propose_outreach")
    assert d.allowed is True
    assert d.tier == 2
    assert d.requires_approval is True


def test_known_tier0_auto_allowed():
    d = classify("harness.order_status")
    assert d.allowed is True
    assert d.tier == 0
    assert d.requires_approval is False


def test_pricing_rejects_invented_amount():
    class _Reg:
        products = {
            "delivery-harness": {
                "pricing": {"currency": "EUR", "tiers": [
                    {"name": "pilot", "amount": 0},
                    {"name": "standard", "amount": 4900},
                ]}
            }
        }
    ok, reason = validate_pricing(
        {"product_id": "delivery-harness", "amount": 9999},
        _Reg(),
    )
    assert ok is False
    assert "not in registry prices" in reason


def test_pricing_accepts_registry_amount():
    class _Reg:
        products = {
            "delivery-harness": {
                "pricing": {"currency": "EUR", "tiers": [
                    {"name": "standard", "amount": 4900},
                ]}
            }
        }
    ok, reason = validate_pricing(
        {"product_id": "delivery-harness", "amount": 4900},
        _Reg(),
    )
    assert ok is True


# ---------- evidence guard ----------

def test_forged_claim_id_fails_closed():
    registry_products = {
        "delivery-harness": {
            "claims": [
                {"claim_id": "C-DH-001", "evidence_file": "evidence/week2_pytest_summary.txt"}
            ]
        }
    }
    with pytest.raises(EvidenceGuardError) as exc:
        verify_claim(
            claim_id="C-FORGED-999",
            evidence_file="evidence/week2_pytest_summary.txt",
            project_root=Path("."),
            registry_products=registry_products,
        )
    assert "Unknown claim_id" in str(exc.value)


def test_evidence_file_mismatch_fails_closed():
    registry_products = {
        "delivery-harness": {
            "claims": [
                {"claim_id": "C-DH-001", "evidence_file": "evidence/week2_pytest_summary.txt"}
            ]
        }
    }
    with pytest.raises(EvidenceGuardError) as exc:
        verify_claim(
            claim_id="C-DH-001",
            evidence_file="evidence/week2_RESULTS.md",
            project_root=Path("."),
            registry_products=registry_products,
        )
    assert "declares evidence_file" in str(exc.value)


# ---------- approval queue ----------

@pytest.mark.asyncio
async def test_approval_revalidation_fails_when_not_approved(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("STORE_BACKEND", "sqlite")
    monkeypatch.setenv("DB_URI", f"sqlite+aiosqlite:///{db_path}")

    db = Database()
    await db.init()
    conn = await db.connect()
    q = ApprovalQueue(conn, "sqlite")

    aid = await q.create(
        thread_id="t1", action="propose_quote",
        payload={"product_id": "delivery-harness", "amount": 4900},
        risk_level="medium",
    )
    # Not yet decided → revalidate must fail
    with pytest.raises(ApprovalError) as exc:
        await q.revalidate_db_approval(
            aid, expected_action="propose_quote",
            expected_payload={"product_id": "delivery-harness", "amount": 4900},
        )
    assert "not 'approved'" in str(exc.value)

    # Approve it → revalidate succeeds
    await q.decide(aid, decided_by="sam", approved=True, note="ok")
    await q.revalidate_db_approval(
        aid, expected_action="propose_quote",
        expected_payload={"product_id": "delivery-harness", "amount": 4900},
    )

    # Payload tampered → revalidate must fail
    with pytest.raises(ApprovalError) as exc:
        await q.revalidate_db_approval(
            aid, expected_action="propose_quote",
            expected_payload={"product_id": "delivery-harness", "amount": 99999},
        )
    assert "payload hash mismatch" in str(exc.value)

    await conn.close()
