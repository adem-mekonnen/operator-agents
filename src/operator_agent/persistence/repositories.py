"""Repositories: the only place that writes SQL."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any


class Repositories:
    def __init__(self, conn, backend: str) -> None:
        self.conn = conn
        self.backend = backend

    async def log_action(
        self, actor: str, action: str, *,
        target_type: str | None = None,
        target_id: str | None = None,
        reason: str | None = None,
        policy_decision: str | None = None,
        trace_id: str | None = None,
    ) -> None:
        q = (
            "INSERT INTO action_ledger "
            "(actor, action, target_type, target_id, reason, policy_decision, trace_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)"
            if self.backend == "sqlite" else
            "INSERT INTO action_ledger "
            "(actor, action, target_type, target_id, reason, policy_decision, trace_id) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)"
        )
        await self.conn.execute(q, (actor, action, target_type, target_id, reason, policy_decision, trace_id))
        await self.conn.commit()

    async def suppress_contact(self, contact: str, reason: str, secret: str) -> None:
        contact_hash = hashlib.sha256(contact.encode()).hexdigest()
        hmac_key = (os.getenv("SUPPRESSION_HMAC_KEY") or secret).encode()
        tombstone = hmac.new(hmac_key, contact_hash.encode(), hashlib.sha256).hexdigest()
        if self.backend == "sqlite":
            await self.conn.execute(
                "INSERT OR IGNORE INTO suppression (contact_hash, reason, tombstone_hmac) VALUES (?, ?, ?)",
                (contact_hash, reason, tombstone),
            )
        else:
            await self.conn.execute(
                "INSERT INTO suppression (contact_hash, reason, tombstone_hmac) "
                "VALUES (%s, %s, %s) ON CONFLICT (contact_hash) DO NOTHING",
                (contact_hash, reason, tombstone),
            )
        await self.conn.commit()

    async def is_suppressed(self, contact: str) -> bool:
        contact_hash = hashlib.sha256(contact.encode()).hexdigest()
        q = "SELECT 1 FROM suppression WHERE contact_hash = ?" if self.backend == "sqlite"             else "SELECT 1 FROM suppression WHERE contact_hash = %s"
        cur = await self.conn.execute(q, (contact_hash,))
        row = await cur.fetchone()
        return row is not None

    async def claim_event(self, event_id: str) -> bool:
        if self.backend == "sqlite":
            cur = await self.conn.execute(
                "INSERT OR IGNORE INTO processed_events (event_id) VALUES (?)",
                (event_id,),
            )
            return cur.rowcount > 0
        else:
            cur = await self.conn.execute(
                "INSERT INTO processed_events (event_id) VALUES (%s) "
                "ON CONFLICT (event_id) DO NOTHING RETURNING event_id",
                (event_id,),
            )
            return (await cur.fetchone()) is not None

    async def enqueue_outbox(self, *, kind: str, idempotency_key: str, payload: dict) -> None:
        payload_json = json.dumps(payload, sort_keys=True)
        if self.backend == "sqlite":
            await self.conn.execute(
                "INSERT OR IGNORE INTO outbox (kind, idempotency_key, payload_json) "
                "VALUES (?, ?, ?)",
                (kind, idempotency_key, payload_json),
            )
        else:
            await self.conn.execute(
                "INSERT INTO outbox (kind, idempotency_key, payload_json) "
                "VALUES (%s, %s, %s) ON CONFLICT (idempotency_key) DO NOTHING",
                (kind, idempotency_key, payload_json),
            )
        await self.conn.commit()

    async def claim_outbox(self, *, lease_seconds: int = 30) -> list[dict[str, Any]]:
        lease_until = datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)
        now_iso = datetime.now(timezone.utc).isoformat()

        if self.backend == "sqlite":
            await self.conn.execute("BEGIN IMMEDIATE")
            cur = await self.conn.execute(
                "SELECT id, kind, idempotency_key, payload_json, control_epoch, attempts "
                "FROM outbox WHERE status IN ('pending','leased') AND "
                "(lease_until IS NULL OR lease_until < ?) LIMIT 10",
                (now_iso,),
            )
            rows = await cur.fetchall()
            ids = [r[0] for r in rows]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                await self.conn.execute(
                    f"UPDATE outbox SET status='leased', lease_until=?, attempts=attempts+1 "
                    f"WHERE id IN ({placeholders})",
                    (lease_until.isoformat(), *ids),
                )
            await self.conn.commit()
        else:
            cur = await self.conn.execute(
                "WITH cte AS ("
                "  SELECT id FROM outbox "
                "  WHERE status IN ('pending','leased') AND "
                "        (lease_until IS NULL OR lease_until < NOW()) "
                "  ORDER BY id "
                "  LIMIT 10 "
                "  FOR UPDATE SKIP LOCKED"
                ") UPDATE outbox o SET status='leased', lease_until=%s, attempts=attempts+1 "
                "FROM cte WHERE o.id = cte.id "
                "RETURNING o.id, o.kind, o.idempotency_key, o.payload_json, o.control_epoch, o.attempts",
                (lease_until,),
            )
            rows = await cur.fetchall()
            await self.conn.commit()

        out = []
        for r in rows:
            out.append({
                "id": r[0],
                "kind": r[1],
                "idempotency_key": r[2],
                "payload": json.loads(r[3]),
                "control_epoch": r[4],
                "attempts": r[5],
            })
        return out

    async def mark_outbox_sent(self, row_id: int) -> None:
        q = "UPDATE outbox SET status='sent', lease_until=NULL WHERE id = ?"             if self.backend == "sqlite" else             "UPDATE outbox SET status='sent', lease_until=NULL WHERE id = %s"
        await self.conn.execute(q, (row_id,))
        await self.conn.commit()

    async def mark_outbox_failed(self, row_id: int, error: str) -> None:
        q = "UPDATE outbox SET status='failed', last_error=? WHERE id = ?"             if self.backend == "sqlite" else             "UPDATE outbox SET status='failed', last_error=%s WHERE id = %s"
        await self.conn.execute(q, (error[:500], row_id))
        await self.conn.commit()

    async def set_kill_switch(self, enabled: bool) -> None:
        val = "1" if enabled else "0"
        if self.backend == "sqlite":
            await self.conn.execute(
                "INSERT INTO control_plane (key, value) VALUES ('kill_switch', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (val,),
            )
        else:
            await self.conn.execute(
                "INSERT INTO control_plane (key, value) VALUES ('kill_switch', %s) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (val,),
            )
        await self.conn.commit()

    async def is_kill_switch_on(self) -> bool:
        q = "SELECT value FROM control_plane WHERE key='kill_switch'"
        cur = await self.conn.execute(q)
        row = await cur.fetchone()
        return bool(row and row[0] == "1")
