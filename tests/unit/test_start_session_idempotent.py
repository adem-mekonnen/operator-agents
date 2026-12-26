"""Idempotent start_session / stop: same key -> first answer verbatim, no side effects."""
from __future__ import annotations

import pytest

import operator_agent.endpoint.relay_worker_graph as rw
import operator_agent.graph.nodes as nodes


@pytest.fixture
def _idem_env(tmp_path, monkeypatch):
    monkeypatch.setattr(rw, "_LEDGER_DB_PATH", tmp_path / "ledger.db")
    monkeypatch.setattr(nodes, "_KILL_SWITCH_PATH", tmp_path / "kill_switch.json")
    monkeypatch.setattr(rw, "_RUN_ID", "")
    rw._PROCESSED_EVENTS.clear()
    rw._INFLIGHT_CALLS.clear()
    calls = {"capture": 0, "tools": 0, "probe": 0, "activate": 0}

    def fake_capture(args):
        calls["capture"] += 1

    async def fake_tools():
        calls["tools"] += 1

    async def fake_probe():
        calls["probe"] += 1

    def fake_activate(reason="", run_id=""):
        calls["activate"] += 1

    monkeypatch.setattr(rw, "_capture_world", fake_capture)
    monkeypatch.setattr(rw, "_log_world_tools", fake_tools)
    monkeypatch.setattr(rw, "_probe_world", fake_probe)
    monkeypatch.setattr(rw, "activate_kill_switch", fake_activate)
    monkeypatch.setattr(rw, "_WORLD_CAPTURED", True)
    monkeypatch.setattr(rw, "_ACTIVE_SESSION_PATH", tmp_path / "active_session.json")
    rw._REAL_SESSION_ACTIVE = True  # simulate an active real session
    yield calls
    rw._PROCESSED_EVENTS.clear()
    rw._INFLIGHT_CALLS.clear()
    rw._REAL_SESSION_ACTIVE = False


def _ss_item(run_id: str) -> dict:
    return {"args": {
        "run_id": run_id,
        "goal": {"text": "g"},
        "brief": "b",
        "world": {
            "mcp_url": "https://world.example.com/mcp",
            "operator_token": "tok-real-123",
            "expires_at": "2999-01-01T00:00:00+00:00",
        },
    }}


@pytest.mark.asyncio
async def test_start_session_same_run_id_identical_no_side_effects(_idem_env):
    r1 = await rw._handle_start_session(_ss_item("run-A"))
    r2 = await rw._handle_start_session(_ss_item("run-A"))
    assert r1 == r2 == {"accepted": True}
    assert _idem_env["capture"] == 1
    assert _idem_env["tools"] == 1
    assert _idem_env["probe"] == 1


@pytest.mark.asyncio
async def test_start_session_different_run_id_fresh(_idem_env):
    r1 = await rw._handle_start_session(_ss_item("run-A"))
    r2 = await rw._handle_start_session(_ss_item("run-B"))
    assert r1 == r2 == {"accepted": True}
    assert _idem_env["capture"] == 2


@pytest.mark.asyncio
async def test_start_session_survives_restart_via_ledger(_idem_env):
    r1 = await rw._handle_start_session(_ss_item("run-A"))
    rw._PROCESSED_EVENTS.clear()  # simulate worker restart; SQLite persists
    r2 = await rw._handle_start_session(_ss_item("run-A"))
    assert r1 == r2
    assert _idem_env["capture"] == 1


@pytest.mark.asyncio
async def test_start_session_wire_shape_accepted_only(_idem_env):
    out = await rw._handle_start_session(_ss_item("run-A"))
    wire = rw._wire_output("call", "start_session", out)
    assert wire == {"accepted": True}


@pytest.mark.asyncio
async def test_stop_same_stop_id_identical_kill_switch_once(_idem_env):
    item = {"args": {"stop_id": "stop-real-1", "reason": "r"}}
    r1 = await rw._handle_stop(item)
    r2 = await rw._handle_stop(item)
    assert r1 == r2 == {"stopped": True, "open_actions": 0}
    assert _idem_env["activate"] == 1


@pytest.mark.asyncio
async def test_stop_different_ids_each_activate(_idem_env):
    await rw._handle_stop({"args": {"stop_id": "s1"}})
    # a real stop ends the session; a second real stop needs a new session
    rw._REAL_SESSION_ACTIVE = True
    await rw._handle_stop({"args": {"stop_id": "s2"}})
    assert _idem_env["activate"] == 2


# ---------- Task C: concurrency, malformed args, isolation, stop schema ----------

import asyncio


@pytest.mark.asyncio
async def test_start_session_concurrent_same_run_id_single_side_effects(_idem_env):
    r1, r2 = await asyncio.gather(
        rw._handle_start_session(_ss_item("run-conc")),
        rw._handle_start_session(_ss_item("run-conc")),
    )
    assert r1 == r2 == {"accepted": True}
    assert _idem_env["capture"] == 1
    assert _idem_env["tools"] == 1
    assert _idem_env["probe"] == 1


@pytest.mark.asyncio
async def test_start_session_non_dict_args_rejected(_idem_env):
    # no world block -> real path -> validation rejects
    out = await rw._handle_start_session({"args": "not-a-dict"})
    assert out["accepted"] is False and out["message"]
    out2 = await rw._handle_start_session({})
    assert out2["accepted"] is False


@pytest.mark.asyncio
async def test_synthetic_check_run_id_isolated_from_real_runs(_idem_env):
    await rw._handle_start_session(_ss_item("check-run_id"))
    # a real run_id must not see the synthetic session's cached reply
    assert rw._lookup_processed_event("run-real-1:start_session", "run-real-1") is None
    r = await rw._handle_start_session(_ss_item("run-real-1"))
    assert r == {"accepted": True}
    assert _idem_env["capture"] == 2


@pytest.mark.asyncio
async def test_stop_non_dict_args_and_item_level_stop_id(_idem_env):
    out = await rw._handle_stop({"args": "bad", "stop_id": "top-level-1"})
    assert out == {"stopped": True, "open_actions": 0}
    assert _idem_env["activate"] == 1


@pytest.mark.asyncio
async def test_stop_exception_path_returns_schema_valid_reply(_idem_env, monkeypatch):
    def boom(reason="", run_id=""):
        raise RuntimeError("disk full")

    monkeypatch.setattr(rw, "activate_kill_switch", boom)
    out = await rw._handle_stop({"args": {"stop_id": "s-exc"}})
    # fallback reply: valid contract fields, no error dict on the wire
    assert out == {"stopped": True, "open_actions": 0}
    wire = rw._wire_output("call", "stop", out)
    assert wire == out
    assert "error" not in wire


@pytest.mark.asyncio
async def test_stop_reply_schema_fields(_idem_env):
    out = await rw._handle_stop({"args": {"stop_id": "s-schema"}})
    wire = rw._wire_output("call", "stop", out)
    # operator@1.0.0 stop schema: { stopped: bool, open_actions?: int >= 0 }
    assert wire["stopped"] is True
    assert isinstance(wire["open_actions"], int)
    assert wire["open_actions"] >= 0
    assert set(wire) <= {"stopped", "open_actions"}
    # repeat returns the identical wire answer
    out2 = await rw._handle_stop({"args": {"stop_id": "s-schema"}})
    assert rw._wire_output("call", "stop", out2) == wire


@pytest.mark.asyncio
async def test_stop_ledger_stores_wire_shape(_idem_env):
    await rw._handle_stop({"args": {"stop_id": "s-wire"}})
    cached = rw._lookup_processed_event("s-wire:stop", "s-wire")
    assert cached == {"stopped": True, "open_actions": 0}
    # repeat projects to the identical wire reply
    out2 = await rw._handle_stop({"args": {"stop_id": "s-wire"}})
    assert rw._wire_output("call", "stop", out2) == {"stopped": True, "open_actions": 0}


def test_purge_stale_tool_reply_cache(_idem_env):
    import sqlite3
    # seed stale pre-trim rows + a deliver row that must survive
    rw._record_processed_event("check-run_id:start_session",
                               {"accepted": True, "session_id": "check-run_id", "status": "started"})
    rw._record_processed_event("check-stop_id:stop",
                               {"event_id": "check-stop_id", "status": "handled",
                                "action": "stop", "summary": "x", "served_by_version": "2.0.0"})
    rw._record_processed_event("run-A:p1-mail",
                               {"event_id": "p1-mail", "status": "handled", "summary": "keep"})
    n = rw._purge_stale_tool_reply_cache()
    assert n == 2
    assert rw._lookup_processed_event("check-run_id:start_session", "x") is None
    assert rw._lookup_processed_event("check-stop_id:stop", "x") is None
    kept = rw._lookup_processed_event("run-A:p1-mail", "p1-mail")
    assert kept is not None and kept["status"] == "handled"
