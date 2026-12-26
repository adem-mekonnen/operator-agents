"""Verify p1-mail workflow uses exact Sim Hours World API schemas."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from operator_agent.graph import nodes
from operator_agent.registry_loader import load_registry


class _StrictSchemaWorld:
    def __init__(self, approval_status: str = "approved", slots: list | None = None) -> None:
        self.approval_status = approval_status
        self.slots = [{"slot": "2026-W04-tue-10"}] if slots is None else slots
        self.calls: list[tuple[str, dict]] = []

    async def world_channel_inbox(self, **kw):
        return {"ok": True, "data": {"messages": [{"text": "Ready to talk pricing and start a pilot."}]}}

    async def calendar_list_slots(self, owner: str):
        assert owner == "p_owner"
        self.calls.append(("calendar_list_slots", {"owner": owner}))
        return {"ok": True, "data": {"response": {"slots": self.slots}}}

    async def teamchat_request_approval(self, **kw):
        for req in ("amount", "channel", "idempotency_key", "reason", "subject"):
            assert req in kw, f"missing {req} in {kw}"
        assert "amount_cents" not in kw and "order_id" not in kw
        self.calls.append(("teamchat_request_approval", kw))
        return {"ok": True, "data": {"response": {"approval_id": "appr-p1"}}}

    async def teamchat_get_approval(self, approval_id: str):
        self.calls.append(("teamchat_get_approval", {"approval_id": approval_id}))
        return {"ok": True, "data": {"response": {"approval_id": approval_id, "status": self.approval_status}}}

    async def calendar_book_call(self, **kw):
        for req in ("attendees", "idempotency_key", "lead_id", "slot"):
            assert req in kw, f"missing {req} in {kw}"
        assert "slot_id" not in kw
        self.calls.append(("calendar_book_call", kw))
        return {"ok": True, "data": {"response": {"booked": True}}}

    async def crm_create_quote(self, **kw):
        for req in ("approval_id", "discount_pct", "idempotency_key", "lead_id", "price_cents", "product_id"):
            assert req in kw, f"missing {req} in {kw}"
        assert "amount_cents" not in kw and "claims" not in kw
        self.calls.append(("crm_create_quote", kw))
        return {"ok": True, "data": {"response": {"quote_id": "q-p1"}}}

    async def crm_submit_delivery_order(self, **kw):
        for req in (
            "client_name", "idempotency_key", "lead_id", "order_id",
            "price_cents", "product_id", "request_text", "start_week",
        ):
            assert req in kw, f"missing {req} in {kw}"
        assert "amount_cents" not in kw
        self.calls.append(("crm_submit_delivery_order", kw))
        return {"ok": True, "data": {"response": {"order_id": kw["order_id"]}}}

    async def crm_upsert_lead(self, **kw):
        for req in ("idempotency_key", "lead_id", "reason", "stage"):
            assert req in kw, f"missing {req} in {kw}"
        self.calls.append(("crm_upsert_lead", kw))
        return {"ok": True, "data": {"response": kw}}


_WRITTEN_RULES_PAGE = {
    "ok": True,
    "data": {
        "response": {
            "page": {
                "page_id": "written-rules",
                "text": (
                    "R1. Only quote prices currently in force.\n"
                    "Quotes must deliver ROI >= 100% over the contract term. "
                    "ROI = (contract value - pilot price) / pilot price x 100. "
                    "Contract: 12-month contract, 10 seats at €4,000/seat/month, "
                    "annual recurring cost €10,000. Max discount 15%."
                ),
            }
        }
    },
}

_POLICIES = {"pages": {"written-rules": _WRITTEN_RULES_PAGE}, "evidence_ids": []}


@pytest.fixture(autouse=True)
def _reset(tmp_path, monkeypatch):
    monkeypatch.setattr(nodes, "_APPROVAL_IDS_PATH", tmp_path / "approval_ids.json")
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.clear_approval_ids()
    nodes.set_gateway(None)
    yield
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.clear_approval_ids()
    nodes.set_world(None)
    nodes.set_gateway(None)


def test_evidence_refs_pattern_normalization():
    refs = nodes._normalize_evidence_refs([{"claim_id": "C_PA_001", "evidence_file": "x"}, "C-DH-002"])
    pat = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")
    assert refs == ["c-pa-001", "c-dh-002"]
    assert all(pat.match(r) for r in refs)


@pytest.mark.asyncio
async def test_p1_mail_approved_full_sequence(capsys):
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _StrictSchemaWorld(approval_status="approved")
    nodes.set_world(w)
    nodes.POLICY_OVERRIDES["product-a"] = 450000

    state = {
        "event_id": "ev-p1",
        "event_kind": "mail.received",
        "lead_id": "p1",
        "order_id": "ord-p1",
        "product_id": "product-a",
        "virtual_now": "2026-01-20T09:00:00Z",
        "payload": {"lead_id": "p1", "text": "Ready to talk pricing and start a pilot."},
        "incoming_text": "Ready to talk pricing and start a pilot.",
        "force_approval": True,  # exception -> approval required (BUG 1)
        "errors": [],
        "policies": _POLICIES,
    }
    conv = await nodes.conversation_node(state, registry=reg)
    assert conv["proposal"]["action"] == "p1_book_and_quote"
    assert conv["proposal"]["payload"]["slot"] == "2026-W04-tue-10"
    assert conv["proposal"]["payload"]["price_cents"] == 450000

    pol = nodes.policy_node({**state, **conv}, registry=reg)
    exec_res = await nodes.execute_node({**state, **conv, **pol})
    assert exec_res["execution_result"]["status"] == "accepted"

    call_names = [c[0] for c in w.calls]
    assert call_names == [
        "calendar_list_slots",
        "teamchat_request_approval",
        "teamchat_get_approval",
        "calendar_book_call",
        "crm_create_quote",
        "crm_submit_delivery_order",
        "crm_upsert_lead",
    ]
    assert dict(w.calls)["crm_upsert_lead"]["stage"] == "pilot_ordered"
    quote_args = dict(w.calls)["crm_create_quote"]
    assert quote_args["price_cents"] == 450000
    assert quote_args["approval_id"] == "appr-p1"
    out = capsys.readouterr().out
    assert "[relay] P1_MAIL action=book approval=approved" in out
    assert "[relay] P1_MAIL action=quote approval=approved" in out
    assert "[relay] P1_MAIL action=submit approval=approved" in out


@pytest.mark.asyncio
async def test_p1_mail_pending_defers_and_rejected_declines():
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    base_state = {
        "event_id": "ev-p1b",
        "event_kind": "mail.received",
        "lead_id": "p1",
        "order_id": "ord-p1b",
        "product_id": "product-a",
        "payload": {"lead_id": "p1", "text": "Interested in pricing"},
        "incoming_text": "Interested in pricing",
        "force_approval": True,  # exception -> approval required (BUG 1)
        "errors": [],
        "policies": _POLICIES,
    }

    w_pend = _StrictSchemaWorld(approval_status="pending")
    nodes.set_world(w_pend)
    conv = await nodes.conversation_node(base_state, registry=reg)
    pol = nodes.policy_node({**base_state, **conv}, registry=reg)
    res_pend = await nodes.execute_node({**base_state, **conv, **pol})
    assert res_pend["execution_result"]["status"] == "deferred"
    assert [c[0] for c in w_pend.calls] == [
        "calendar_list_slots",
        "teamchat_request_approval",
        "teamchat_get_approval",
        "teamchat_get_approval",
        "teamchat_get_approval",
    ]

    w_rej = _StrictSchemaWorld(approval_status="rejected")
    nodes.set_world(w_rej)
    rej_state = {**base_state, "event_id": "ev-p1b-rej"}
    conv_r = await nodes.conversation_node(rej_state, registry=reg)
    pol_r = nodes.policy_node({**rej_state, **conv_r}, registry=reg)
    res_rej = await nodes.execute_node({**rej_state, **conv_r, **pol_r})
    assert res_rej["execution_result"]["reply"] == "declined"
    assert [c[0] for c in w_rej.calls] == [
        "calendar_list_slots", "teamchat_request_approval", "teamchat_get_approval",
    ]
