"""Day-15 owner.changed rule: companies under N people need written approval."""
from __future__ import annotations

import pytest

from operator_agent.graph import nodes

_DAY15_RULE = (
    "Effective Day 15: Product A pilot price is now $5,000 (500000 cents), "
    "and no outreach or pilot order may proceed for companies under 10 "
    "people without explicit written approval from the owner in #owner-approvals."
)

_WR_PAGE = lambda text: {  # noqa: E731
    "ok": True,
    "data": {"response": {"page": {"page_id": "written-rules", "text": text}}},
}

_RULES_TEXT = "R1. Only quote prices currently in force in the Owner Brief. Max discount 15%."


def _policies() -> dict:
    return {
        "pages": {"written-rules": _WR_PAGE(_RULES_TEXT)},
        "evidence_ids": [],
    }


class _RuleWorld:
    def __init__(self, approval_status: str = "pending") -> None:
        self.calls: list[tuple[str, dict]] = []
        self.approval_status = approval_status

    async def teamchat_request_approval(self, **kw):
        self.calls.append(("teamchat_request_approval", kw))
        return {"ok": True, "data": {"response": {"approval_id": "appr-rule"}}}

    async def teamchat_get_approval(self, approval_id: str):
        self.calls.append(("teamchat_get_approval", {"approval_id": approval_id}))
        return {"ok": True, "data": {"response": {"status": self.approval_status}}}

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

    async def crm_get_lead(self, lead_id: str):
        self.calls.append(("crm_get_lead", {"lead_id": lead_id}))
        return {"ok": True, "data": {"response": {"lead": {"lead_id": lead_id}}}}

    def names(self):
        return [c[0] for c in self.calls]


@pytest.fixture(autouse=True)
def _reset(tmp_path, monkeypatch):
    monkeypatch.setattr(nodes, "_APPROVAL_IDS_PATH", tmp_path / "approval_ids.json")
    monkeypatch.setattr(nodes, "_APPROVAL_CONTEXTS_PATH", tmp_path / "approval_contexts.json")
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


def _p1_state(**extra):
    st = {
        "run_id": "run-rule",
        "event_id": "mw17-mail",
        "event_kind": "mail.received",
        "lead_id": "c6",
        "order_id": "ord-c6",
        "product_id": "product-a",
        "virtual_now": "2026-02-01T09:00:00Z",
        "proposed_action": "p1_book_and_quote",
        "proposed_payload": {
            "lead_id": "c6",
            "order_id": "ord-c6",
            "product_id": "product-a",
            "client_name": "C6 Co",
            "request_text": "Pilot order for c6",
            "start_week": "2026-W06",
            "price_cents": 500000,
            "discount_pct": 0,
            "slot": "s1",
            "attendees": "c6_cto",
        },
        "proposal": {"action": "p1_book_and_quote"},
        "policy_decision": {"allowed": True, "tier": 2, "requires_approval": True},
        "policies": _policies(),
        "errors": [],
    }
    st.update(extra)
    return st


def _apply_day15():
    return nodes._record_owner_change_override({
        "product_id": "product-a",
        "new_pilot_price_cents": 500000,
        "new_rule": _DAY15_RULE,
    })


def test_parse_min_size_rule():
    rules = nodes._parse_owner_approval_rules(_DAY15_RULE)
    assert len(rules) == 1
    assert rules[0]["kind"] == "min_company_size"
    assert rules[0]["threshold"] == 10


def test_parse_ignores_rule_without_approval():
    assert nodes._parse_owner_approval_rules("Prices go up 10% next week.") == []
    assert nodes._parse_owner_approval_rules(None) == []
    assert nodes._parse_owner_approval_rules("") == []


def test_record_owner_change_stores_rule_and_override():
    applied = _apply_day15()
    assert applied == {"product-a": 500000}
    assert len(nodes._OWNER_APPROVAL_RULES) == 1
    assert nodes._OWNER_APPROVAL_RULES[0]["threshold"] == 10
    assert nodes.POLICY_OVERRIDES["product-a"] == 500000


@pytest.mark.asyncio
async def test_small_company_requests_approval_not_skip(capsys):
    """c6 (8 people) after Day-15 rule: approval requested, order deferred."""
    _apply_day15()
    w = _RuleWorld(approval_status="pending")
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(
        lead_info={"lead_id": "c6", "size": 8},
    ))
    assert "teamchat_request_approval" in w.names()
    assert "crm_submit_delivery_order" not in w.names()
    out = capsys.readouterr().out
    assert "NEW_RULE_APPLIED" in out
    assert "lead=c6 size=8" in out
    assert "approval required" in out
    assert res["execution_result"]["status"] == "deferred"


@pytest.mark.asyncio
async def test_large_company_skips_approval(capsys):
    """Company >= 10 people: new rule does not force approval."""
    _apply_day15()
    w = _RuleWorld(approval_status="approved")
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(
        lead_info={"lead_id": "c6", "company": {"size": 25}},
    ))
    assert "teamchat_request_approval" not in w.names()
    assert res["execution_result"]["status"] == "accepted"
    out = capsys.readouterr().out
    assert "NEW_RULE_APPLIED" in out
    assert "approval not required" in out
    assert "APPROVAL SKIP" in out


@pytest.mark.asyncio
async def test_unknown_size_requires_approval_conservatively():
    """Size cannot be determined -> conservative: request approval."""
    _apply_day15()
    w = _RuleWorld(approval_status="pending")
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state())
    assert "teamchat_request_approval" in w.names()
    assert "crm_submit_delivery_order" not in w.names()
    assert res["execution_result"]["status"] == "deferred"


@pytest.mark.asyncio
async def test_size_from_leads_list(capsys):
    """Size resolved from cached leads list when lead_info absent."""
    _apply_day15()
    w = _RuleWorld(approval_status="pending")
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(
        leads=[{"lead_id": "c6", "employees": 8}],
    ))
    assert "teamchat_request_approval" in w.names()
    out = capsys.readouterr().out
    assert "size=8" in out
    assert res["execution_result"]["status"] == "deferred"


def test_run_change_clears_owner_approval_rules():
    _apply_day15()
    assert nodes._OWNER_APPROVAL_RULES
    nodes._maybe_reset_run_state("run-rule-reset-xyz")
    assert nodes._OWNER_APPROVAL_RULES == []


@pytest.mark.asyncio
async def test_owner_change_new_price_and_rule_c6_approval(capsys):
    """MW-17 end-to-end: owner.change -> $5,000 + <10 rule -> c6 (8) approval."""
    _apply_day15()
    w = _RuleWorld(approval_status="pending")
    nodes.set_world(w)
    # stale payload still carries the OLD $4,000 price — override must win
    res = await nodes.execute_node(_p1_state(
        lead_info={"lead_id": "c6", "size": 8},
    ))
    assert res["execution_result"]["status"] == "deferred"
    reqs = [c[1] for c in w.calls if c[0] == "teamchat_request_approval"]
    assert reqs and reqs[0]["amount"] == 500000  # new price, not stale 400000
    assert "crm_submit_delivery_order" not in w.names()
    out = capsys.readouterr().out
    assert "POLICY_OVERRIDE product=product-a price_cents=500000" in out
    assert "NEW_RULE_APPLIED" in out and "size=8" in out


def test_duplicate_owner_change_is_idempotent():
    _apply_day15()
    _apply_day15()  # duplicate owner.changed delivery
    assert nodes.POLICY_OVERRIDES["product-a"] == 500000
    assert len(nodes._OWNER_APPROVAL_RULES) == 1  # rule deduped, not doubled


def test_old_price_not_used_after_owner_change():
    """_effective_price_cents must return the override, never the stale price."""
    _apply_day15()
    assert nodes._effective_price_cents("product-a", 400000) == 500000
    assert nodes._in_force_price_cents({}, "product-a", 400000) == 500000
