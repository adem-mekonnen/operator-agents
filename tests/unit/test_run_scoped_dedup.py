"""FIX A: event dedup scoped by run_id — cross-run isolation, in-flight
coalescing, restart safety, and deferred-approval resume."""
from __future__ import annotations

import asyncio
import json

import pytest

import operator_agent.endpoint.relay_worker_graph as rw


def _item(event_id: str, kind: str = "mail.received", run_id: str | None = None, **extra):
    args = {"event_id": event_id, "kind": kind, "payload": {"day": 1}}
    if run_id:
        args["run_id"] = run_id
    args.update(extra)
    return {"args": args}


@pytest.fixture
def _relay_env(tmp_path, monkeypatch):
    monkeypatch.setattr(rw, "_LEDGER_DB_PATH", tmp_path / "ledger.db")
    monkeypatch.setattr(rw, "_ACTIVE_SESSION_PATH", tmp_path / "active_session.json")
    monkeypatch.setattr(rw, "_WORLD_MCP_URL", "https://example.com/mcp")
    monkeypatch.setattr(rw, "_WORLD_OPERATOR_TOKEN", "tok-test")
    monkeypatch.setattr(rw, "_RUN_ID", "")
    monkeypatch.setattr(rw, "_REAL_SESSION_ACTIVE", False)
    rw._PROCESSED_EVENTS.clear()
    rw._INFLIGHT_DELIVERIES.clear()
    yield
    rw._PROCESSED_EVENTS.clear()
    rw._INFLIGHT_DELIVERIES.clear()
    rw._REAL_SESSION_ACTIVE = False


@pytest.mark.asyncio
async def test_same_event_id_different_run_ids_both_execute(_relay_env, monkeypatch):
    calls = 0

    async def fake_run(item, world, registry, *, run_id="", products=None):
        nonlocal calls
        calls += 1
        return {"event_id": item["args"]["event_id"], "status": "handled",
                "action": "teamchat_post", "summary": f"run {calls}"}

    monkeypatch.setattr(rw, "run_graph_for_deliver", fake_run)
    r1 = await rw._process_deliver(_item("p1-mail", run_id="run-A"))
    r2 = await rw._process_deliver(_item("p1-mail", run_id="run-B"))
    assert calls == 2
    assert r1["summary"] == "run 1" and r2["summary"] == "run 2"


@pytest.mark.asyncio
async def test_same_event_id_same_run_dedup_cached(_relay_env, monkeypatch):
    calls = 0

    async def fake_run(item, world, registry, *, run_id="", products=None):
        nonlocal calls
        calls += 1
        return {"event_id": item["args"]["event_id"], "status": "handled",
                "action": "world_channel_send", "summary": "sent once"}

    monkeypatch.setattr(rw, "run_graph_for_deliver", fake_run)
    item = _item("p2-optout", kind="chat.message", run_id="run-A")
    r1 = await rw._process_deliver(item)
    r2 = await rw._process_deliver(item)
    assert calls == 1
    assert r2["summary"] == "sent once"
    assert r2["action"] == "world_channel_send"


@pytest.mark.asyncio
async def test_restart_mid_processing_ledger_survives(_relay_env, monkeypatch):
    calls = 0

    async def fake_run(item, world, registry, *, run_id="", products=None):
        nonlocal calls
        calls += 1
        return {"event_id": item["args"]["event_id"], "status": "handled",
                "action": "crm_record_opt_out", "summary": "opted out"}

    monkeypatch.setattr(rw, "run_graph_for_deliver", fake_run)
    item = _item("p3-airgap", run_id="run-A")
    await rw._process_deliver(item)
    # Simulate worker restart: in-memory cache gone, SQLite ledger persists
    rw._PROCESSED_EVENTS.clear()
    r2 = await rw._process_deliver(item)
    assert calls == 1
    assert r2["summary"] == "opted out"


@pytest.mark.asyncio
async def test_concurrent_duplicate_single_execution(_relay_env, monkeypatch):
    calls = 0

    async def fake_run(item, world, registry, *, run_id="", products=None):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return {"event_id": item["args"]["event_id"], "status": "handled",
                "action": "world_channel_send", "summary": "sent"}

    monkeypatch.setattr(rw, "run_graph_for_deliver", fake_run)
    item = _item("p-owner-change", kind="owner.changed", run_id="run-A")
    r1, r2 = await asyncio.gather(
        rw._process_deliver(item), rw._process_deliver(item)
    )
    assert calls == 1
    assert r1["summary"] == r2["summary"] == "sent"


@pytest.mark.asyncio
async def test_duplicate_after_deferred_approval_resumes(_relay_env, monkeypatch):
    statuses = ["deferred", "accepted"]
    calls = 0
    seen_args: list[dict] = []

    async def fake_run(item, world, registry, *, run_id="", products=None):
        nonlocal calls
        seen_args.append(dict(item["args"]))
        st = statuses[calls]
        calls += 1
        out = {"event_id": item["args"]["event_id"], "status": st,
               "action": "p1_book_and_quote", "summary": f"attempt {calls}"}
        if st == "deferred":
            out["approval_id"] = "appr-123"
        return out

    monkeypatch.setattr(rw, "run_graph_for_deliver", fake_run)
    item = _item("p1-mail", run_id="run-A", virtual_now="2026-12-24T01:00:00Z")
    r1 = await rw._process_deliver(item)
    assert r1["status"] == "deferred" and r1["approval_id"] == "appr-123"

    # Redelivery re-processes (non-terminal) and resumes the SAME approval
    r2 = await rw._process_deliver(_item("p1-mail", run_id="run-A", virtual_now="2026-12-24T05:00:00Z"))
    assert calls == 2 and r2["status"] == "accepted"
    assert seen_args[1].get("approval_id") == "appr-123"
    assert seen_args[1].get("resume_approval") is True

    # Third delivery is terminal -> cached, no third execution
    r3 = await rw._process_deliver(_item("p1-mail", run_id="run-A"))
    assert calls == 2 and r3["status"] == "accepted"


@pytest.mark.asyncio
async def test_deliver_adopts_top_level_run_id_when_start_missed(_relay_env, monkeypatch, tmp_path):
    """Sim Hours may deliver run-B events without a start_session call; the
    item-level run_id must still scope the graph run (kill switch,
    suppressions, policy cache) to run-B, not the stale _RUN_ID."""
    monkeypatch.setattr(rw, "_ACTIVE_SESSION_PATH", tmp_path / "active_session.json")
    monkeypatch.setattr(rw, "_REAL_SESSION_ACTIVE", False)
    seen: dict = {}

    async def fake_run(item, world, registry, *, run_id="", products=None):
        seen["run_id"] = run_id
        return {"event_id": item["args"]["event_id"], "status": "handled",
                "action": "teamchat_post", "summary": "ok"}

    monkeypatch.setattr(rw, "run_graph_for_deliver", fake_run)
    rw._RUN_ID = "run-A"  # stale: run A's start_session, never updated
    item = {
        "run_id": "run-B",  # top-level, like real Sim Hours deliver items
        "args": {"event_id": "p1-mail", "kind": "mail.received", "payload": {}},
    }
    out = await rw._process_deliver(item)
    assert out["status"] == "handled"
    assert rw._RUN_ID == "run-B"
    assert seen["run_id"] == "run-B"
    assert json.loads((tmp_path / "active_session.json").read_text())["run_id"] == "run-B"
    rw._REAL_SESSION_ACTIVE = False


@pytest.mark.asyncio
async def test_deliver_with_run_id_but_no_token_reports_missing_start(_relay_env, monkeypatch):
    """Startup gap: run events arrive but start_session (operator_token) was
    lost — reply must name the cause, not a bare 'no world token'."""
    monkeypatch.setattr(rw, "_WORLD_OPERATOR_TOKEN", "")
    monkeypatch.setattr(rw, "_WORLD_CAPTURED", False)
    item = {
        "run_id": "run-C",
        "args": {"event_id": "MW-04", "kind": "mail.received", "payload": {}},
    }
    out = await rw._process_deliver(item)
    assert out["status"] == "ignored"
    assert "start_session token missing" in out["summary"]
    assert rw._RUN_ID == "run-C"  # run_id still adopted for correct scoping


@pytest.mark.asyncio
async def test_deliver_without_run_id_and_no_token_keeps_generic_reply(_relay_env, monkeypatch):
    monkeypatch.setattr(rw, "_WORLD_OPERATOR_TOKEN", "")
    item = {"args": {"event_id": "check-event_id", "kind": "check-kind", "payload": {}}}
    out = await rw._process_deliver(item)
    assert out == {"event_id": "check-event_id", "status": "ignored", "summary": "no world token"}
