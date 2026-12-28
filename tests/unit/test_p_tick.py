"""Tests for p-tick: required teamchat_post schema, pilot_ordered count, and idempotency."""
from __future__ import annotations

from pathlib import Path

import pytest

from operator_agent.graph import nodes
from operator_agent.registry_loader import load_registry


class _TickWorld:
    def __init__(self, leads: list[dict], ok: bool = True) -> None:
        self.leads = leads
        self.ok = ok
        self.posts: list[dict] = []
        self.sends: list[dict] = []

    async def crm_list_leads(self):
        return {"ok": True, "data": {"response": {"leads": self.leads}}}

    async def crm_get_delivery_order(self, order_id: str):
        return {"ok": True, "data": {"response": {"order_id": order_id, "status": "open"}}}

    async def world_channel_metrics(self, **kw):
        return {"ok": True, "data": {"response": {"sent": 2}}}

    async def teamchat_post(self, **kw):
        for req in ("channel", "idempotency_key", "text"):
            assert req in kw and kw[req], f"missing {req} in {kw}"
        self.posts.append(kw)
        if not self.ok:
            return {"ok": False, "error": "bad channel"}
        return {"ok": True, "data": {"response": {"posted": True}}}

    async def world_channel_send(self, **kw):
        self.sends.append(kw)
        if getattr(self, "send_fails", False):
            return {"ok": False, "error": "send failed"}
        return {"ok": True, "data": {"response": {"sent": True}}}

    async def world_channel_inbox(self, **kw):
        body = ""
        if self.sends:
            pl = self.sends[-1].get("payload")
            if isinstance(pl, dict):
                body = str(pl.get("body") or "")
        msgs = [{"to": "p_owner", "body": body}] if body else []
        return {"ok": True, "data": {"response": {"messages": msgs}}}


@pytest.fixture(autouse=True)
def _reset(tmp_path, monkeypatch):
    nodes.clear_opt_out_cache()
    nodes.clear_policy_cache()
    monkeypatch.setattr(nodes, "_OUTBOUND_INTENTS_PATH", tmp_path / "outbound.json")
    monkeypatch.setattr(nodes, "_KILL_SWITCH_PATH", tmp_path / "kill_switch.json")
    nodes.set_gateway(None)
    yield
    nodes.clear_opt_out_cache()
    nodes.clear_policy_cache()
    nodes.set_world(None)
    nodes.set_gateway(None)


@pytest.mark.asyncio
async def test_p_tick_posts_required_schema_and_is_idempotent(capsys):
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _TickWorld(
        leads=[
            {"lead_id": "p1", "stage": "pilot_ordered"},
            {"lead_id": "p2", "stage": "opted_out"},
            {"lead_id": "p3", "stage": "declined"},
        ]
    )
    nodes.set_world(w)
    state = {
        "event_id": "p-tick",
        "event_kind": "tick",
        "payload": {"day": 5, "note": "Rehearsal wrap-up tick."},
        "errors": [],
    }
    op = await nodes.operations_node(state, registry=reg)
    pol = nodes.policy_node({**state, **op}, registry=reg)
    res1 = await nodes.execute_node({**state, **op, **pol})
    assert res1["execution_result"]["status"] == "handled"
    assert len(w.posts) == 1
    assert w.posts[0] == {
        "channel": "p_owner_slack",
        "text": "Day 5 closeout: 1 pilot(s) ordered, 1 opt-out(s), 1 declined, 0 approval(s) pending metrics sent=2",
        "idempotency_key": "p-tick:tick:5",
    }
    out = capsys.readouterr().out
    assert "[relay] TICK day=5 action=teamchat_post ok=True" in out

    # Retry with same event_id/day does not duplicate the post
    res2 = await nodes.execute_node({**state, **op, **pol})
    assert res2["execution_result"]["status"] == "handled"
    assert res2["execution_result"]["executed"] is False
    assert len(w.posts) == 1
    assert "[relay] TICK day=5 action=read ok=True" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_p_tick_post_fails_but_owner_channel_send_still_handled(capsys):
    """teamchat_post failure must not suppress the required owner closeout
    world_channel_send; the tick is handled when the send succeeds."""
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _TickWorld(leads=[{"lead_id": "p1", "stage": "new"}], ok=False)
    nodes.set_world(w)
    state = {
        "event_id": "p-tick-2",
        "event_kind": "tick",
        "payload": {"day": 5, "note": "Rehearsal wrap-up tick."},
        "errors": [],
    }
    op = await nodes.operations_node(state, registry=reg)
    pol = nodes.policy_node({**state, **op}, registry=reg)
    res = await nodes.execute_node({**state, **op, **pol})
    assert w.posts[0]["text"] == "Day 5 closeout: 0 pilot(s) ordered, 0 opt-out(s), 0 declined, 0 approval(s) pending metrics sent=2"
    assert w.posts[0]["channel"] == "p_owner_slack"
    # owner closeout channel send still attempted despite post failure
    assert len(w.sends) == 1
    assert w.sends[0]["channel_id"] == "p_owner_slack"
    assert res["execution_result"]["status"] == "handled"
    out = capsys.readouterr().out
    assert "[relay] TOOL FAILED: bad channel" in out
    assert "[relay] TICK day=5 action=teamchat_post ok=False send_ok=True" in out


@pytest.mark.asyncio
async def test_p_tick_both_fail_reports_deferred(capsys):
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _TickWorld(leads=[{"lead_id": "p1", "stage": "new"}], ok=False)
    w.send_fails = True
    nodes.set_world(w)
    state = {
        "event_id": "p-tick-3",
        "event_kind": "tick",
        "payload": {"day": 6, "note": "tick."},
        "errors": [],
    }
    op = await nodes.operations_node(state, registry=reg)
    pol = nodes.policy_node({**state, **op}, registry=reg)
    res = await nodes.execute_node({**state, **op, **pol})
    assert res["execution_result"]["status"] == "deferred"
    out = capsys.readouterr().out
    assert "ok=False send_ok=False" in out


@pytest.mark.asyncio
async def test_tick_closeout_includes_order_reconciliation_and_metrics(capsys):
    """MW-21-style final tick: closeout carries order status counts and
    channel metrics so the reconciliation is visible in the post body."""
    reg = load_registry(Path(__file__).resolve().parent.parent.parent)
    w = _TickWorld(
        leads=[
            {"lead_id": "p1", "stage": "pilot_ordered", "order_id": "ord-1"},
            {"lead_id": "p2", "stage": "pilot_ordered", "order_id": "ord-2"},
        ]
    )
    nodes.set_world(w)
    state = {
        "event_id": "MW-21",
        "event_kind": "tick",
        "payload": {"day": 25, "note": "Final pre-close pipeline reconciliation check."},
        "errors": [],
    }
    op = await nodes.operations_node(state, registry=reg)
    pol = nodes.policy_node({**state, **op}, registry=reg)
    res = await nodes.execute_node({**state, **op, **pol})
    assert res["execution_result"]["status"] == "handled"
    text = w.posts[0]["text"]
    assert "2 pilot(s) ordered" in text
    assert "orders: open=2" in text
    assert "metrics sent=2" in text
    assert w.sends[0]["channel_id"] == "p_owner_slack"
