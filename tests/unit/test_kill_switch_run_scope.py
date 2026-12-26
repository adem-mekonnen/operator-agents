"""Kill switch run-scoping + tick channel resolution."""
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
    monkeypatch.setattr(rw, "_WORLD_CAPTURED", True)
    monkeypatch.setattr(rw, "_capture_world", lambda args: None)
    async def _noop():
        return None
    monkeypatch.setattr(rw, "_log_world_tools", _noop)
    monkeypatch.setattr(rw, "_probe_world", _noop)
    rw._PROCESSED_EVENTS.clear()
    rw._INFLIGHT_CALLS.clear()
    rw._REAL_SESSION_ACTIVE = False
    nodes.clear_kill_switch()
    nodes._ACTIVE_RUN_ID = ""
    yield tmp_path
    rw._PROCESSED_EVENTS.clear()
    rw._INFLIGHT_CALLS.clear()
    rw._REAL_SESSION_ACTIVE = False
    nodes.clear_kill_switch()
    nodes._ACTIVE_RUN_ID = ""


def _real_start(run_id: str) -> dict:
    return {"args": {
        "run_id": run_id,
        "goal": {"text": "g", "measure": "m"},
        "brief": "b",
        "world": {
            "mcp_url": "https://world.example.com/mcp",
            "operator_token": "tok-real",
            "expires_at": "2999-01-01T00:00:00+00:00",
        },
    }}


def _check_start() -> dict:
    return {"args": {
        "run_id": "check-run_id",
        "world": {"mcp_url": "check-mcp_url",
                  "expires_at": "2026-01-05T08:00:00+00:00"},
    }}


# ---------- real start_session clears stale kill switch ----------

@pytest.mark.asyncio
async def test_new_run_id_clears_persisted_kill_switch(env):
    tmp_path = env
    nodes.activate_kill_switch(reason="contract stop tool", run_id="run-A")
    assert nodes.kill_switch_active() is True
    assert (tmp_path / "kill_switch.json").exists()

    out = await rw._handle_start_session(_real_start("run-B"))
    assert out == {"accepted": True}
    assert nodes.kill_switch_active() is False
    assert not (tmp_path / "kill_switch.json").exists()


@pytest.mark.asyncio
async def test_real_stop_then_new_run_clears(env):
    tmp_path = env
    rw._REAL_SESSION_ACTIVE = True
    (tmp_path / "active_session.json").write_text('{"run_id": "run-A"}')
    await rw._handle_stop({"args": {"stop_id": "stop-1"}})
    assert nodes.kill_switch_active() is True

    out = await rw._handle_start_session(_real_start("run-B"))
    assert out == {"accepted": True}
    assert nodes.kill_switch_active() is False


# ---------- run-scoped blocking ----------

@pytest.mark.asyncio
async def test_kill_switch_run_a_does_not_block_run_b(env):
    nodes.activate_kill_switch(reason="stop", run_id="run-A")
    nodes._ACTIVE_RUN_ID = "run-B"
    assert nodes.kill_switch_active() is False  # different run -> allowed
    nodes._ACTIVE_RUN_ID = "run-A"
    assert nodes.kill_switch_active() is True   # same run -> blocked
    nodes._ACTIVE_RUN_ID = ""
    assert nodes.kill_switch_active() is True   # unknown current run -> conservative block


@pytest.mark.asyncio
async def test_unscoped_kill_switch_blocks_all(env):
    nodes.activate_kill_switch(reason="legacy stop")  # no run_id
    nodes._ACTIVE_RUN_ID = "run-B"
    assert nodes.kill_switch_active() is True


@pytest.mark.asyncio
async def test_kill_switch_run_id_persisted(env):
    tmp_path = env
    nodes.activate_kill_switch(reason="stop", run_id="run-A")
    raw = json.loads((tmp_path / "kill_switch.json").read_text())
    assert raw["run_id"] == "run-A" and raw["active"] is True


def test_run_change_drops_kill_switch_and_suppressions(env):
    """Run B must not inherit run A's kill switch or opt-out suppressions —
    even when run B's start_session was missed and run_id arrives via deliver."""
    nodes.activate_kill_switch(reason="stop", run_id="run-A")
    nodes._ACTIVE_RUN_ID = "run-A"
    nodes._SUPPRESSED_PERSONS.add("p2_ops")
    nodes._OPTED_OUT_LEADS.add("p2_ops")
    assert nodes.kill_switch_active() is True
    assert nodes.person_suppressed("p2_ops") is True

    nodes._maybe_reset_run_state("run-B")
    assert nodes._ACTIVE_RUN_ID == "run-B"
    assert nodes.kill_switch_active() is False   # run A's persisted switch scoped out
    assert nodes.person_suppressed("p2_ops") is False
    assert nodes.person_suppressed("p2") is False


# ---------- synthetic isolation preserved ----------

@pytest.mark.asyncio
async def test_synthetic_start_does_not_clear_real_kill_switch(env):
    nodes.activate_kill_switch(reason="real stop", run_id="run-A")
    out = await rw._handle_start_session(_check_start())
    assert out == {"accepted": True}
    assert nodes.kill_switch_active() is True  # untouched
    assert (env / "kill_switch.json").exists()


@pytest.mark.asyncio
async def test_synthetic_stop_does_not_activate(env):
    rw._REAL_SESSION_ACTIVE = False
    out = await rw._handle_stop({"args": {"stop_id": "check-stop_id"}})
    assert out == {"stopped": True, "open_actions": 0}
    assert nodes.kill_switch_active() is False
    assert not (env / "kill_switch.json").exists()


# ---------- tick channel resolution ----------

def test_resolve_teamchat_channel_known_and_unknown():
    state = {
        "policies": {
            "channel_ids": ["p_owner_slack", "p1_cto_dm"],
            "channels": [
                {"id": "p_owner_slack", "kind": "comms/slack"},
                {"id": "p1_cto_dm", "kind": "comms/email"},
            ],
        }
    }
    assert nodes._resolve_teamchat_channel("p_owner_slack", state) == "p_owner_slack"
    # world-channel ids (email/linkedin) are NOT valid teamchat channels
    assert nodes._resolve_teamchat_channel("p1_cto_dm", state) == "p_owner_slack"
    assert nodes._resolve_teamchat_channel("general", state) == "p_owner_slack"
    assert nodes._resolve_teamchat_channel("", state) == "p_owner_slack"
    assert nodes._resolve_teamchat_channel(None, state) == "p_owner_slack"


def test_resolve_teamchat_channel_no_discovery():
    state = {}
    # nothing discovered -> unverifiable candidate falls back to default
    assert nodes._resolve_teamchat_channel("custom_chan", state) == "p_owner_slack"
    assert nodes._resolve_teamchat_channel("", state) == "p_owner_slack"


def test_resolve_teamchat_channel_from_channel_objects():
    state = {
        "channels": [
            {"channel_id": "ops_chan", "name": "Ops", "kind": "comms/chat"},
            {"id": "p2_ops_email", "kind": "comms/email"},
        ]
    }
    assert nodes._resolve_teamchat_channel("ops_chan", state) == "ops_chan"
    assert nodes._resolve_teamchat_channel("p2_ops_email", state) == "p_owner_slack"
    assert nodes._resolve_teamchat_channel("bogus", state) == "p_owner_slack"
