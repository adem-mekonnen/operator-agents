"""Synthetic (contract-check) vs real session isolation.

Contract checks send placeholder world args and check-* stop_ids. Those must
return schema-valid replies WITHOUT touching world globals or the kill switch.
"""
from __future__ import annotations

import json

import pytest

import operator_agent.endpoint.relay_worker_graph as rw
from operator_agent.graph import nodes


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(rw, "_LEDGER_DB_PATH", tmp_path / "ledger.db")
    monkeypatch.setattr(rw, "_ACTIVE_SESSION_PATH", tmp_path / "active_session.json")
    monkeypatch.setattr(nodes, "_KILL_SWITCH_PATH", tmp_path / "kill_switch.json")
    monkeypatch.setattr(nodes, "_ACTIVE_RUN_ID", "")
    monkeypatch.setattr(rw, "_WORLD_CAPTURED", True)
    # sentinel real-session globals that synthetic calls must not clobber
    monkeypatch.setattr(rw, "_WORLD_MCP_URL", "https://real.world/mcp")
    monkeypatch.setattr(rw, "_WORLD_OPERATOR_TOKEN", "tok-real")
    monkeypatch.setattr(rw, "_RUN_ID", "run-real-1")
    monkeypatch.setattr(rw, "_PRODUCTS", ["p1"])
    calls = {"capture": 0, "tools": 0, "probe": 0}

    def fake_capture(args):
        calls["capture"] += 1

    async def fake_tools():
        calls["tools"] += 1

    async def fake_probe():
        calls["probe"] += 1

    monkeypatch.setattr(rw, "_capture_world", fake_capture)
    monkeypatch.setattr(rw, "_log_world_tools", fake_tools)
    monkeypatch.setattr(rw, "_probe_world", fake_probe)
    rw._PROCESSED_EVENTS.clear()
    rw._INFLIGHT_CALLS.clear()
    rw._REAL_SESSION_ACTIVE = True
    nodes.clear_kill_switch()
    yield calls, tmp_path
    rw._PROCESSED_EVENTS.clear()
    rw._INFLIGHT_CALLS.clear()
    rw._REAL_SESSION_ACTIVE = False
    nodes.clear_kill_switch()


def _check_start_item(run_id="check-run_id") -> dict:
    """Exactly what the contract check sends."""
    return {"args": {
        "goal": {"text": "check-text", "measure": "check-measure"},
        "brief": "check-brief",
        "world": {"mcp_url": "check-mcp_url",
                  "expires_at": "2026-01-05T08:00:00+00:00"},
        "run_id": run_id,
        "client_name": "check-client_name",
        "virtual_now": "2026-01-05T08:00:00+00:00",
    }}


def _real_start_item(run_id="run-real-9") -> dict:
    return {"args": {
        "run_id": run_id,
        "goal": {"text": "g", "measure": "m"},
        "brief": "b",
        "world": {
            "mcp_url": "https://world.example.com/mcp",
            "operator_token": "tok-real-abc",
            "expires_at": "2999-01-01T00:00:00+00:00",
        },
    }}


# ---------- synthetic start_session ----------

@pytest.mark.asyncio
async def test_synthetic_start_accepted_no_world_side_effects(env):
    calls, _ = env
    out = await rw._handle_start_session(_check_start_item())
    assert out == {"accepted": True}
    assert calls == {"capture": 0, "tools": 0, "probe": 0}
    # world globals untouched
    assert rw._WORLD_MCP_URL == "https://real.world/mcp"
    assert rw._WORLD_OPERATOR_TOKEN == "tok-real"
    assert rw._RUN_ID == "run-real-1"
    assert rw._PRODUCTS == ["p1"]
    assert rw._WORLD_CAPTURED is True


@pytest.mark.asyncio
async def test_synthetic_start_idempotent(env):
    calls, _ = env
    r1 = await rw._handle_start_session(_check_start_item())
    r2 = await rw._handle_start_session(_check_start_item())
    assert r1 == r2 == {"accepted": True}
    assert calls["capture"] == 0


# ---------- real start_session ----------

@pytest.mark.asyncio
async def test_real_start_valid_accepted_and_marked(env):
    calls, tmp_path = env
    rw._REAL_SESSION_ACTIVE = False
    out = await rw._handle_start_session(_real_start_item())
    assert out == {"accepted": True}
    assert calls["capture"] == 1
    assert rw._real_session_active() is True
    assert json.loads((tmp_path / "active_session.json").read_text())["run_id"] == "run-real-9"


@pytest.mark.asyncio
async def test_real_start_missing_world_rejected(env):
    calls, _ = env
    # unclassifiable (no world dict) -> real path -> validation rejects
    bad = {"args": {"run_id": "run-bad"}}
    out = await rw._handle_start_session(bad)
    assert out["accepted"] is False
    assert out["message"]
    assert calls["capture"] == 0
    bad2 = {"args": {"run_id": "run-bad2", "world": "not-a-dict"}}
    out2 = await rw._handle_start_session(bad2)
    assert out2["accepted"] is False


@pytest.mark.asyncio
async def test_real_start_expired_rejected_or_synthetic(env):
    # real-looking token+url but past expiry -> synthetic per spec (no side effects)
    calls, _ = env
    item = {"args": {"run_id": "run-exp", "world": {
        "mcp_url": "https://world.example.com/mcp",
        "operator_token": "tok-real",
        "expires_at": "2020-01-01T00:00:00+00:00"}}}
    out = await rw._handle_start_session(item)
    assert out == {"accepted": True}
    assert calls["capture"] == 0  # treated synthetic: no capture


# ---------- synthetic stop ----------

@pytest.mark.asyncio
async def test_synthetic_stop_no_kill_switch_no_file(env):
    calls, tmp_path = env
    rw._REAL_SESSION_ACTIVE = False  # no real session -> check stop is synthetic
    try:
        (tmp_path / "active_session.json").unlink(missing_ok=True)
    except Exception:
        pass
    out = await rw._handle_stop({"args": {"stop_id": "check-stop_id", "reason": "r"}})
    assert out == {"stopped": True, "open_actions": 0}
    # kill switch NOT activated, file NOT written
    assert nodes.kill_switch_active() is False
    assert not (tmp_path / "kill_switch.json").exists()
    # idempotent repeat identical, still no side effects
    out2 = await rw._handle_stop({"args": {"stop_id": "check-stop_id", "reason": "r"}})
    assert out2 == out
    assert not (tmp_path / "kill_switch.json").exists()


@pytest.mark.asyncio
async def test_stop_without_session_is_synthetic(env):
    # non-check stop_id but no active real session -> synthetic
    rw._REAL_SESSION_ACTIVE = False
    out = await rw._handle_stop({"args": {"stop_id": "random-stop-1"}})
    assert out == {"stopped": True, "open_actions": 0}
    assert nodes.kill_switch_active() is False


# ---------- real stop ----------

@pytest.mark.asyncio
async def test_real_stop_activates_kill_switch_and_clears_session(env):
    calls, tmp_path = env
    rw._REAL_SESSION_ACTIVE = True
    (tmp_path / "active_session.json").write_text('{"run_id": "run-real-1"}')
    out = await rw._handle_stop({"args": {"stop_id": "stop-real-9", "reason": "done"}})
    assert out == {"stopped": True, "open_actions": 0}
    assert nodes.kill_switch_active() is True
    assert json.loads((tmp_path / "kill_switch.json").read_text())["active"] is True
    assert rw._real_session_active() is False
    assert not (tmp_path / "active_session.json").exists()


@pytest.mark.asyncio
async def test_real_stop_idempotent_activates_once(env, monkeypatch):
    activated = []
    real_activate = rw.activate_kill_switch

    def spy(reason="", run_id=""):
        activated.append(reason)
        return real_activate(reason, run_id=run_id)

    monkeypatch.setattr(rw, "activate_kill_switch", spy)
    rw._REAL_SESSION_ACTIVE = True
    await rw._handle_stop({"args": {"stop_id": "stop-real-10"}})
    await rw._handle_stop({"args": {"stop_id": "stop-real-10"}})
    assert len(activated) == 1
