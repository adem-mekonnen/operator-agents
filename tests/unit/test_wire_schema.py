"""output_schema fix: _wire_output projects internal replies onto the
operator@1.0.0 wire schema without mutating the internal result."""
from __future__ import annotations

import pytest

import operator_agent.endpoint.relay_worker_graph as rw
import operator_agent.graph.nodes as nodes


@pytest.fixture(autouse=True)
def _no_kill_switch(tmp_path, monkeypatch):
    monkeypatch.setattr(nodes, "_KILL_SWITCH_PATH", tmp_path / "kill_switch.json")
    nodes.clear_kill_switch()
    yield
    nodes.clear_kill_switch()


def test_describe_wire_fields():
    out = rw._wire_output("health", "describe", rw._operator_describe(None))
    assert out == {
        "contract": "operator",
        "contract_version": "1",
        "name": "operator-agents-v1",
        "version": out["version"],
    }
    assert isinstance(out["contract_version"], str)
    assert set(out) <= {"contract", "contract_version", "name", "version",
                        "repo_url", "models", "products", "capabilities"}


def test_start_session_wire_fields():
    internal = {"accepted": True, "session_id": "s1", "status": "started",
                "action": "start_session", "served_by_version": "2.0.0"}
    wire = rw._wire_output("call", "start_session", internal)
    assert wire == {"accepted": True}
    assert isinstance(wire["accepted"], bool)
    # internal dict untouched
    assert internal["session_id"] == "s1"


def test_deliver_wire_fields_drop_graph_state_and_extras():
    internal = {
        "event_id": "p1-mail",
        "status": "handled",
        "action": "p1_book_and_quote",
        "summary": "done",
        "evidence_refs": ["ev-ci-gate"],
        "policy_refs": [{"page_id": "written-rules", "requirement": "R1"}],
        "approval_id": "appr-1",
        "served_by_version": "2.0.0",
        "_graph_state": {"huge": "state"},
    }
    wire = rw._wire_output("call", "deliver", internal)
    assert wire["event_id"] == "p1-mail"
    assert wire["status"] == "handled"
    assert wire["summary"] == "done"
    assert "_graph_state" not in wire
    assert "approval_id" not in wire
    assert "evidence_refs" not in wire
    assert "policy_refs" not in wire
    assert "action" not in wire
    assert "served_by_version" not in wire
    assert set(wire) <= {"event_id", "status", "ack", "summary", "usage"}
    # internal result preserved for ledger/resume
    assert internal["approval_id"] == "appr-1"
    assert internal["_graph_state"] == {"huge": "state"}


def test_deliver_wire_status_enum_and_event_id_echo():
    for st in ("handled", "deferred", "ignored", "accepted"):
        wire = rw._wire_output("call", "deliver",
                               {"event_id": "ev-x", "status": st})
        assert wire["status"] == st and wire["event_id"] == "ev-x"
    # invalid status clamps to deferred
    wire = rw._wire_output("call", "deliver", {"event_id": "ev-x", "status": "bogus"})
    assert wire["status"] == "deferred"


def test_deliver_wire_summary_truncated_to_2000():
    wire = rw._wire_output("call", "deliver",
                           {"event_id": "e", "status": "handled", "summary": "x" * 5000})
    assert len(wire["summary"]) <= 2000


def test_status_wire_fields():
    wire = rw._wire_output("call", "status",
                           {"state": "idle", "session_id": "s", "served_by_version": "2.0.0"})
    assert wire["state"] == "idle"
    assert "session_id" not in wire and "served_by_version" not in wire
    assert set(wire) <= {"state", "in_flight", "memory_version"}


def test_status_wire_stopped_after_kill_switch():
    nodes.activate_kill_switch("test")
    try:
        wire = rw._wire_output("call", "status", {"state": "idle"})
        assert wire["state"] == "stopped"
    finally:
        nodes.clear_kill_switch()


def test_stop_wire_contract_shape():
    # operator@1.0.0 stop schema: { stopped: bool, open_actions?: int >= 0 }
    reply = rw._stop_reply("stop-1")
    wire = rw._wire_output("call", "stop", reply)
    assert wire["stopped"] is True or isinstance(wire["stopped"], bool)
    assert isinstance(wire["open_actions"], int) and wire["open_actions"] >= 0
    assert set(wire) <= {"stopped", "open_actions"}


def test_unknown_tool_passthrough():
    out = {"error": "unknown tool 'x'"}
    assert rw._wire_output("call", "bogus", out) == out
