"""FIX B: durable approval re-poll — re-process must poll stored approval_id, never re-request."""
from __future__ import annotations

import pytest

from operator_agent.graph import nodes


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


class _ApprovalWorld:
    def __init__(self, approval_status: str = "approved", get_raises: bool = False) -> None:
        self.approval_status = approval_status
        self.get_raises = get_raises
        self.calls: list[tuple[str, dict]] = []
        self._next_aid = 0

    async def calendar_list_slots(self, owner: str):
        self.calls.append(("calendar_list_slots", {"owner": owner}))
        return {"ok": True, "data": {"response": {"slots": [{"slot": "2026-W04-tue-10"}]}}}

    async def teamchat_request_approval(self, **kw):
        self._next_aid += 1
        aid = f"appr-{self._next_aid}"
        self.calls.append(("teamchat_request_approval", {**kw, "_aid": aid}))
        return {"ok": True, "data": {"response": {"approval_id": aid}}}

    async def teamchat_get_approval(self, approval_id: str):
        self.calls.append(("teamchat_get_approval", {"approval_id": approval_id}))
        if self.get_raises:
            raise RuntimeError("approval service unavailable")
        return {
            "ok": True,
            "data": {"response": {"approval_id": approval_id, "status": self.approval_status}},
        }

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

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


@pytest.fixture(autouse=True)
def _reset(tmp_path, monkeypatch):
    monkeypatch.setattr(nodes, "_APPROVAL_IDS_PATH", tmp_path / "approval_ids.json")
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


def _p1_state(run_id: str = "run-b", event_id: str = "p1-mail", **extra):
    st = {
        "run_id": run_id,
        "event_id": event_id,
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
            "price_cents": 450000,
            "discount_pct": 5,  # exception -> owner approval required (BUG 1)
            "slot": "2026-W04-tue-10",
            "attendees": "p1_cto",
        },
        "proposal": {"action": "p1_book_and_quote"},
        "policy_decision": {"allowed": True, "tier": 2, "requires_approval": True},
        "policies": _QUOTE_POLICIES,
        "errors": [],
    }
    st.update(extra)
    return st


@pytest.mark.asyncio
async def test_in_force_price_no_exception_skips_approval(capsys):
    """BUG 1: in-force price with no exception -> no approval request, direct execute."""
    w = _ApprovalWorld(approval_status="pending")
    nodes.set_world(w)
    st = _p1_state(run_id="run-skip")
    st["proposed_payload"]["discount_pct"] = 0
    res = await nodes.execute_node(st)
    assert res["execution_result"]["status"] == "accepted"
    names = w.names()
    assert "teamchat_request_approval" not in names
    assert "teamchat_get_approval" not in names
    assert "calendar_book_call" in names and "crm_create_quote" in names
    assert "[relay] APPROVAL SKIP" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_first_request_then_approved_executes(capsys):
    w = _ApprovalWorld(approval_status="approved")
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(run_id="run-b1"))
    assert res["execution_result"]["status"] == "accepted"
    names = w.names()
    assert names.count("teamchat_request_approval") == 1
    assert names.count("teamchat_get_approval") == 1
    assert "[relay] APPROVAL POLL aid=appr-1" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_pending_defers_and_stores_approval_id(capsys):
    w = _ApprovalWorld(approval_status="pending")
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(run_id="run-b2"))
    assert res["execution_result"]["status"] == "deferred"
    assert res["execution_result"]["approval_id"] == "appr-1"
    # aid persisted under f"{run_id}:{event_id}:approval_id"
    assert nodes._lookup_stored_approval_id("run-b2", "p1-mail") == "appr-1"
    assert w.names().count("teamchat_request_approval") == 1
    assert w.names().count("teamchat_get_approval") == 3  # 0s, 1s, 2s


@pytest.mark.asyncio
async def test_reprocess_repolls_stored_aid_no_rerequest(capsys):
    """Deferred delivery re-process: poll existing approval, never request a new one."""
    w = _ApprovalWorld(approval_status="pending")
    nodes.set_world(w)
    await nodes.execute_node(_p1_state(run_id="run-b3"))
    assert w.names().count("teamchat_request_approval") == 1

    # Approval decision becomes available; relay re-delivers with resume_approval.
    w.approval_status = "approved"
    res = await nodes.execute_node(
        _p1_state(run_id="run-b3", resume_approval=True, approval_id="")
    )
    assert res["execution_result"]["status"] == "accepted"
    names = w.names()
    assert names.count("teamchat_request_approval") == 1  # still only the original
    assert "teamchat_get_approval" in names
    assert "crm_create_quote" in names
    out = capsys.readouterr().out
    assert "[relay] P1_MAIL approval re-poll approval_id=appr-1" in out
    assert "[relay] APPROVAL POLL aid=appr-1" in out


@pytest.mark.asyncio
async def test_rejected_declines_without_side_effects():
    w = _ApprovalWorld(approval_status="rejected")
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(run_id="run-b4"))
    assert res["execution_result"]["reply"] == "declined"
    assert "crm_create_quote" not in w.names()
    assert "crm_submit_delivery_order" not in w.names()


@pytest.mark.asyncio
async def test_approval_service_unavailable_defers_and_keeps_aid():
    w = _ApprovalWorld(get_raises=True)
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(run_id="run-b5"))
    assert res["execution_result"]["status"] == "deferred"
    assert "unavailable" in res["execution_result"]["summary"]
    assert nodes._lookup_stored_approval_id("run-b5", "p1-mail") == "appr-1"


@pytest.mark.asyncio
async def test_restart_while_pending_still_rep_poll_file_backed():
    """Worker restart: memory cleared, durable file still yields the stored aid."""
    w = _ApprovalWorld(approval_status="pending")
    nodes.set_world(w)
    await nodes.execute_node(_p1_state(run_id="run-b6"))
    assert nodes._lookup_stored_approval_id("run-b6", "p1-mail") == "appr-1"

    # Simulate restart: drop in-memory map; file on disk must still resolve.
    nodes._APPROVAL_IDS.clear()
    assert nodes._lookup_stored_approval_id("run-b6", "p1-mail") == "appr-1"

    w.approval_status = "approved"
    res = await nodes.execute_node(
        _p1_state(run_id="run-b6", resume_approval=True, approval_id="")
    )
    assert res["execution_result"]["status"] == "accepted"
    assert w.names().count("teamchat_request_approval") == 1


@pytest.mark.asyncio
async def test_subject_is_lead_id_and_logs_requested(capsys):
    w = _ApprovalWorld(approval_status="pending")
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(run_id="run-subj"))
    assert res["execution_result"]["status"] == "deferred"
    req_call = next(c[1] for c in w.calls if c[0] == "teamchat_request_approval")
    assert req_call["subject"] == "p1"
    out = capsys.readouterr().out
    assert "[relay] APPROVAL REQUESTED aid=appr-1 event_id=p1-mail" in out


@pytest.mark.asyncio
async def test_no_approval_poll_when_request_returns_error_no_aid(capsys):
    class _ErrWorld(_ApprovalWorld):
        async def teamchat_request_approval(self, **kw):
            self.calls.append(("teamchat_request_approval", kw))
            return {"ok": True, "data": {"status": "error", "response": {"error": "channel_unknown"}}}

    w = _ErrWorld()
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(run_id="run-err"))
    assert res["execution_result"]["status"] == "deferred"
    assert res["execution_result"]["approval_id"] == ""
    assert "teamchat_get_approval" not in w.names()
    assert nodes._lookup_stored_approval_id("run-err", "p1-mail") == ""
    out = capsys.readouterr().out
    assert "[relay] APPROVAL POLL" not in out
    assert "[relay] APPROVAL REQUEST FAILED" in out
    assert "channel_unknown" in res["execution_result"]["summary"]


@pytest.mark.asyncio
async def test_reprocess_without_resume_flag_still_repolls_stored_aid(capsys):
    """Even if caller omits resume_approval/approval_id, stored aid is re-polled and not re-requested."""
    w = _ApprovalWorld(approval_status="pending")
    nodes.set_world(w)
    res1 = await nodes.execute_node(_p1_state(run_id="run-noflag"))
    assert res1["execution_result"]["status"] == "deferred"
    assert nodes._lookup_stored_approval_id("run-noflag", "p1-mail") == "appr-1"

    w.approval_status = "approved"
    res2 = await nodes.execute_node(_p1_state(run_id="run-noflag", approval_id=""))
    assert res2["execution_result"]["status"] == "accepted"
    assert res2["approval_id"] == "appr-1"
    names = w.names()
    assert names.count("teamchat_request_approval") == 1
    assert "calendar_book_call" in names
    assert "crm_create_quote" in names
    assert "crm_submit_delivery_order" in names
    out = capsys.readouterr().out
    assert "[relay] APPROVAL REQUESTED aid=appr-1 event_id=p1-mail" in out
    assert "[relay] APPROVAL POLL aid=appr-1" in out


@pytest.mark.asyncio
async def test_stored_aid_never_rerequested_on_expired(capsys):
    """Requirement 3: re-process path must NOT re-request if stored aid exists."""
    w = _ApprovalWorld(approval_status="pending")
    nodes.set_world(w)
    await nodes.execute_node(_p1_state(run_id="run-exp"))
    w.approval_status = "expired"
    res = await nodes.execute_node(_p1_state(run_id="run-exp", resume_approval=True, approval_id=""))
    assert res["execution_result"]["status"] == "deferred"
    assert w.names().count("teamchat_request_approval") == 1
    assert nodes._lookup_stored_approval_id("run-exp", "p1-mail") == "appr-1"


@pytest.mark.asyncio
async def test_channel_unknown_falls_back_and_caches_channel(capsys):
    seen_errors: dict[str, dict] = {}

    class _FallbackWorld(_ApprovalWorld):
        async def teamchat_request_approval(self, **kw):
            self.calls.append(("teamchat_request_approval", kw))
            ikey = kw["idempotency_key"]
            if ikey in seen_errors:
                return seen_errors[ikey]
            if kw.get("channel") != "approvals":
                err = {"ok": True, "data": {"status": "error", "response": {"error": "channel_unknown"}}}
                seen_errors[ikey] = err
                return err
            return {"ok": True, "data": {"status": "ok", "response": {"approval_id": "appr-fb-1"}}}

    w = _FallbackWorld(approval_status="approved")
    nodes.set_world(w)
    res = await nodes.execute_node(_p1_state(run_id="run-fb"))
    assert res["execution_result"]["status"] == "accepted"
    assert res["approval_id"] == "appr-fb-1"
    assert nodes._resolve_teamchat_channel("p_owner_slack", {}) == "approvals"
    assert "[relay] APPROVAL CHANNEL resolved=approvals" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_verify_channel_send_passes_channel_id_and_matches_content_id():
    seen: list[dict] = []

    class _InboxWorld:
        async def world_channel_send(self, **kw):
            return {"ok": True, "data": {"status": "ok", "response": {"status": "sent", "content_id": "ch-p1-0001"}}}

        async def world_channel_inbox(self, **kw):
            seen.append(kw)
            return {"ok": True, "data": {"response": {"messages": [{"id": "ch-p1-0001"}]}}}

    payload = {
        "channel_id": "p3_sec_email",
        "to": "p3_sec",
        "payload": {"body": "We do not offer air-gapped on-prem."},
        "idempotency_key": "k-1",
    }
    res, ok = await nodes._verified_channel_send(_InboxWorld(), payload)
    assert ok is True
    assert seen == [{"channel_id": "p3_sec_email"}]
