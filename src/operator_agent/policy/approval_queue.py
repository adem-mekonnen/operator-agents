"""Authoritative approval lifecycle stored in SQL.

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
        q = "SELECT status, action, payload_json FROM approvals WHERE id = ?"             if self.backend == "sqlite" else             "SELECT status, action, payload_json FROM approvals WHERE id = %s"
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
