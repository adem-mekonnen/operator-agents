"""FastAPI endpoint: /health, /contract, /approvals, /webhooks.

Run: uv run uvicorn operator_agent.endpoint.server:app --host 127.0.0.1 --port 8200
"""
from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Request

from operator_agent.config import load_settings
from operator_agent.integrations.delivery_harness_client import DeliveryHarnessClient
from operator_agent.policy.approval_queue import ApprovalError, ApprovalQueue
from operator_agent.persistence.database import Database
from operator_agent.persistence.repositories import Repositories
from operator_agent.registry_loader import load_registry
from operator_agent.workers import webhook_receiver

app = FastAPI(title="Operator Agent Endpoint")

_settings = load_settings()


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "service": "operator-agent-final"}


@app.get("/contract")
async def contract() -> dict[str, Any]:
    client = DeliveryHarnessClient()
    return {"factory_contract": client.describe()}


@app.get("/approvals")
async def list_approvals() -> dict[str, Any]:
    db = Database()
    conn = await db.connect()
    try:
        cur = await conn.execute(
            "SELECT id, thread_id, action, risk_level, status, decided_by, decided_at "
            "FROM approvals ORDER BY id DESC LIMIT 50"
        )
        rows = await cur.fetchall()
        return {"approvals": [
            {"id": r[0], "thread_id": r[1], "action": r[2], "risk_level": r[3],
             "status": r[4], "decided_by": r[5], "decided_at": r[6]}
            for r in rows
        ]}
    finally:
        await conn.close()


@app.post("/approvals/{approval_id}/decide")
async def decide_approval(approval_id: int, body: dict[str, Any]) -> dict[str, Any]:
    if "decided_by" not in body or "approved" not in body:
        raise HTTPException(status_code=400, detail="decided_by and approved required")
    db = Database()
    conn = await db.connect()
    try:
        q = ApprovalQueue(conn, db.backend)
        await q.decide(
            approval_id,
            decided_by=body["decided_by"],
            approved=bool(body["approved"]),
            note=body.get("note", ""),
        )
        return {"approval_id": approval_id, "status": "recorded"}
    finally:
        await conn.close()


@app.post("/webhooks/{source}")
async def receive_webhook(source: str, request: Request) -> dict[str, Any]:
    raw = await request.body()
    sig = request.headers.get("X-Signature", "")
    ts_raw = request.headers.get("X-Timestamp", "0")
    event_id = request.headers.get("X-Event-Id", "")
    secret = _settings.factory_contract_token

    if not event_id:
        raise HTTPException(status_code=400, detail="X-Event-Id header required")

    db = Database()
    conn = await db.connect()
    try:
        repos = Repositories(conn, db.backend)
        try:
            result = await webhook_receiver.receive(
                raw_body=raw,
                signature_header=sig,
                timestamp=float(ts_raw),
                event_id=event_id,
                secret=secret,
                repos=repos,
            )
        except webhook_receiver.WebhookError as exc:
            raise HTTPException(status_code=401, detail=str(exc))
        return result
    finally:
        await conn.close()
