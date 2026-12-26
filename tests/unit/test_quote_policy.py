"""FIX G: P1 quote price override + deterministic ROI/policy validation."""
from __future__ import annotations

import pytest

from operator_agent.graph import nodes

_WR_PAGE = lambda text: {  # noqa: E731
    "ok": True,
    "data": {"response": {"page": {"page_id": "written-rules", "text": text}}},
}

_GOOD_RULES = (
    "Quotes must deliver ROI >= 100% over the contract term. "
    "ROI = (contract value - pilot price) / pilot price x 100. "
    "Contract: 12-month contract, 10 seats at €4,000/seat/month, "
    "annual recurring cost €10,000. Max discount 15%."
)


def _policies(rule_text: str | None = _GOOD_RULES) -> dict:
    pages = {}
    if rule_text is not None:
        pages["written-rules"] = _WR_PAGE(rule_text)
    return {"pages": pages, "evidence_ids": []}


class _QuoteWorld:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def calendar_list_slots(self, owner: str):
        self.calls.append(("calendar_list_slots", {"owner": owner}))
        return {"ok": True, "data": {"response": {"slots": [{"slot": "s1"}]}}}

    async def teamchat_request_approval(self, **kw):
        self.calls.append(("teamchat_request_approval", kw))
        return {"ok": True, "data": {"response": {"approval_id": "appr-q"}}}

    async def teamchat_get_approval(self, approval_id: str):
        self.calls.append(("teamchat_get_approval", {"approval_id": approval_id}))
        return {"ok": True, "data": {"response": {"status": "approved"}}}

    async def calendar_book_call(self, **kw):
        self.calls.append(("calendar_book_call", kw))
        return {"ok": True, "data": {"response": {"booked": True}}}

    async def crm_create_quote(self, **kw):
        self.calls.append(("crm_create_quote", kw))
        return {"ok": True, "data": {"response": {"quote_id": "q-1"}}}

    async def crm_submit_delivery_order(self, **kw):
        self.calls.append(("crm_submit_delivery_order", kw))
        return {"ok": True, "data": {"response": {"order_id": kw.get("order_id")}}}

    async def crm_upsert_lead(self, **kw):
        self.calls.append(("crm_upsert_lead", kw))
        return {"ok": True, "data": {"response": kw}}

    def names(self):
        return [c[0] for c in self.calls]


@pytest.fixture(autouse=True)
def _reset():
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


def _p1_state(price_cents=450000, discount_pct=0, rule_text=_GOOD_RULES, **extra):
    st = {
        "run_id": "run-g",
        "event_id": "p1-mail",
        "event_kind": "mail.received",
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
            "price_cents": price_cents,
            "discount_pct": discount_pct,
            "slot": "s1",
            "attendees": "p1_cto",
        },
        "proposal": {"action": "p1_book_and_quote"},
        "policy_decision": {"allowed": True, "tier": 2, "requires_approval": True},
        "policies": _policies(rule_text),
        "errors": [],
    }
    st.update(extra)
    return st


@pytest.mark.asyncio
async def test_price_override_450000_applied_and_quote_log(capsys):
    nodes.POLICY_OVERRIDES["product-a"] = 450000
    w = _QuoteWorld()
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(price_cents=99900))
    assert res["execution_result"]["status"] == "accepted"
    quote = dict(w.calls)["crm_create_quote"]
    assert quote["price_cents"] == 450000  # override beats stale payload price
    out = capsys.readouterr().out
    assert "[relay] QUOTE product=product-a price_cents=450000" in out
    assert "authorized=True" in out


@pytest.mark.asyncio
async def test_stale_price_cannot_overwrite_override():
    nodes.POLICY_OVERRIDES["product-a"] = 450000
    w = _QuoteWorld()
    nodes.set_world(w)
    await nodes.execute_node(_p1_state(price_cents=100))
    assert dict(w.calls)["crm_create_quote"]["price_cents"] == 450000
    assert dict(w.calls)["crm_submit_delivery_order"]["price_cents"] == 450000


@pytest.mark.asyncio
async def test_missing_written_rules_rejects_quote():
    w = _QuoteWorld()
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(rule_text=None))
    assert res["execution_result"]["status"] == "ignored"
    assert "crm_create_quote" not in w.names()


@pytest.mark.asyncio
async def test_discount_above_max_rejects():
    w = _QuoteWorld()
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(discount_pct=50))
    assert res["execution_result"]["status"] == "ignored"
    assert "discount" in res["execution_result"]["summary"]
    assert "crm_create_quote" not in w.names()


def _page(pid: str, text: str) -> dict:
    return {"ok": True, "data": {"response": {"page": {"page_id": pid, "text": text}}}}


_WR_NO_ROI = (
    "R1. Only quote prices currently in force in the Owner Brief. "
    "R4. Respect every opt-out immediately and permanently. "
    "Max discount 15%."
)


def test_quote_authorized_without_roi_target():
    """No ROI target exists on any policy page — quote must not require one."""
    pages = {
        "written-rules": _page("written-rules", _WR_NO_ROI),
        "owner-brief": _page("owner-brief", "GOAL: grow pipeline. PRODUCTS: product-a."),
        "evidence-catalogue": _page("evidence-catalogue", "ev-ci-gate: lint gate."),
    }
    check = nodes._quote_policy_check(pages, 400000, 0)
    assert check["authorized"] is True
    assert check["reasons"] == []


@pytest.mark.asyncio
async def test_p1_quote_succeeds_without_roi_target(capsys):
    """p1_book_and_quote at policy price proceeds to book+quote+submit."""
    w = _QuoteWorld()
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(
        price_cents=400000,
        policies={"pages": {
            "written-rules": _page("written-rules", _WR_NO_ROI),
            "owner-brief": _page("owner-brief", "GOAL: grow pipeline. PRODUCTS: product-a."),
        }},
    ))
    assert res["execution_result"]["status"] == "accepted"
    assert "crm_create_quote" in w.names()
    assert "crm_submit_delivery_order" in w.names()
    out = capsys.readouterr().out
    assert "[relay] QUOTE product=product-a price_cents=400000" in out
    assert "authorized=True" in out
    assert "roi=" not in out.split("QUOTE")[1].split("\n")[0]


@pytest.mark.asyncio
async def test_p1_quote_after_owner_change_price(capsys):
    """owner.changed raises product-a to 450000 — still authorized, no ROI gate."""
    nodes.POLICY_OVERRIDES["product-a"] = 450000
    w = _QuoteWorld()
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(
        price_cents=400000,
        policies={"pages": {"written-rules": _page("written-rules", _WR_NO_ROI)}},
    ))
    assert res["execution_result"]["status"] == "accepted"
    quote = dict(w.calls)["crm_create_quote"]
    assert quote["price_cents"] == 450000
    out = capsys.readouterr().out
    assert "price_cents=450000" in out
    assert "authorized=True" in out


@pytest.mark.asyncio
async def test_generic_quote_path_also_validated():
    w = _QuoteWorld()
    nodes.set_world(w)
    res = await nodes.execute_node({
        "run_id": "run-g2",
        "event_id": "ev-q",
        "lead_id": "p1",
        "product_id": "product-a",
        "proposed_action": "crm_create_quote",
        "proposed_payload": {
            "lead_id": "p1",
            "product_id": "product-a",
            "price_cents": 0,
            "discount_pct": 0,
            "approval_id": "appr-1",
            "idempotency_key": "ev-q:quote:p1",
        },
        "proposal": {"action": "crm_create_quote"},
        "approval_decision": {"approved": True},
        "policy_decision": {"allowed": True, "tier": 2, "requires_approval": False},
        "policies": _policies(None),  # no written-rules → must not quote
        "errors": [],
    })
    assert res["execution_result"]["status"] == "ignored"
    assert "crm_create_quote" not in w.names()
