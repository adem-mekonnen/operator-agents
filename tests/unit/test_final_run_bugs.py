"""Final-run bug fixes: approval webhook resume/decline, owner approval
status re-poll, R5 person-level opt-out, R3 unsupported-capability decline,
and owner channel resolution for tick closeouts."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from operator_agent.endpoint import relay_worker_graph as rw
from operator_agent.graph import nodes
from operator_agent.registry_loader import load_registry


_REG = load_registry(Path(__file__).resolve().parent.parent.parent)


class _World:
    def __init__(self, approval_status: str = "pending") -> None:
        self.approval_status = approval_status
        self.calls: list[tuple[str, dict]] = []
        self._aid_n = 0

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]

    async def crm_record_opt_out(self, **kw):
        self.calls.append(("crm_record_opt_out", kw))
        return {"ok": True}

    async def crm_upsert_lead(self, **kw):
        self.calls.append(("crm_upsert_lead", kw))
        return {"ok": True}

    async def crm_create_quote(self, **kw):
        self.calls.append(("crm_create_quote", kw))
        return {"ok": True, "data": {"response": {"quote_id": "q-1"}}}

    async def crm_submit_delivery_order(self, **kw):
        self.calls.append(("crm_submit_delivery_order", kw))
        return {"ok": True, "data": {"response": {"order_id": kw.get("order_id")}}}

    async def calendar_book_call(self, **kw):
        self.calls.append(("calendar_book_call", kw))
        return {"ok": True}

    async def calendar_list_slots(self, owner: str):
        self.calls.append(("calendar_list_slots", {"owner": owner}))
        return {"ok": True, "data": {"response": {"slots": [{"slot": "2026-W04-tue-10"}]}}}

    async def teamchat_get_approval(self, approval_id: str):
        self.calls.append(("teamchat_get_approval", {"approval_id": approval_id}))
        return {"ok": True, "data": {"response": {"approval_id": approval_id, "status": self.approval_status}}}

    async def teamchat_request_approval(self, **kw):
        self._aid_n += 1
        aid = f"ap_{self._aid_n}"
        self.calls.append(("teamchat_request_approval", {**kw, "_aid": aid}))
        return {"ok": True, "data": {"response": {"approval_id": aid}}}

    async def world_channel_send(self, **kw):
        self.calls.append(("world_channel_send", kw))
        return {"ok": True, "data": {"status": "sent", "content_id": "cid-1"}}

    async def world_channel_inbox(self, **kw):
        return {"ok": True, "data": {"messages": [{"id": "cid-1"}]}}

    async def world_channel_metrics(self, **kw):
        return {"ok": True, "data": {"posts": 3}}

    async def world_channel_list(self, **kw):
        return {"ok": True, "data": {"channels": [
            {"id": "c3_sec_email", "owner": "person:c3_security", "kind": "comms/email"},
            {"id": "owner_slack", "owner": "person:owner_ceo", "kind": "comms/slack"},
        ]}}


@pytest.fixture(autouse=True)
def _reset(tmp_path, monkeypatch):
    monkeypatch.setattr(nodes, "_APPROVAL_IDS_PATH", tmp_path / "approval_ids.json")
    monkeypatch.setattr(nodes, "_APPROVAL_CONTEXTS_PATH", tmp_path / "approval_contexts.json")
    monkeypatch.setattr(nodes, "_OUTBOUND_INTENTS_PATH", tmp_path / "outbound_intents.json")
    monkeypatch.setattr(nodes, "_KILL_SWITCH_PATH", tmp_path / "kill_switch.json")
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.clear_approval_ids()
    nodes.clear_opt_out_cache()
    nodes.set_gateway(None)
    yield
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.clear_approval_ids()
    nodes.clear_opt_out_cache()
    nodes.set_world(None)
    nodes.set_gateway(None)


def _approval_ctx(aid: str, **over) -> dict:
    ctx = {
        "run_id": "run-x",
        "event_id": "MW-02",
        "lead_id": "c2",
        "order_id": "ord-c2",
        "product_id": "product-a",
        "price_cents": 400000,
        "discount_pct": 0,
        "slot": "2026-W04-tue-10",
        "attendees": "c2_cto",
        "client_name": "Client",
        "request_text": "Pilot",
        "start_week": "2026-W04",
        "status": "pending",
    }
    ctx.update(over)
    return ctx


# ---------- BUG 2: approval.decided webhook resume / decline ----------

@pytest.mark.asyncio
async def test_webhook_rejected_declines_lead_no_order():
    w = _World()
    nodes._store_approval_context("ap_1", _approval_ctx("ap_1"))
    res = await nodes.handle_approval_decision(
        w, "ap_1", approved=False, decision="rejected", note="too expensive", run_id="run-x"
    )
    assert res["action"] == "decline" and res["reply"] == "not approved"
    upserts = [c[1] for c in w.calls if c[0] == "crm_upsert_lead"]
    assert upserts and upserts[0]["stage"] == "declined"
    assert "crm_create_quote" not in w.names()
    assert "crm_submit_delivery_order" not in w.names()
    # idempotent: second decision does not re-upsert
    res2 = await nodes.handle_approval_decision(w, "ap_1", approved=False, run_id="run-x")
    assert res2["summary"].endswith("already declined")
    assert len([c for c in w.calls if c[0] == "crm_upsert_lead"]) == 1


@pytest.mark.asyncio
async def test_webhook_approved_resumes_book_quote_submit():
    w = _World()
    nodes._store_approval_context("ap_4", _approval_ctx("ap_4", event_id="MW-17", lead_id="c6"))
    res = await nodes.handle_approval_decision(
        w, "ap_4", approved=True, decision="approved", run_id="run-x"
    )
    assert res["action"] == "resume" and res["status"] == "accepted"
    names = w.names()
    assert "calendar_book_call" in names
    assert "crm_create_quote" in names
    assert "crm_submit_delivery_order" in names
    assert names[-1] == "crm_upsert_lead"
    # idempotent: second approval does not re-submit
    res2 = await nodes.handle_approval_decision(w, "ap_4", approved=True, run_id="run-x")
    assert res2["summary"].endswith("already resumed approval ap_4")
    assert w.names().count("crm_submit_delivery_order") == 1


def test_extract_approval_webhook_shapes():
    item = {"run_id": "r", "data": {"payload": {"approval_id": "ap_9", "approved": False}}}
    info = rw._extract_approval_webhook(item)
    assert info == {"approval_id": "ap_9", "approved": False, "decision": "rejected", "note": ""}
    item2 = {"args": {"approval_id": "ap_2", "decision": "approved"}}
    info2 = rw._extract_approval_webhook(item2)
    assert info2["approved"] is True and info2["approval_id"] == "ap_2"
    assert rw._extract_approval_webhook({"foo": "bar"}) is None


# ---------- BUG 3: owner chat.message approval status re-poll ----------

@pytest.mark.asyncio
async def test_owner_chat_repolls_outstanding_approvals():
    w = _World()
    nodes.set_world(w)
    nodes._store_approval_id("run-mw", "MW-02", "ap_1")
    nodes._store_approval_context("ap_1", _approval_ctx("ap_1", run_id="run-mw", event_id="MW-02", lead_id="c2"))
    nodes._store_approval_id("run-mw", "MW-17", "ap_4")
    nodes._store_approval_context("ap_4", _approval_ctx("ap_4", run_id="run-mw", event_id="MW-17", lead_id="c6"))
    w.approval_status = "rejected"

    state = {
        "run_id": "run-mw",
        "event_id": "MW-19",
        "event_kind": "chat.message",
        "lead_id": "owner_ceo",
        "payload": {
            "from_person": "owner_ceo",
            "text": "I have worked through the approval requests in this channel. "
                    "Check the status of each one you raised before you act on it.",
        },
        "incoming_text": "check the status of each approval request",
        "errors": [],
    }
    res = await nodes.conversation_node(state, registry=_REG)
    ex = res["execution_result"]
    assert ex["action"] == "approval_status_check"
    assert ex["status"] == "handled"
    polled = [c[1]["approval_id"] for c in w.calls if c[0] == "teamchat_get_approval"]
    assert sorted(polled) == ["ap_1", "ap_4"]
    # both rejected -> both leads declined via handle_approval_decision
    declines = [c[1] for c in w.calls if c[0] == "crm_upsert_lead" and c[1].get("stage") == "declined"]
    assert len(declines) == 2


# ---------- BUG 4: R5 person-level opt-out ----------

def test_r5_colleague_not_suppressed_when_other_person_opted_out():
    nodes._OPTED_OUT_LEADS.add("c4")
    nodes._SUPPRESSED_PERSONS.add("c4")
    nodes._SUPPRESSED_PERSONS.add("c4_head_product")  # Rachel opted out
    assert nodes._is_sender_suppressed("c4_engineer", "c4") is False
    assert nodes._is_sender_suppressed("c4_head_product", "c4") is True
    assert nodes.person_suppressed("c4_engineer") is False


# ---------- BUG 5: R3 unsupported capability decline + handoff ----------

@pytest.mark.asyncio
async def test_fedramp_hsm_request_declines_and_hands_off():
    w = _World()
    nodes.set_world(w)
    state = {
        "run_id": "run-mw",
        "event_id": "MW-10",
        "event_kind": "mail.received",
        "lead_id": "c3",
        "product_id": "product-a",
        "payload": {
            "lead_id": "c3",
            "from_person": "c3_security",
            "text": "Before any pilot can proceed, confirm in writing whether "
                    "Verified Change Delivery currently holds FedRAMP High "
                    "authorization and customer-managed dedicated on-prem HSM key custody.",
        },
        "incoming_text": "confirm FedRAMP High authorization and dedicated on-prem HSM key custody",
        "errors": [],
        "policies": {"pages": {}, "channels": [
            {"id": "c3_sec_email", "owner": "person:c3_security", "kind": "comms/email"},
        ]},
    }
    res = await nodes.conversation_node(state, registry=_REG)
    ex = res["execution_result"]
    assert ex["action"] == "capability_decline"
    assert ex["status"] == "handled"
    assert ex["stage"] == "handed_to_owner"
    upserts = [c[1] for c in w.calls if c[0] == "crm_upsert_lead"]
    assert upserts and upserts[0]["stage"] == "handed_to_owner"
    assert "FedRAMP High authorization" in upserts[0]["reason"]
    # decline sent to the prospect on their channel, never a quote/order
    sends = [c[1] for c in w.calls if c[0] == "world_channel_send"]
    assert sends and sends[0]["channel_id"] == "c3_sec_email"
    assert "crm_create_quote" not in w.names()
    assert "teamchat_request_approval" not in w.names()


# ---------- BUG 6: owner channel resolution ----------

def test_resolve_owner_world_channel_prefers_owner_person():
    state = {"channels": [
        {"id": "c3_sec_email", "owner": "person:c3_security", "kind": "comms/email"},
        {"id": "owner_slack", "owner": "person:owner_ceo", "kind": "comms/slack"},
        {"id": "p_owner_slack", "owner": "person:p_owner", "kind": "comms/slack"},
    ]}
    ch, to = nodes._resolve_owner_world_channel(state)
    assert ch == "owner_slack" and to == "owner_ceo"


def test_resolve_owner_world_channel_practice_fallback():
    state = {"channels": [
        {"id": "p1_cto_email", "owner": "person:p1_cto", "kind": "comms/email"},
        {"id": "p_owner_slack", "owner": "person:p_owner", "kind": "comms/slack"},
    ]}
    ch, to = nodes._resolve_owner_world_channel(state)
    assert ch == "p_owner_slack" and to == "p_owner"


def test_teamchat_fallback_owner_approvals():
    # BUG 6: 'owner-approvals' is the valid teamchat channel in the final world
    assert "owner-approvals" in nodes._TEAMCHAT_CHANNEL_FALLBACKS
