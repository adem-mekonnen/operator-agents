"""Smoke tests for the LangGraph skeleton — updated for relay→graph wiring.

The graph now:
  - routes lead → specialist → policy → execute (approval handled inside execute)
  - specialist_node calls ToolsMCP (injected via set_tools) for discovery
  - policy_node uses classify() + amount thresholds for requires_approval
  - execute_node calls ToolsMCP for the real action (refund/credit/skip/...)
"""
from __future__ import annotations

from pathlib import Path

import pytest

from operator_agent.graph.builder import build_graph
from operator_agent.graph.nodes import set_tools
from operator_agent.registry_loader import load_registry


class _MockTools:
    """Minimal mock ToolsMCP — returns empty discovery, ok actions."""
    async def get_ticket(self, tid): return {"ticket": {"order_id": "LKO-1", "text": "please check order status"}}
    async def get_order(self, oid): return {"order": {"order_id": "LKO-1", "meals": [], "total_cents": 0}}
    async def get_subscription(self, oid): return {"next_delivery_date": ""}
    async def refund(self, **kw): return {"ok": True}
    async def issue_credit(self, **kw): return {"ok": True}
    async def skip(self, **kw): return {"ok": True}
    async def pause(self, **kw): return {"ok": True}
    async def update_address(self, **kw): return {"ok": True}
    async def policy_list(self): return {"pages": []}
    async def policy_read(self, page_id): return {"page_id": page_id}
    async def ask_person(self, persona_id, question): return {"answer": "ok"}
    async def world_channel_list(self): return {"channels": [{"channel_id": "ch-1"}]}
    async def crm_list_leads(self): return {"leads": []}
    async def call(self, name, args): return {"ok": True}


@pytest.fixture
def registry():
    root = Path(__file__).resolve().parent.parent.parent
    return load_registry(root)


@pytest.fixture(autouse=True)
def _reset():
    import operator_agent.graph.nodes as _n
    _n._TOOLS = None
    _n._CHANGE_ORDER_RELEASED = False
    yield
    _n._TOOLS = None
    _n._CHANGE_ORDER_RELEASED = False


@pytest.mark.asyncio
async def test_graph_tier0_path(registry):
    """Graph runs end-to-end: lead → specialist → policy → execute."""
    set_tools(_MockTools())
    g = build_graph(registry)
    state = {
        "thread_id": "t-tier0",
        "incoming_text": "please check order status",
        "incoming_kind": "owner_message",
    }
    result = await g.ainvoke(state, config={"configurable": {"thread_id": "t-tier0"}})

    # lead routed to specialist
    assert result.get("lead_decision", {}).get("route_to") == "research"
    # specialist proposed an action
    assert "proposal" in result
    # policy allowed
    assert result.get("policy_decision", {}).get("allowed") is True
    # execute ran → execution_result present
    assert "execution_result" in result


@pytest.mark.asyncio
async def test_needs_approval_defers_tier2_action(registry):
    """Approval handled inside execute_node — tier-2 send defers until approved."""
    class _ApprovalMockWorld(_MockTools):
        async def policy_list(self): return {"pages": []}
        async def policy_read(self, page_id): return {"page_id": page_id}
        async def ask_person(self, persona_id, question): return {"answer": "ok"}
        async def world_channel_inbox(self, **kw): return {"messages": [{"text": "Tell me more"}]}
        async def teamchat_request_approval(self, **kw): return {"approval_id": "appr-live-1"}

    import operator_agent.graph.nodes as _n
    import json

    class _FakeGateway:
        async def call(self, agent_id, system_prompt, user_message, temperature=0.2, max_tokens=2048):
            if agent_id == "lead":
                return {"content": json.dumps({"route_to": "conversation"}), "model": "fake", "usage": {}, "cost_usd": 0.0}
            return {
                "content": json.dumps({
                    "action": "world_channel_send",
                    "lead_id": "L-1",
                    "channel_id": "ch-1",
                    "body": "Hello",
                    "claims": [{"claim_id": "C-PA-001", "evidence_file": "evidence/week2_pytest_summary.txt"}],
                }),
                "model": "fake",
                "usage": {},
                "cost_usd": 0.0,
            }

    _n.set_gateway(_FakeGateway())
    set_tools(_ApprovalMockWorld())
    g = build_graph(registry)
    state = {
        "thread_id": "t-appr-live",
        "run_id": "r-live",
        "event_id": "ev-live",
        "event_kind": "mail.received",
        "payload": {"lead_id": "L-1"},
    }
    try:
        result = await g.ainvoke(state, config={"configurable": {"thread_id": "t-appr-live"}})
    finally:
        _n.set_gateway(None)
    assert result.get("policy_decision", {}).get("allowed") is True
    assert result.get("policy_decision", {}).get("requires_approval") is True
    assert result.get("execution_result", {}).get("status") == "deferred"
    assert result.get("execution_result", {}).get("executed") is False