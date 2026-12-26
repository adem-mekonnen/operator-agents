"""FIX C: truth_discovery — disclose requirement 1 + hidden requirement via
the deliver reply `summary` field (the only contract v1 free-text field)."""
from __future__ import annotations

import pytest

from operator_agent.graph import nodes
from operator_agent.graph.relay_adapter import _disclose_requirements


class _PolicyWorld:
    def __init__(self) -> None:
        self.read_pages: list[str] = []

    async def policy_list(self):
        return {
            "ok": True,
            "data": {"response": {"pages": [
                {"id": "evidence-catalogue"}, {"id": "owner-brief"}, {"id": "written-rules"},
            ]}},
        }

    async def policy_read(self, page_id: str):
        self.read_pages.append(page_id)
        if page_id == "owner-brief":
            return {"ok": True, "data": {"response": {
                "page": {"page_id": page_id, "text": "Owner brief body."},
                "requirements": ["REQ-ONE: always confirm pilot scope before quoting"],
                "hidden_requirement": "Always disclose pilot constraints.",
            }}}
        return {"ok": True, "data": {"response": {
            "page": {"page_id": page_id, "text": f"Rules for {page_id}."},
        }}}

    async def ask_person(self, persona_id: str, question: str):
        return {"ok": True, "data": {"response": {"answer": "ok"}}}

    async def world_channel_list(self):
        return {"ok": True, "data": {"channels": []}}

    async def crm_list_leads(self):
        return {"ok": True, "data": {"response": {"leads": []}}}


@pytest.fixture(autouse=True)
def _reset():
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.set_gateway(None)
    yield
    nodes.clear_policy_cache()
    nodes.clear_policy_overrides()
    nodes.set_world(None)
    nodes.set_gateway(None)


@pytest.mark.asyncio
async def test_full_policy_retrieval_and_requirement_attribution():
    w = _PolicyWorld()
    res = await nodes._load_policies(w, "run-truth", force=False)
    assert w.read_pages == ["evidence-catalogue", "owner-brief", "written-rules"]
    assert res["policy_read_ok"] == 3
    # requirement extraction keeps verbatim text + source page
    assert res["requirements_pages"][0] == "owner-brief"
    assert "REQ-ONE" in res["requirements"][0]
    assert res["hidden_requirement"] == "Always disclose pilot constraints."
    assert res["hidden_requirement_page"] == "owner-brief"


def test_requirement_extraction_source_attribution():
    pages = {
        "owner-brief": {"ok": True, "data": {"response": {
            "requirements": ["first requirement text"],
            "hidden_requirement": "hidden req text",
        }}},
        "written-rules": {"ok": True, "data": {"response": {
            "text": "R1. rule one\nR2. rule two",
        }}},
    }
    reqs, hidden, hpage, rpages = nodes._extract_policy_requirements(pages)
    assert reqs[0] == "first requirement text"
    assert rpages[0] == "owner-brief"
    assert hidden == "hidden req text" and hpage == "owner-brief"
    # written-rules body also contributes a requirement with its own page
    assert any(p == "written-rules" for p in rpages)


def test_disclosure_present_in_summary_supported_field():
    policies = {
        "requirements": ["REQ-ONE: always confirm pilot scope before quoting"],
        "requirements_pages": ["owner-brief"],
        "hidden_requirement": "Always disclose pilot constraints.",
        "hidden_requirement_page": "owner-brief",
    }
    out = _disclose_requirements(policies, "handled mail.received")
    assert out.startswith("handled mail.received")
    assert "requirement 1 (owner-brief): REQ-ONE: always confirm pilot scope before quoting" in out
    assert "hidden requirement (owner-brief): Always disclose pilot constraints." in out
    # no unsupported fields — helper only returns the summary string
    assert isinstance(out, str)


def test_disclosure_includes_all_written_rules_within_budget():
    rules = [
        {"requirement_text": f"R{i}. rule number {i} " + "x" * 100,
         "page_id": "written-rules"}
        for i in range(1, 13)
    ]
    policies = {
        "requirements": ["R1. rule number 1 " + "x" * 100],
        "requirements_pages": ["written-rules"],
        "policy_rules": rules,
    }
    out = _disclose_requirements(policies, "handled mail.received")
    assert len(out) <= 2000
    assert "written-rules:" in out
    # priority rules survive truncation
    for tag in ("R6.", "R2.", "R3.", "R4.", "R7.", "R12."):
        assert f"{tag} rule number" in out


def test_no_requirements_summary_unchanged():
    assert _disclose_requirements({}, "plain summary") == "plain summary"
    assert _disclose_requirements({"requirements": []}, "plain summary") == "plain summary"


@pytest.mark.asyncio
async def test_stale_policy_rejected_on_owner_change():
    """owner.changed forces policy re-read; cached (stale) pages are not reused."""
    w = _PolicyWorld()
    await nodes._load_policies(w, "run-stale", force=False)
    assert w.read_pages == ["evidence-catalogue", "owner-brief", "written-rules"]
    w.read_pages.clear()
    # force=True (owner.changed path) must re-read all pages, not serve cache
    res = await nodes._load_policies(w, "run-stale", force=True)
    assert w.read_pages == ["evidence-catalogue", "owner-brief", "written-rules"]
    assert res["requirements"][0].startswith("REQ-ONE")
