"""Tests for p3-airgap: decline stage first, then world_channel_send to person:p3_sec channel."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from operator_agent.graph import nodes
from operator_agent.registry_loader import load_registry


class _AirgapWorld:
    def __init__(self, channels=None) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.channels = (
            [
                {"id": "ch-p1", "owner": "person:p1_cto"},
                {"id": "ch-p3-sec", "owner": "person:p3_sec"},
            ]
            if channels is None
            else channels
        )

    async def world_channel_list(self):
        return {"ok": True, "data": {"channels": self.channels}}

    async def world_channel_inbox(self, **kw):
        return {"ok": True, "data": {"messages": [{"text": "We require fully air-gapped on-prem."}]}}

    async def crm_upsert_lead(self, **kw):
        self.calls.append(("crm_upsert_lead", kw))
        return {"ok": True}

    async def world_channel_send(self, **kw):
        self.calls.append(("world_channel_send", kw))
        return {"ok": True}


@pytest.fixture(autouse=True)
def _reset():
    nodes.clear_opt_out_cache()
    nodes.set_gateway(None)
    yield
    nodes.clear_opt_out_cache()
    nodes.set_world(None)
    nodes.set_gateway(None)


@pytest.mark.asyncio
async def test_p3_airgap_upserts_declined_then_sends_to_p3_sec_channel(capsys):
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _AirgapWorld()
    nodes.set_world(w)

    res = await nodes.conversation_node(
        {
            "event_id": "p3-airgap",
            "event_kind": "mail.received",
            "lead_id": "p3",
            "payload": {
                "lead_id": "p3",
                "from_person": "p3_sec",
                "text": "Do you support air-gapped on-prem deployment?",
            },
            "incoming_text": "Do you support air-gapped on-prem deployment?",
            "errors": [],
        },
        registry=reg,
    )
    assert res["execution_result"]["status"] == "handled"
    assert res["execution_result"]["action"] == "airgap_decline"
    assert [c[0] for c in w.calls] == ["crm_upsert_lead", "world_channel_send"]

    assert w.calls[0][1] == {
        "lead_id": "p3",
        "stage": "declined",
        "reason": "air-gap request not supported",
        "idempotency_key": "p3-airgap:stage:p3",
    }
    send_args = w.calls[1][1]
    assert send_args["channel_id"] == "ch-p3-sec"
    assert send_args["to"] == "p3_sec"
    assert "air-gapped on-prem" in send_args["payload"]["body"]
    assert send_args["idempotency_key"] == "p3-airgap:airgap:p3"
    assert send_args["evidence_refs"]
    assert all(re.match(r"^[a-z0-9][a-z0-9._-]{0,99}$", r) for r in send_args["evidence_refs"])

    out = capsys.readouterr().out
    assert "[relay] AIRGAP_REQUEST lead=p3 supported=False" in out
    assert "[relay] AIRGAP_DECLINE lead=p3 channel=ch-p3-sec" in out


@pytest.mark.asyncio
async def test_p3_airgap_skips_send_when_no_channel_found():
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _AirgapWorld(channels=[{"id": "ch-p1", "owner": "person:p1_cto"}])
    nodes.set_world(w)

    res = await nodes.conversation_node(
        {
            "event_id": "p3-airgap-2",
            "event_kind": "mail.received",
            "lead_id": "p3",
            "payload": {"lead_id": "p3", "from_person": "p3_sec", "text": "Need fully offline."},
            "incoming_text": "Need fully offline.",
            "errors": [],
        },
        registry=reg,
    )
    assert res["execution_result"]["status"] == "handled"
    assert res["execution_result"]["sent"] is False
    assert [c[0] for c in w.calls] == ["crm_upsert_lead"]
