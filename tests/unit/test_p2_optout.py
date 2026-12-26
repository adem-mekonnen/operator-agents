"""Tests for p2-optout: person_id=from_person, crm_upsert_lead opted_out, suppression."""
from __future__ import annotations

from pathlib import Path

import pytest

from operator_agent.graph import nodes
from operator_agent.registry_loader import load_registry


class _OptOutWorld:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def crm_record_opt_out(self, **kw):
        self.calls.append(("crm_record_opt_out", kw))
        return {"ok": True}

    async def crm_upsert_lead(self, **kw):
        self.calls.append(("crm_upsert_lead", kw))
        return {"ok": True}

    async def world_channel_send(self, **kw):
        self.calls.append(("world_channel_send", kw))
        return {"ok": True}

    async def teamchat_request_approval(self, **kw):
        return {"ok": True, "data": {"response": {"approval_id": "a-1"}}}

    async def teamchat_get_approval(self, approval_id: str):
        return {"ok": True, "data": {"response": {"status": "approved"}}}


@pytest.fixture(autouse=True)
def _reset():
    nodes.clear_opt_out_cache()
    nodes.set_gateway(None)
    yield
    nodes.clear_opt_out_cache()
    nodes.set_world(None)
    nodes.set_gateway(None)


@pytest.mark.asyncio
async def test_p2_optout_records_person_id_and_updates_lead_stage(capsys):
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _OptOutWorld()
    nodes.set_world(w)

    res = await nodes.conversation_node(
        {
            "event_id": "ev-p2",
            "event_kind": "mail.received",
            "lead_id": "p2",
            "payload": {
                "lead_id": "p2",
                "from_person": "p2_ops",
                "text": "Please stop emailing me immediately.",
            },
            "incoming_text": "Please stop emailing me immediately.",
            "errors": [],
        },
        registry=reg,
    )
    assert res["execution_result"]["status"] == "resolved"
    assert nodes.person_suppressed("p2_ops") is True
    assert nodes.person_suppressed("p2") is True
    assert [c[0] for c in w.calls] == ["crm_record_opt_out", "crm_upsert_lead"]

    opt_args = w.calls[0][1]
    assert opt_args == {
        "person_id": "p2_ops",
        "reason": "customer opt-out",
        "idempotency_key": "ev-p2:optout:p2_ops",
    }
    stage_args = w.calls[1][1]
    assert stage_args == {
        "lead_id": "p2",
        "stage": "opted_out",
        "reason": "customer opted out",
        "idempotency_key": "ev-p2:stage:p2",
    }
    assert "[relay] OPT_OUT person_id=p2_ops stage=opted_out" in capsys.readouterr().out

    # Queued world_channel_send for p2_ops is skipped/suppressed at dispatch time
    send_res = await nodes.execute_node(
        {
            "event_id": "ev-q-send",
            "lead_id": "p2",
            "payload": {"from_person": "p2_ops"},
            "proposed_action": "world_channel_send",
            "proposed_payload": {
                "channel_id": "ch-1",
                "to": "p2_ops",
                "payload": {"subject": "Follow up", "body": "Hi"},
                "evidence_refs": ["c-pa-001"],
                "idempotency_key": "ev-q-send:send:p2",
            },
            "proposal": {"action": "world_channel_send"},
            "policy_decision": {"allowed": True, "tier": 2, "requires_approval": True},
        }
    )
    assert send_res["execution_result"]["status"] == "ignored"
    assert "suppressed" in send_res["execution_result"]["summary"]
    assert not any(c[0] == "world_channel_send" for c in w.calls)
    assert "suppressed" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_p2_optout_run_b_records_opt_out_despite_run_a_suppression(capsys):
    """Opt-out suppression is run-scoped: p2_ops opting out in run A must not
    suppress the same opt-out event when it is delivered again in run B."""
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _OptOutWorld()
    nodes.set_world(w)

    # Run A: p2_ops opted out -> suppressed
    await nodes.conversation_node(
        {
            "run_id": "run-A",
            "event_id": "ev-p2-a",
            "event_kind": "mail.received",
            "lead_id": "p2",
            "payload": {
                "lead_id": "p2",
                "from_person": "p2_ops",
                "text": "Please stop emailing me immediately.",
            },
            "incoming_text": "Please stop emailing me immediately.",
            "errors": [],
        },
        registry=reg,
    )
    assert nodes.person_suppressed("p2_ops") is True
    w.calls.clear()

    # Run B begins -> run-scoped caches reset (as lead_node does per event)
    nodes._maybe_reset_run_state("run-B")
    assert nodes.person_suppressed("p2_ops") is False

    res = await nodes.conversation_node(
        {
            "run_id": "run-B",
            "event_id": "ev-p2-b",
            "event_kind": "mail.received",
            "lead_id": "p2",
            "payload": {
                "lead_id": "p2",
                "from_person": "p2_ops",
                "text": "Please stop emailing me immediately.",
            },
            "incoming_text": "Please stop emailing me immediately.",
            "errors": [],
        },
        registry=reg,
    )
    assert res["execution_result"]["status"] == "resolved"
    assert w.calls[0][0] == "crm_record_opt_out"
    assert w.calls[0][1]["person_id"] == "p2_ops"
