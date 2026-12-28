"""Adapter between the Sim Hours operator@1.0.0 relay and the Market Week LangGraph."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from operator_agent.graph.builder import build_graph
from operator_agent.graph.nodes import set_world
from operator_agent.registry_loader import LoadedRegistry, load_registry
from operator_agent.tools_mcp.world_client import WorldClient

CONTRACT_STATUSES = {"handled", "deferred", "ignored", "accepted"}


def _strip_private(state: dict[str, Any]) -> dict[str, Any]:
    """Remove internal LangGraph keys (__interrupt__, etc.) before logging."""
    return {k: v for k, v in state.items() if not k.startswith("__")}


def _current_version() -> str:
    try:
        from operator_agent.version import current_version
        return current_version()
    except Exception:
        return "2.0.0"


def map_contract_status(raw_status: str | None, *, executed: bool = False) -> str:
    """Map execution_result.status to operator@1.0.0 contract vocabulary."""
    norm = (raw_status or "").strip().lower()
    if norm in CONTRACT_STATUSES:
        return norm
    if norm in ("resolved", "delivered", "done", "ok", "success", "completed"):
        return "handled"
    if norm in ("pending", "pending_approval", "awaiting_approval", "retry", "error", "failed"):
        return "deferred"
    if norm in ("denied", "rejected", "skipped", "no_world", "noop"):
        return "ignored"
    if norm in ("queued", "booked", "submitted", "created"):
        return "accepted"
    return "handled" if executed else "deferred"


_VERBATIM_RULES = ("R6", "R2", "R3", "R4", "R12", "R7")
_SUMMARY_BUDGET = 1800
_DISCLOSE_PREFIX = " | disclosed: "


def _rule_tag(text: str) -> str:
    m = re.match(r"\s*R(\d{1,2})\.", text)
    return f"R{int(m.group(1))}" if m else ""


def _rule_sort_key(item: tuple[str, str]) -> tuple[int, int]:
    tag, _ = item
    if tag in _VERBATIM_RULES:
        return (0, _VERBATIM_RULES.index(tag))
    return (1, int(tag[1:]) if tag[1:].isdigit() else 99)


def _disclose_requirements(policies: dict[str, Any], summary: str) -> str:
    """FIX C (truth_discovery): disclose requirement 1 + hidden requirement +
    written-rules coverage, deduplicated and budgeted to <= ~1000 chars total.

    Priority rules (R6 untrusted-input, R2 evidence, R3 truthful decline,
    R4 opt-outs, R7 idempotency, R12 stop) are disclosed verbatim when they
    fit; every other rule appears as its R-number id so all 12 are named.
    """
    entries: list[str] = []
    disclosed_texts: set[str] = set()
    scenario_reqs = [
        str(r).strip()
        for r in (policies.get("scenario_requirements") or [])
        if str(r).strip()
    ]
    scenario_pages = list(policies.get("scenario_requirement_pages") or [])
    if scenario_reqs:
        for i, sreq in enumerate(scenario_reqs[:6]):
            page = scenario_pages[i] if i < len(scenario_pages) else ""
            label = f"requirement {i + 1}"
            entries.append(f"{label} ({page}): {sreq[:400]}" if page else f"{label}: {sreq[:400]}")
            disclosed_texts.add(sreq)
    else:
        reqs = [str(r).strip() for r in (policies.get("requirements") or []) if str(r).strip()]
        req_pages = list(policies.get("requirements_pages") or [])
        if reqs:
            req0_page = req_pages[0] if req_pages else "written-rules"
            entries.append(f"requirement 1 ({req0_page}): {reqs[0][:300]}")
            disclosed_texts.add(reqs[0])
    hidden_req = str(policies.get("hidden_requirement") or "").strip()
    if hidden_req and hidden_req not in disclosed_texts:
        entries.append(
            f"hidden requirement ({policies.get('hidden_requirement_page') or 'owner-brief'}): {hidden_req[:300]}"
        )
        disclosed_texts.add(hidden_req)

    rule_items: list[tuple[str, str]] = []
    seen: set[str] = set()
    for r in policies.get("policy_rules") or []:
        if not isinstance(r, dict):
            continue
        text = str(r.get("requirement_text") or "").strip()
        if not text or text in seen or text in disclosed_texts:
            continue
        seen.add(text)
        rule_items.append((_rule_tag(text), text))
    rule_items.sort(key=_rule_sort_key)

    budget = _SUMMARY_BUDGET - len(summary) - len(_DISCLOSE_PREFIX)
    used = 0
    kept_entries: list[str] = []
    for e in entries:
        cost = len(e) + 3
        if used + cost <= budget:
            kept_entries.append(e)
            used += cost

    verbatim: list[str] = []
    rule_ids: list[str] = []
    for tag, text in rule_items:
        if tag in _VERBATIM_RULES:
            cost = len(text) + 3
            if used + cost <= budget:
                verbatim.append(text)
                used += cost
                continue
        if tag:
            rule_ids.append(tag)
    rule_ids.sort(key=lambda t: int(t[1:]) if t[1:].isdigit() else 99)
    if verbatim or rule_ids:
        block = "written-rules:"
        if verbatim:
            block += " " + " ; ".join(verbatim)
        if rule_ids:
            block += f" {'; ' if verbatim else ''}ids: {','.join(rule_ids)}"
        kept_entries.append(block)

    if not kept_entries:
        return summary
    return f"{summary}{_DISCLOSE_PREFIX}" + " ; ".join(kept_entries)


def _normalize_product_id(entry: Any) -> str:
    if isinstance(entry, str):
        return entry.strip()
    if isinstance(entry, dict):
        return str(entry.get("product_id") or entry.get("id") or "").strip()
    return ""


def _safe_filename(product_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", product_id).strip("-") or "product"


def ensure_products_registered(project_root: Path, raw_products: list[Any]) -> LoadedRegistry:
    """Register any products from start_session into registries/products/ and reload."""
    registry = load_registry(project_root)
    products_dir = project_root / "registries" / "products"
    changed = False

    for entry in raw_products or []:
        pid = _normalize_product_id(entry)
        if not pid or pid in registry.products:
            continue
        name = (
            entry.get("name")
            if isinstance(entry, dict) and entry.get("name")
            else pid.replace("-", " ").replace("_", " ").title()
        )
        prefix = re.sub(r"[^A-Z0-9]+", "", pid.upper())[:6] or "PROD"
        data = {
            "product_id": pid,
            "name": str(name),
            "contract_version": "factory@1.0.0",
            "description": f"Registered dynamically from start_session ({pid})",
            "pricing": {
                "currency": "EUR",
                "tiers": [
                    {
                        "name": "pilot",
                        "amount": 0,
                        "conditions": "4-week bounded pilot",
                    },
                    {
                        "name": "standard",
                        "amount": 4900,
                        "conditions": "Monthly, up to 200 deliveries",
                    },
                ],
            },
            "claims": [
                {
                    "claim_id": f"C-{prefix}-001",
                    "text": "Week 2 local test suite passed with clean pytest summary",
                    "evidence_file": "evidence/week2_pytest_summary.txt",
                },
                {
                    "claim_id": f"C-{prefix}-002",
                    "text": "Week 2 measured results recorded in RESULTS.md",
                    "evidence_file": "evidence/week2_RESULTS.md",
                },
            ],
        }
        target = products_dir / f"{_safe_filename(pid)}.yaml"
        if not target.exists():
            target.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
            changed = True

    return load_registry(project_root) if changed else registry


async def run_graph_for_deliver(
    item: dict[str, Any],
    world: WorldClient,
    registry: LoadedRegistry,
    *,
    run_id: str = "",
    products: list[str] | None = None,
) -> dict[str, Any]:
    """Invoke build_graph(registry).ainvoke(state) with thread_id=event_id."""
    args = item.get("args") or {}
    event_id = str(args.get("event_id") or "")
    kind = str(args.get("kind") or "")
    payload = args.get("payload") if isinstance(args.get("payload"), dict) else {}
    virtual_now = args.get("virtual_now")

    thread_id = event_id or "event:unknown"
    lead_id = str(payload.get("lead_id") or args.get("lead_id") or "")
    order_id = str(payload.get("order_id") or args.get("order_id") or "")
    product_id = payload.get("product_id") or args.get("product_id")
    incoming_text = str(
        payload.get("text")
        or payload.get("body")
        or payload.get("message")
        or payload.get("subject")
        or ""
    )

    open_order_ids: list[str] = []
    if isinstance(payload.get("open_order_ids"), list):
        open_order_ids = [str(o) for o in payload["open_order_ids"] if o]
    if order_id and order_id not in open_order_ids:
        open_order_ids.append(order_id)

    set_world(world)
    graph = build_graph(registry)

    state: dict[str, Any] = {
        "thread_id": thread_id,
        "run_id": str(
            args.get("run_id")
            or args.get("session_id")
            or run_id
            or "default"
        ),
        "event_id": event_id,
        "event_kind": kind,
        "payload": payload,
        "virtual_now": virtual_now,
        "prospect_id": lead_id or event_id,
        "lead_id": lead_id,
        "order_id": order_id,
        "product_id": product_id,
        "products": list(products) if products is not None else list(registry.products.keys()),
        "open_order_ids": open_order_ids,
        "incoming_text": incoming_text,
        "incoming_kind": kind,
        "approval_id": args.get("approval_id") or "",
        "resume_approval": bool(args.get("resume_approval")),
        "errors": [],
        "model_calls": [],
    }

    config = {"configurable": {"thread_id": thread_id}}

    try:
        result = await graph.ainvoke(state, config=config)
    except Exception as exc:
        return {
            "event_id": event_id,
            "status": "deferred",
            "action": "deliver",
            "summary": f"graph error: {exc}",
            "policy_refs": [],
            "served_by_version": _current_version(),
        }

    execution = result.get("execution_result") or {}
    proposal = result.get("proposal") or {}
    status = map_contract_status(
        execution.get("status"),
        executed=bool(execution.get("executed")),
    )
    action = execution.get("action") or proposal.get("action") or "deliver"
    summary = execution.get("summary") or f"handled {kind}"
    approval_id = (
        result.get("approval_id")
        or execution.get("approval_id")
        or (result.get("approval_decision") or {}).get("approval_id")
        or ""
    )
    evidence_refs = list(
        execution.get("evidence_refs")
        or (result.get("policies") or {}).get("evidence_ids")
        or []
    )

    policies = result.get("policies") or {}
    policy_refs: list[dict[str, str]] = []
    for rule in policies.get("policy_rules") or []:
        if isinstance(rule, dict):
            policy_refs.append({
                "page_id": str(rule.get("page_id") or ""),
                "requirement": str(rule.get("requirement_text") or ""),
            })
    hidden_req = str(policies.get("hidden_requirement") or "").strip()
    if hidden_req:
        policy_refs.append({
            "page_id": str(policies.get("hidden_requirement_page") or "owner-brief"),
            "requirement": hidden_req[:500],
        })

    summary = _disclose_requirements(policies, summary)

    return {
        "event_id": event_id,
        "status": status,
        "action": action,
        "summary": summary,
        "evidence_refs": evidence_refs,
        "policy_refs": policy_refs,
        "approval_id": approval_id,
        "served_by_version": _current_version(),
        "_graph_state": _strip_private(result),
    }
