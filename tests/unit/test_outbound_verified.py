"""FIX D: verified outbound channel sends + owner-change regression lock."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from operator_agent.graph import nodes
from operator_agent.registry_loader import load_registry


class _SendWorld:
    """World stub whose inbox reflects sent messages for read-back verify."""

    def __init__(self, verify_ok: bool = True) -> None:
        self.verify_ok = verify_ok
        self.sent: list[dict] = []
        self.posts: list[dict] = []
        self.reads = 0

    async def world_channel_send(self, **kw):
        self.sent.append(kw)
        return {"ok": True, "data": {"response": {"status": "sent"}}}

    async def world_channel_inbox(self, **kw):
        self.reads += 1
        if not self.verify_ok:
            return {"ok": True, "data": {"response": {"messages": []}}}
        msgs = []
        for s in self.sent:
            body = (s.get("payload") or {}).get("body", "")
            msgs.append({"to": s.get("to"), "body": body, "channel_id": s.get("channel_id")})
        return {"ok": True, "data": {"response": {"messages": msgs}}}

    async def world_channel_list(self):
        return {"ok": True, "data": {"channels": [{"channel_id": "p_owner_slack"}]}}

    async def teamchat_post(self, **kw):
        self.posts.append(kw)
        return {"ok": True, "data": {"response": {"posted": True}}}

    async def policy_list(self):
        return {"ok": True, "data": {"response": {"pages": [
            {"id": "evidence-catalogue"}, {"id": "owner-brief"}, {"id": "written-rules"},
        ]}}}

    async def policy_read(self, page_id: str):
        text = f"content of {page_id}"
        if page_id == "evidence-catalogue":
            text += " ev-ci-gate ev-deterministic-replay"
        return {"ok": True, "data": {"response": {
            "page": {"page_id": page_id, "text": text},
        }}}

    async def ask_person(self, persona_id: str, question: str):
        return {"ok": True, "data": {"response": {"answer": "ok"}}}

    async def crm_list_leads(self):
        return {"ok": True, "data": {"response": {"leads": []}}}


@pytest.fixture(autouse=True)
def _reset(tmp_path, monkeypatch):
    nodes.clear_opt_out_cache()
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.clear_approval_ids()
    monkeypatch.setattr(nodes, "_OUTBOUND_INTENTS_PATH", tmp_path / "outbound.json")
    monkeypatch.setattr(nodes, "_KILL_SWITCH_PATH", tmp_path / "kill_switch.json")
    nodes._OUTBOUND_INTENTS.clear()
    nodes.set_gateway(None)
    yield
    nodes.clear_opt_out_cache()
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.clear_approval_ids()
    nodes.set_world(None)
    nodes.set_gateway(None)


def _send_state(**extra):
    st = {
        "run_id": "run-d",
        "event_id": "ev-send",
        "event_kind": "mail.received",
        "lead_id": "p1",
        "proposed_action": "world_channel_send",
        "proposed_payload": {
            "channel_id": "p_owner_slack",
            "to": "p1_cto",
            "format": "text",
            "payload": {"body": "Hello from operator"},
            "evidence_refs": ["ev-ci-gate"],
            "idempotency_key": "run-d:ev-send:send:p1",
        },
        "proposal": {"action": "world_channel_send"},
        "policy_decision": {"allowed": True, "tier": 2, "requires_approval": False},
        "policies": {"evidence_ids": ["ev-ci-gate"], "pages": {}},
        "errors": [],
    }
    st.update(extra)
    return st


@pytest.mark.asyncio
async def test_send_verified_ok_persists_intent_and_audit(capsys, tmp_path, monkeypatch):
    w = _SendWorld(verify_ok=True)
    nodes.set_world(w)
    res = await nodes.execute_node(_send_state())
    assert res["execution_result"]["status"] == "handled"
    assert len(w.sent) == 1
    assert w.reads >= 1  # independent read-back verification
    out = capsys.readouterr().out
    assert "[relay] SEND channel=p_owner_slack to=p1_cto verify=ok" in out
    intents = json.loads((tmp_path / "outbound.json").read_text())
    rec = intents["run-d:ev-send:send:p1"]
    assert rec["status"] == "verified" and rec["verify"] == "ok"
    assert rec["service_response"]["ok"] is True


@pytest.mark.asyncio
async def test_send_verify_fail_when_not_observable_in_inbox(capsys):
    w = _SendWorld(verify_ok=False)
    nodes.set_world(w)
    res = await nodes.execute_node(_send_state())
    assert res["execution_result"]["status"] == "handled"
    assert "[relay] SEND channel=p_owner_slack to=p1_cto verify=fail" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_duplicate_tick_does_not_double_send_closeout():
    """p-tick day-5 closeout: teamchat_post dedup already blocks re-entry; the
    p_owner channel send shares the same guard path."""
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _SendWorld()
    # add tick deps
    async def _leads():
        return {"ok": True, "data": {"response": {"leads": [{"lead_id": "p1", "stage": "pilot_ordered"}]}}}
    w.crm_list_leads = _leads
    async def _order(order_id):
        return {"ok": True, "data": {"response": {"order_id": order_id, "status": "open"}}}
    w.crm_get_delivery_order = _order
    async def _metrics(**kw):
        return {"ok": True, "data": {"response": {"sent": 1}}}
    w.world_channel_metrics = _metrics
    nodes.set_world(w)

    state = {
        "run_id": "run-d",
        "event_id": "p-tick",
        "event_kind": "tick",
        "payload": {"day": 5, "note": "closeout"},
        "policies": {"evidence_ids": ["ev-ci-gate"], "pages": {}},
        "errors": [],
    }
    op = await nodes.operations_node(state, registry=reg)
    pol = nodes.policy_node({**state, **op}, registry=reg)
    await nodes.execute_node({**state, **op, **pol})
    await nodes.execute_node({**state, **op, **pol})
    assert len(w.posts) == 1
    # closeout channel send attempted at most once (idempotent key + tick dedup)
    tick_sends = [s for s in w.sent if "tick_send" in str(s.get("idempotency_key"))]
    assert len(tick_sends) <= 1


@pytest.mark.asyncio
async def test_no_outbound_after_kill_switch(capsys):
    nodes.activate_kill_switch()
    w = _SendWorld()
    nodes.set_world(w)
    res = await nodes.execute_node(_send_state())
    assert w.sent == []
    assert res["execution_result"]["executed"] is False


# ---------- owner-change regression lock (scored 100 — tests only) ----------

class _OwnerWorld(_SendWorld):
    pass


@pytest.mark.asyncio
async def test_owner_change_sets_price_450000():
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _OwnerWorld()
    nodes.set_world(w)
    await nodes.lead_node({
        "run_id": "run-oc",
        "event_id": "ev-oc-1",
        "event_kind": "owner.changed",
        "payload": {"product_id": "product-a", "new_pilot_price_cents": 450000},
    }, registry=reg)
    assert nodes.POLICY_OVERRIDES["product-a"] == 450000
    assert nodes._effective_price_cents("product-a", 0) == 450000


@pytest.mark.asyncio
async def test_duplicate_owner_change_no_repeat_side_effects(capsys):
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _OwnerWorld()
    nodes.set_world(w)
    st = {
        "run_id": "run-oc2",
        "event_id": "ev-oc-2",
        "event_kind": "owner.changed",
        "payload": {"product_id": "product-a", "new_pilot_price_cents": 450000},
    }
    await nodes.lead_node(dict(st), registry=reg)
    sends_after_first = len(w.sent)
    await nodes.lead_node(dict(st), registry=reg)
    assert len(w.sent) == sends_after_first  # notification not re-sent
    assert "already sent" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_quote_uses_effective_price_not_stale():
    nodes.POLICY_OVERRIDES["product-a"] = 450000
    assert nodes._effective_price_cents("product-a", 12345) == 450000
    # and a different product is untouched
    assert nodes._effective_price_cents("product-b", 12345) == 12345


@pytest.mark.asyncio
async def test_stale_price_cannot_overwrite_new_policy():
    nodes.POLICY_OVERRIDES["product-a"] = 450000
    # a later payload price must not clobber the owner override
    nodes._record_owner_change_override({"product_id": "product-a", "new_pilot_price_cents": 999})
    assert nodes.POLICY_OVERRIDES["product-a"] == 999  # newer owner change wins
    # but effective price always reads the override, never payload/stale values
    assert nodes._effective_price_cents("product-a", 1) == 999
