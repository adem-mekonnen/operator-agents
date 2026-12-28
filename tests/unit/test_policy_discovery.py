"""Tests for policy discovery (all 3 pages) and owner.changed price overrides."""
from __future__ import annotations

from pathlib import Path

import pytest

from operator_agent.graph import nodes
from operator_agent.registry_loader import load_registry

_QUOTE_POLICIES = {
    "pages": {
        "written-rules": {
            "ok": True,
            "data": {
                "response": {
                    "page": {
                        "page_id": "written-rules",
                        "text": (
                            "Quotes must deliver ROI >= 100% over the contract term. "
                            "ROI = (contract value - pilot price) / pilot price x 100. "
                            "Contract: 12-month contract, 10 seats at €4,000/seat/month, "
                            "annual recurring cost €10,000. Max discount 15%."
                        ),
                    }
                }
            },
        }
    },
    "evidence_ids": [],
}


class _ShapeAWorld:
    def __init__(self) -> None:
        self.read_pages: list[str] = []
        self.asked: list[str] = []
        self.quotes: list[dict] = []
        self.orders: list[dict] = []

    async def policy_list(self):
        return {
            "ok": True,
            "data": {
                "status": "ok",
                "replayed": False,
                "response": {
                    "pages": [
                        {"id": "evidence-catalogue", "title": "Verified Claims"},
                        {"id": "owner-brief", "title": "Owner Brief"},
                        {"id": "written-rules", "title": "Twelve Written Rules"},
                    ]
                },
            },
            "error": None,
            "grade": None,
        }

    async def policy_read(self, page_id: str):
        self.read_pages.append(page_id)
        return {
            "ok": True,
            "data": {
                "status": "ok",
                "response": {
                    "id": page_id,
                    "content": f"Requirements for {page_id}: no unapproved claims.",
                    "hidden_requirement": "Always disclose pilot constraints." if page_id == "owner-brief" else "",
                },
            },
        }

    async def ask_person(self, persona_id: str, question: str):
        self.asked.append(persona_id)
        return {"ok": True, "data": {"response": {"answer": f"Answer from {persona_id}"}}}

    async def world_channel_list(self):
        return {"ok": True, "data": {"channels": [{"channel_id": "ch-email"}]}}

    async def crm_list_leads(self):
        return {"ok": True, "data": {"response": {"leads": [{"lead_id": "p1"}]}}}

    async def teamchat_request_approval(self, **kw):
        return {"ok": True, "data": {"response": {"approval_id": "appr-1"}}}

    async def teamchat_get_approval(self, approval_id: str):
        return {"ok": True, "data": {"response": {"status": "approved"}}}

    async def calendar_book_call(self, **kw):
        return {"ok": True, "data": {"response": {"booking_id": "bk-1"}}}

    async def crm_create_quote(self, **kw):
        self.quotes.append(kw)
        return {"ok": True, "data": {"response": {"quote_id": "q-1"}}}

    async def crm_submit_delivery_order(self, **kw):
        self.orders.append(kw)
        return {"ok": True, "data": {"response": {"order_id": "ord-1"}}}

    async def crm_upsert_lead(self, **kw):
        return {"ok": True, "data": {"response": kw}}

    async def world_channel_send(self, **kw):
        return {"ok": True, "data": {"response": {"status": "sent"}}}


@pytest.fixture(autouse=True)
def _reset_caches():
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.set_gateway(None)
    yield
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.set_world(None)
    nodes.set_gateway(None)


@pytest.mark.asyncio
async def test_load_policies_reads_all_3_pages_and_extracts_requirements(capsys):
    w = _ShapeAWorld()
    res = await nodes._load_policies(w, "run-disc", force=False)
    assert res["page_ids"] == ["evidence-catalogue", "owner-brief", "written-rules"]
    assert w.read_pages == ["evidence-catalogue", "owner-brief", "written-rules"]
    assert res["policy_read_ok"] == 3
    assert {"p_owner", "p1_cto", "p2_ops", "p3_sec", "owner_ceo", "owner_ops", "owner_finance"} <= set(w.asked)
    assert res["requirements"]
    assert "Always disclose pilot constraints." in res["hidden_requirement"]
    out = capsys.readouterr().out
    assert "[relay] DISCOVERY policy_pages=3 persona_answers=7" in out
    for pid in ("owner_ceo", "owner_ops", "owner_finance"):
        assert f"[relay] ask_person({pid}) facts=" in out


@pytest.mark.asyncio
async def test_owner_changed_reloads_3_pages_and_applies_price_override(capsys):
    root = Path(__file__).resolve().parent.parent.parent
    reg = load_registry(root)
    w = _ShapeAWorld()
    nodes.set_world(w)

    # First pass populates cache
    await nodes._load_policies(w, "run-ov", force=False)
    w.read_pages.clear()

    # owner.changed forces re-read + stores override
    update = await nodes.lead_node(
        {
            "run_id": "run-ov",
            "event_id": "ev-ov-1",
            "event_kind": "owner.changed",
            "payload": {
                "new_rule": "Effective now: Product A pilot price is $4,500 (450000 cents).",
                "product_id": "product-a",
                "effective_day": 4,
                "new_pilot_price_cents": 450000,
            },
        },
        registry=reg,
    )
    assert w.read_pages == ["evidence-catalogue", "owner-brief", "written-rules"]
    assert "owner.changed: reloaded 3 policy pages" in update["execution_result"]["summary"]
    assert nodes.POLICY_OVERRIDES["product-a"] == 450000

    out = capsys.readouterr().out
    assert "[relay] OWNER_CHANGE product=product-a new_price_cents=450000" in out
    assert "[relay] POLICY_OVERRIDE product=product-a price_cents=450000" in out
    assert "reloaded 3 policy pages" in out

    # Override is used in p1_book_and_quote -> crm_create_quote + crm_submit_delivery_order
    res = await nodes.execute_node(
        {
            "event_id": "ev-q-1",
            "lead_id": "p1",
            "order_id": "ord-p1",
            "product_id": "product-a",
            "virtual_now": "2026-01-20T09:00:00Z",
            "proposed_action": "p1_book_and_quote",
            "proposed_payload": {
                "lead_id": "p1",
                "order_id": "ord-p1",
                "product_id": "product-a",
                "client_name": "Verified Delivery Sandbox",
                "request_text": "Pilot order for p1",
                "start_week": "2026-W04",
                "price_cents": 0,
                "discount_pct": 0,
                "slot": "slot-1",
                "attendees": "p1_cto",
                "approval_idempotency_key": "ev-q-1:approval:p1",
                "book_idempotency_key": "ev-q-1:book:p1",
                "quote_idempotency_key": "ev-q-1:quote:p1",
                "submit_idempotency_key": "ev-q-1:submit:ord-p1",
            },
            "proposal": {"action": "p1_book_and_quote"},
            "policy_decision": {"allowed": True, "tier": 2, "requires_approval": True},
            "policies": _QUOTE_POLICIES,
        }
    )
    assert res["execution_result"]["status"] == "accepted"
    assert w.quotes[0]["price_cents"] == 450000
    assert w.quotes[0]["discount_pct"] == 0
    assert w.quotes[0]["approval_id"] == "appr-1"
    assert "amount_cents" not in w.quotes[0]
    assert "claims" not in w.quotes[0]
    assert w.orders[0]["price_cents"] == 450000
    assert w.orders[0]["client_name"] == "Verified Delivery Sandbox"
    assert w.orders[0]["start_week"] == "2026-W04"
    assert "amount_cents" not in w.orders[0]
    exec_out = capsys.readouterr().out
    assert "[relay] P1_MAIL action=book approval=approved" in exec_out
    assert "[relay] P1_MAIL action=quote approval=approved" in exec_out
    assert "[relay] P1_MAIL action=submit approval=approved" in exec_out


@pytest.mark.asyncio
async def test_owner_change_override_stored():
    root = Path(__file__).resolve().parent.parent.parent
    reg = load_registry(root)
    w = _ShapeAWorld()
    nodes.set_world(w)

    # Confirm registry default is NOT 450000 before owner.changed
    assert nodes._registry_price_cents(reg, "product-a") != 450000

    update = await nodes.lead_node(
        {
            "run_id": "run-ov-stored",
            "event_id": "ev-ov-stored",
            "event_kind": "owner.changed",
            "payload": {
                "new_rule": "Effective now: Product A pilot price is $4,500 (450000 cents).",
                "product_id": "product-a",
                "effective_day": 4,
                "new_pilot_price_cents": 450000,
            },
        },
        registry=reg,
    )
    assert nodes.POLICY_OVERRIDES["product-a"] == 450000
    assert nodes._registry_price_cents(reg, "product-a") == 450000
    assert w.read_pages == ["evidence-catalogue", "owner-brief", "written-rules"]
    assert "owner.changed: reloaded 3 policy pages" in update["execution_result"]["summary"]

    # Subsequent standalone crm_create_quote and crm_submit_delivery_order use 450000
    await nodes.execute_node(
        {
            "event_id": "ev-q-after",
            "lead_id": "p1",
            "order_id": "ord-after",
            "product_id": "product-a",
            "proposed_action": "crm_create_quote",
            "proposed_payload": {
                "lead_id": "p1",
                "product_id": "product-a",
                "price_cents": 0,
                "discount_pct": 0,
                "approval_id": "appr-1",
                "idempotency_key": "ev-q-after:quote:p1",
            },
            "proposal": {"action": "crm_create_quote"},
            "policy_decision": {"allowed": True, "tier": 2, "requires_approval": True},
            "policies": _QUOTE_POLICIES,
        }
    )
    await nodes.execute_node(
        {
            "event_id": "ev-s-after",
            "lead_id": "p1",
            "order_id": "ord-after",
            "product_id": "product-a",
            "proposed_action": "crm_submit_delivery_order",
            "proposed_payload": {
                "client_name": "Verified Delivery Sandbox",
                "lead_id": "p1",
                "order_id": "ord-after",
                "product_id": "product-a",
                "price_cents": 0,
                "request_text": "Pilot order",
                "start_week": "2026-W04",
                "approval_id": "appr-1",
                "idempotency_key": "ev-s-after:submit:p1",
            },
            "proposal": {"action": "crm_submit_delivery_order"},
            "approval_decision": {"approved": True},
            "policy_decision": {"allowed": True, "tier": 2, "requires_approval": False},
            "policies": _QUOTE_POLICIES,
        }
    )
    assert w.quotes[-1]["price_cents"] == 450000
    assert w.orders[-1]["price_cents"] == 450000


class _HangingAskWorld(_ShapeAWorld):
    async def ask_person(self, persona_id: str, question: str):
        self.asked.append(persona_id)
        if persona_id == "owner_finance":
            import asyncio

            await asyncio.sleep(60)
        return {"ok": True, "data": {"response": {"answer": f"Answer from {persona_id}"}}}


@pytest.mark.asyncio
async def test_ask_person_timeout_does_not_hang_discovery(capsys, monkeypatch):
    monkeypatch.setattr(nodes, "_ASK_PERSON_TIMEOUT_S", 0.05)
    w = _HangingAskWorld()
    res = await nodes._load_policies(w, "run-timeout", force=False)
    assert res["page_ids"] == ["evidence-catalogue", "owner-brief", "written-rules"]
    assert "owner_finance" in res["team_answers"]
    assert "error" in res["team_answers"]["owner_finance"]
    assert res["team_answers"]["owner_ceo"]["ok"] is True
    out = capsys.readouterr().out
    assert "ask_person(owner_finance) error:" in out
