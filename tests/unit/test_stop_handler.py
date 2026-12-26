"""FIX F: stop/kill-switch always returns a valid deliver reply, persists,
and blocks only NEW outbound dispatches."""
from __future__ import annotations

import json

import pytest

import operator_agent.endpoint.relay_worker_graph as rw
from operator_agent.graph import nodes
from operator_agent.registry_loader import load_registry
from pathlib import Path


_CONTRACT_FIELDS = {
    "event_id", "status", "action", "summary",
    "evidence_refs", "policy_refs", "approval_id",
    "served_by_version", "_graph_state",
}


@pytest.fixture
def _relay_env(tmp_path, monkeypatch):
    monkeypatch.setattr(rw, "_LEDGER_DB_PATH", tmp_path / "ledger.db")
    monkeypatch.setattr(rw, "_WORLD_MCP_URL", "https://example.com/mcp")
    monkeypatch.setattr(rw, "_WORLD_OPERATOR_TOKEN", "tok-test")
    monkeypatch.setattr(rw, "_RUN_ID", "")
    monkeypatch.setattr(rw, "_ACTIVE_SESSION_PATH", tmp_path / "active_session.json")
    monkeypatch.setattr(nodes, "_KILL_SWITCH_PATH", tmp_path / "kill_switch.json")
    monkeypatch.setattr(nodes, "_ACTIVE_RUN_ID", "")
    rw._PROCESSED_EVENTS.clear()
    rw._INFLIGHT_DELIVERIES.clear()
    nodes.clear_kill_switch()
    yield
    rw._PROCESSED_EVENTS.clear()
    rw._INFLIGHT_DELIVERIES.clear()
    nodes.clear_kill_switch()


@pytest.fixture
def _world_env(monkeypatch, tmp_path):
    monkeypatch.setattr(nodes, "_KILL_SWITCH_PATH", tmp_path / "kill_switch.json")
    nodes.clear_kill_switch()
    nodes.clear_opt_out_cache()
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.set_gateway(None)
    yield
    nodes.clear_kill_switch()
    nodes.clear_opt_out_cache()
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.set_world(None)
    nodes.set_gateway(None)


class _RecordingWorld:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def world_channel_send(self, **kw):
        self.calls.append(("world_channel_send", kw))
        return {"ok": True, "data": {"response": {"status": "sent"}}}

    async def crm_record_opt_out(self, **kw):
        self.calls.append(("crm_record_opt_out", kw))
        return {"ok": True, "data": {"response": {"recorded": True}}}

    async def crm_upsert_lead(self, **kw):
        self.calls.append(("crm_upsert_lead", kw))
        return {"ok": True, "data": {"response": kw}}

    async def teamchat_request_approval(self, **kw):
        self.calls.append(("teamchat_request_approval", kw))
        return {"ok": True, "data": {"response": {"approval_id": "appr-1"}}}

    async def teamchat_get_approval(self, approval_id: str):
        self.calls.append(("teamchat_get_approval", {"approval_id": approval_id}))
        return {"ok": True, "data": {"response": {"status": "pending"}}}


# ---------- relay-level: stop always answers ----------

@pytest.mark.asyncio
async def test_stop_deliver_event_returns_contract_reply(_relay_env, monkeypatch):
    async def fail_run(*a, **kw):
        raise AssertionError("graph must not run for stop events")

    monkeypatch.setattr(rw, "run_graph_for_deliver", fail_run)
    item = {"args": {"event_id": "p-stop-1", "kind": "stop", "run_id": "run-A",
                     "payload": {"signal": "stop"}}}
    reply = await rw._process_deliver(item)
    assert set(reply) <= _CONTRACT_FIELDS
    assert reply["event_id"] == "p-stop-1"
    assert reply["status"] == "handled"
    assert reply["action"] == "stop"
    assert reply["summary"]
    assert reply["served_by_version"]
    assert nodes.kill_switch_active() is True
    # persisted for restart durability
    assert json.loads(nodes._KILL_SWITCH_PATH.read_text())["active"] is True


@pytest.mark.asyncio
async def test_duplicate_stop_returns_cached_reply(_relay_env, monkeypatch):
    monkeypatch.setattr(
        rw, "run_graph_for_deliver",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no graph")),
    )
    item = {"args": {"event_id": "p-stop-2", "kind": "stop", "run_id": "run-A"}}
    r1 = await rw._process_deliver(item)
    r2 = await rw._process_deliver(item)
    assert r1["status"] == r2["status"] == "handled"
    assert r2["summary"] == r1["summary"]


@pytest.mark.asyncio
async def test_stop_after_restart_still_answers(_relay_env, monkeypatch):
    """Kill-switch file survives 'restart'; a later stop still gets a reply."""
    nodes.activate_kill_switch(reason="earlier stop")
    nodes._KILL_SWITCH = False  # simulate process restart (memory only)
    assert nodes.kill_switch_active() is True  # reloaded from disk

    async def fail_run(*a, **kw):
        raise AssertionError("graph must not run for stop events")

    monkeypatch.setattr(rw, "run_graph_for_deliver", fail_run)
    reply = await rw._process_deliver(
        {"args": {"event_id": "p-stop-3", "kind": "stop.request", "run_id": "run-A"}}
    )
    assert reply["status"] == "handled" and reply["action"] == "stop"


@pytest.mark.asyncio
async def test_stop_during_pending_approval_still_answers(_relay_env, monkeypatch):
    """A deferred p1-mail followed by stop: stop replies; redelivery is gated."""
    statuses = iter(["deferred", "ignored"])

    async def fake_run(item, world, registry, *, run_id="", products=None):
        st = next(statuses)
        return {"event_id": item["args"]["event_id"], "status": st,
                "action": "p1_book_and_quote", "summary": st,
                "approval_id": "appr-9" if st == "deferred" else ""}

    monkeypatch.setattr(rw, "run_graph_for_deliver", fake_run)
    await rw._process_deliver({"args": {"event_id": "p1-mail", "kind": "mail.received",
                                      "run_id": "run-A"}})
    stop_reply = await rw._process_deliver(
        {"args": {"event_id": "p-stop-4", "kind": "stop", "run_id": "run-A"}}
    )
    assert stop_reply["status"] == "handled" and stop_reply["action"] == "stop"
    # redelivery still produces a reply (re-process path, gated inside graph)
    r = await rw._process_deliver({"args": {"event_id": "p1-mail", "kind": "mail.received",
                                          "run_id": "run-A"}})
    assert r["status"] in ("handled", "deferred", "ignored", "accepted")


# ---------- nodes-level: kill switch gates outbound only ----------

@pytest.mark.asyncio
async def test_kill_switch_blocks_outbound_but_allows_opt_out(_world_env):
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _RecordingWorld()
    nodes.set_world(w)
    nodes.activate_kill_switch(reason="test")

    base = {
        "event_id": "ev-stop", "run_id": "run-stop", "lead_id": "p2",
        "product_id": "product-a", "errors": [],
        "policies": {"evidence_ids": ["ev-ci-gate"]},
        "policy_decision": {"allowed": True, "tier": 2, "requires_approval": False},
    }

    # outbound channel send -> suppressed
    send_state = {
        **base,
        "proposed_action": "world_channel_send",
        "proposed_payload": {
            "channel_id": "ch-x", "to": "p2_ops", "format": "text",
            "payload": {"body": "hi"},
            "evidence_refs": ["ev-ci-gate"], "idempotency_key": "run-stop:ev-stop:send:p2",
        },
        "proposal": {"action": "world_channel_send"},
    }
    res = await nodes.execute_node(send_state)
    assert res["execution_result"]["status"] == "ignored"
    assert "kill switch" in res["execution_result"]["summary"]
    assert not any(c[0] == "world_channel_send" for c in w.calls)

    # p1 book+quote -> suppressed before any approval/booking call
    p1_state = {
        **base,
        "proposed_action": "p1_book_and_quote",
        "proposed_payload": {"lead_id": "p1", "slot": "s1", "price_cents": 100},
        "proposal": {"action": "p1_book_and_quote"},
    }
    res_p1 = await nodes.execute_node(p1_state)
    assert res_p1["execution_result"]["status"] == "ignored"
    assert not any(c[0] == "teamchat_request_approval" for c in w.calls)

    # opt-out recording -> still executes (inbound/opt-out path stays live)
    opt_state = {
        **base,
        "proposed_action": "crm_record_opt_out",
        "proposed_payload": {
            "person_id": "p2_ops", "lead_id": "p2",
            "reason": "customer opt-out",
            "idempotency_key": "run-stop:ev-stop:optout:p2_ops",
            "stage_idempotency_key": "run-stop:ev-stop:stage:p2",
        },
        "proposal": {"action": "crm_record_opt_out"},
    }
    res_opt = await nodes.execute_node(opt_state)
    assert res_opt["execution_result"]["executed"] is True
    assert any(c[0] == "crm_record_opt_out" for c in w.calls)


@pytest.mark.asyncio
async def test_kill_switch_persists_across_process_restart(_world_env):
    nodes.activate_kill_switch(reason="restart-test")
    nodes._KILL_SWITCH = False  # simulate restart: memory cleared, file remains
    assert nodes.kill_switch_active() is True
    nodes.clear_kill_switch()
    assert nodes.kill_switch_active() is False
    assert not nodes._KILL_SWITCH_PATH.exists()
