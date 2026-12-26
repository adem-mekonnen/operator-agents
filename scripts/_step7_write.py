"""Step 7 writer — policy engine, evidence guard, approval queue, interrupt node, tests."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def w(rel: str, content: str) -> None:
    p = ROOT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {rel}")

# ---------- policy/engine.py ----------
w("src/operator_agent/policy/engine.py", '''"""Fail-closed policy engine.

Design:
- KNOWN_ACTIONS is the complete allowlist. Anything else → DENY (fail closed).
- 4 tiers:
    tier 0 — read-only / informational (auto-allow)
    tier 1 — internal state change (auto-allow with audit)
    tier 2 — outbound commercial (requires owner approval)
    tier 3 — destructive or irreversible (requires owner approval + revalidation)
- Risk classification derived from tier.
- Anti-tamper pricing: prices must come from product registry; agents cannot invent.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from operator_agent.registry_loader import LoadedRegistry


# Complete allowlist — anything not listed fails closed.
KNOWN_ACTIONS: dict[str, dict[str, Any]] = {
    # tier 0: read-only
    "read_evidence":           {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "harness.order_status":    {"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "inspect_component_health":{"tier": 0, "risk": "low",    "outbound": False, "destructive": False},
    "inspect_deployment_history":{"tier": 0, "risk": "low",  "outbound": False, "destructive": False},
    # tier 1: internal state
    "route_to_specialist":     {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "summarize_state":         {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "submit_incident_finding": {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    "recommend_remediation":   {"tier": 1, "risk": "low",    "outbound": False, "destructive": False},
    # tier 2: outbound commercial (owner approval)
    "propose_outreach":        {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "propose_quote":           {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "propose_reply":           {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "propose_booking":         {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "propose_pilot":           {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    "harness.submit_order":    {"tier": 2, "risk": "medium", "outbound": True,  "destructive": False},
    # tier 3: destructive / irreversible
    "delete_contact":          {"tier": 3, "risk": "high",   "outbound": False, "destructive": True},
    "purge_thread":            {"tier": 3, "risk": "high",   "outbound": False, "destructive": True},
}


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    reason: str
    tier: int
    risk: str
    requires_approval: bool
    action: str


def classify(action: str) -> PolicyDecision:
    """Fail-closed classification. Unknown action → deny."""
    meta = KNOWN_ACTIONS.get(action)
    if meta is None:
        return PolicyDecision(
            allowed=False,
            reason=f"Unknown action '{action}' — fail closed",
            tier=-1,
            risk="unknown",
            requires_approval=False,
            action=action,
        )
    tier = meta["tier"]
    return PolicyDecision(
        allowed=True,
        reason="known action",
        tier=tier,
        risk=meta["risk"],
        requires_approval=tier >= 2,
        action=action,
    )


def validate_pricing(
    proposal: dict[str, Any],
    registry: LoadedRegistry,
) -> tuple[bool, str]:
    """Anti-tamper pricing: any price in proposal must match the product registry."""
    product_id = proposal.get("product_id")
    if not product_id:
        return True, "no product_id — nothing to price"
    product = registry.products.get(product_id)
    if not product:
        return False, f"unknown product_id '{product_id}'"
    tiers = {t["name"]: float(t["amount"]) for t in product["pricing"]["tiers"]}
    proposed = proposal.get("amount")
    if proposed is None:
        return True, "no amount in proposal"
    try:
        proposed_f = float(proposed)
    except (TypeError, ValueError):
        return False, f"non-numeric amount: {proposed!r}"
    if proposed_f not in set(tiers.values()):
        return False, (
            f"proposed amount {proposed_f} not in registry prices for "
            f"{product_id}: {sorted(tiers.values())}"
        )
    return True, "price matches registry"
''')

# ---------- policy/evidence_guard.py ----------
w("src/operator_agent/policy/evidence_guard.py", '''"""Evidence guard: every commercial claim must bind to a verified evidence file.

Uses evidence/manifest.json (SHA-256 per file) written in Step 3.
Claims are looked up by claim_id in product registry; evidence_file must:
  - exist inside evidence/
  - have the exact SHA-256 recorded in manifest.json
  - not be modified since Step 3
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


class EvidenceGuardError(Exception):
    """Raised when a claim cannot be verified."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(project_root: Path) -> dict[str, dict[str, Any]]:
    manifest_path = project_root / "evidence" / "manifest.json"
    if not manifest_path.is_file():
        raise EvidenceGuardError(
            f"Evidence manifest missing: {manifest_path} — run build_evidence_manifest.py"
        )
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def verify_claim(
    claim_id: str,
    evidence_file: str,
    project_root: Path,
    registry_products: dict[str, dict[str, Any]],
) -> None:
    """Raise EvidenceGuardError if claim cannot be verified."""
    if not claim_id:
        raise EvidenceGuardError("Missing claim_id")

    # Find the claim in any product registry entry.
    found = None
    for product in registry_products.values():
        for c in product.get("claims", []):
            if c.get("claim_id") == claim_id:
                found = c
                break
        if found:
            break
    if not found:
        raise EvidenceGuardError(f"Unknown claim_id '{claim_id}' — not in any product registry")

    # evidence_file must match what is recorded for this claim
    if found["evidence_file"] != evidence_file:
        raise EvidenceGuardError(
            f"Claim '{claim_id}' declares evidence_file '{found['evidence_file']}' "
            f"but '{evidence_file}' was supplied"
        )

    # File must live under evidence/ (path traversal protection)
    ev_root = (project_root / "evidence").resolve()
    target = (project_root / evidence_file).resolve()
    try:
        target.relative_to(ev_root)
    except ValueError:
        raise EvidenceGuardError(
            f"evidence_file '{evidence_file}' escapes evidence/ directory"
        )

    if not target.is_file():
        raise EvidenceGuardError(f"Evidence file not found: {target}")

    # SHA-256 must match manifest
    manifest = load_manifest(project_root)
    fname = Path(evidence_file).name
    if fname not in manifest:
        raise EvidenceGuardError(
            f"Evidence file '{fname}' not in manifest.json — tampering suspected"
        )
    expected = manifest[fname]["sha256"]
    actual = _sha256(target)
    if actual != expected:
        raise EvidenceGuardError(
            f"Evidence file '{fname}' SHA-256 mismatch: "
            f"expected {expected[:12]}…, got {actual[:12]}…"
        )


def verify_proposal_claims(
    proposal: dict[str, Any],
    project_root: Path,
    registry_products: dict[str, dict[str, Any]],
) -> None:
    """A proposal carries a list of {claim_id, evidence_file} — verify all."""
    for claim in proposal.get("claims", []):
        verify_claim(
            claim_id=claim.get("claim_id", ""),
            evidence_file=claim.get("evidence_file", ""),
            project_root=project_root,
            registry_products=registry_products,
        )
''')

# ---------- policy/approval_queue.py ----------
w("src/operator_agent/policy/approval_queue.py", '''"""Authoritative approval lifecycle stored in SQL.

Rules:
- Approvals are created with status='pending'.
- Owner decision writes decided_by, decided_at, status='approved'|'rejected'.
- Before executing an approved action, revalidate_db_approval() must run.
  It re-reads the row from the DB and confirms status is still 'approved'
  and the payload hash matches. This catches:
    - stale approvals (already executed once)
    - tampered payloads (owner approved X but agent tries to execute Y)
"""
from __future__ import annotations

import hashlib
import json
from typing import Any


class ApprovalError(Exception):
    pass


def _payload_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


class ApprovalQueue:
    def __init__(self, conn, backend: str) -> None:
        self.conn = conn
        self.backend = backend

    async def create(
        self,
        *,
        thread_id: str,
        action: str,
        payload: dict[str, Any],
        risk_level: str,
    ) -> int:
        payload_json = json.dumps(payload, sort_keys=True)
        if self.backend == "sqlite":
            cur = await self.conn.execute(
                "INSERT INTO approvals (thread_id, action, payload_json, risk_level) "
                "VALUES (?, ?, ?, ?)",
                (thread_id, action, payload_json, risk_level),
            )
        else:
            cur = await self.conn.execute(
                "INSERT INTO approvals (thread_id, action, payload_json, risk_level) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                (thread_id, action, payload_json, risk_level),
            )
        await self.conn.commit()
        row_id = cur.lastrowid if self.backend == "sqlite" else (await cur.fetchone())[0]
        return int(row_id)

    async def decide(
        self,
        approval_id: int,
        *,
        decided_by: str,
        approved: bool,
        note: str = "",
    ) -> None:
        status = "approved" if approved else "rejected"
        if self.backend == "sqlite":
            await self.conn.execute(
                "UPDATE approvals SET status=?, decided_by=?, decision_note=?, "
                "decided_at=datetime('now'), updated_at=datetime('now') WHERE id=?",
                (status, decided_by, note, approval_id),
            )
        else:
            await self.conn.execute(
                "UPDATE approvals SET status=%s, decided_by=%s, decision_note=%s, "
                "decided_at=NOW(), updated_at=NOW() WHERE id=%s",
                (status, decided_by, note, approval_id),
            )
        await self.conn.commit()

    async def revalidate_db_approval(
        self,
        approval_id: int,
        *,
        expected_action: str,
        expected_payload: dict[str, Any],
    ) -> None:
        """Fail closed if the approval is not in approved state or payload changed."""
        q = "SELECT status, action, payload_json FROM approvals WHERE id = ?" \
            if self.backend == "sqlite" else \
            "SELECT status, action, payload_json FROM approvals WHERE id = %s"
        cur = await self.conn.execute(q, (approval_id,))
        row = await cur.fetchone()
        if row is None:
            raise ApprovalError(f"Approval {approval_id} not found")
        status, action, payload_json = row
        if status != "approved":
            raise ApprovalError(
                f"Approval {approval_id} is '{status}', not 'approved' — fail closed"
            )
        if action != expected_action:
            raise ApprovalError(
                f"Approval {approval_id} was for '{action}', not '{expected_action}'"
            )
        actual_hash = _payload_hash(json.loads(payload_json))
        expected_hash = _payload_hash(expected_payload)
        if actual_hash != expected_hash:
            raise ApprovalError(
                f"Approval {approval_id} payload hash mismatch — payload was tampered"
            )
''')

# ---------- graph/interrupts.py ----------
w("src/operator_agent/graph/interrupts.py", '''"""LangGraph interrupt-based approval node.

Approval flow:
  graph → node submits → hits this node → interrupt() saves state and pauses
  → owner approves (via API) → resume graph with same thread_id → this node re-runs
  → execution proceeds only if approval status is 'approved' after DB revalidation.

IMPORTANT: interrupt() must be the FIRST operation in the node. Anything before it
will re-execute on resume.
"""
from __future__ import annotations

from typing import Any

from langgraph.types import interrupt


def await_approval_node(state: dict[str, Any]) -> dict[str, Any]:
    """Pause for owner approval. On resume, state['__interrupt__'] contains the decision."""
    decision = interrupt({
        "kind": "approval_request",
        "thread_id": state.get("thread_id"),
        "action": state.get("proposed_action"),
        "payload": state.get("proposed_payload"),
        "risk_level": state.get("risk_level"),
        "approval_id": state.get("approval_id"),
    })
    # decision is whatever the caller passed to resume(); expected shape:
    # {"approved": bool, "approval_id": int}
    if not isinstance(decision, dict) or "approved" not in decision:
        return {"approval_decision": {"approved": False, "reason": "malformed decision"}}
    return {"approval_decision": decision}
''')

# ---------- tests/unit/test_policy_and_approvals.py ----------
w("tests/unit/test_policy_and_approvals.py", '''"""Negative tests for policy engine, evidence guard, approval queue."""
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
''')

print("\\nStep 7 files written.")