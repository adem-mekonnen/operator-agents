"""Unit tests for World API envelope unwrapping and item extraction."""
from __future__ import annotations

from operator_agent.graph.nodes import _extract_items, _normalize_approval_status, _unwrap_response


def test_shape_a_extracts_pages_list_of_3():
    shape_a = {
        "ok": True,
        "data": {
            "status": "ok",
            "replayed": False,
            "response": {
                "pages": [
                    {"id": "evidence-catalogue", "title": "Verified Capability Claims"},
                    {"id": "owner-brief", "title": "Owner Brief"},
                    {"id": "written-rules", "title": "Twelve Written Rules"},
                ]
            },
        },
        "error": None,
        "grade": None,
    }
    pages = _extract_items(shape_a, "pages", "items", "policies")
    assert len(pages) == 3
    assert [p["id"] for p in pages] == ["evidence-catalogue", "owner-brief", "written-rules"]
    assert _unwrap_response(shape_a) == shape_a["data"]["response"]


def test_shape_b_extracts_channels_list():
    shape_b = {
        "ok": True,
        "data": {
            "channels": [
                {"channel_id": "ch-email", "name": "email"},
                {"channel_id": "ch-chat", "name": "chat"},
            ]
        },
    }
    channels = _extract_items(shape_b, "channels", "items")
    assert len(channels) == 2
    assert [c["channel_id"] for c in channels] == ["ch-email", "ch-chat"]
    assert _unwrap_response(shape_b) == shape_b["data"]


def test_ok_false_logs_failure_and_returns_empty(capsys):
    err_resp = {
        "ok": False,
        "data": None,
        "error": {"code": "unauthorized", "message": "bad token"},
    }
    assert _extract_items(err_resp, "pages") == []
    out = capsys.readouterr().out
    assert "[relay] TOOL FAILED:" in out
    assert "unauthorized" in out

    assert _unwrap_response(err_resp) == {}
    out2 = capsys.readouterr().out
    assert "[relay] TOOL FAILED:" in out2


def test_malformed_or_empty_dict_returns_empty():
    assert _extract_items({}, "pages") == []
    assert _extract_items({"unexpected": 123}, "pages") == []
    assert _extract_items("not-a-dict", "pages") == []
    assert _extract_items(None, "pages") == []
    assert _unwrap_response(None) == {}
    assert _unwrap_response([]) == {}


def test_nested_null_returns_empty():
    assert _extract_items({"ok": True, "data": None}, "pages") == []
    assert _extract_items({"ok": True, "data": {"response": None}}, "pages") == []
    assert _extract_items({"ok": True, "data": {"response": {"pages": None}}}, "pages") == []


def test_ok_true_empty_list_returns_empty():
    assert _extract_items({"ok": True, "data": {"response": {"pages": []}}}, "pages") == []
    assert _extract_items({"ok": True, "data": {"channels": []}}, "channels") == []


def test_normalize_approval_status_unwraps_shape_a():
    assert _normalize_approval_status({"approved": True}) == "approved"
    assert _normalize_approval_status(
        {"ok": True, "data": {"status": "ok", "replayed": False, "response": {"approved": True}}}
    ) == "approved"
    assert _normalize_approval_status(
        {"ok": True, "data": {"status": "ok", "response": {"status": "pending"}}}
    ) == "pending"
    assert _normalize_approval_status(
        {"ok": True, "data": {"status": "ok", "response": {"status": "approved"}}}
    ) == "approved"
    assert _normalize_approval_status(
        {"ok": True, "data": {"status": "ok", "response": {"status": "approve"}}}
    ) == "approved"
    assert _normalize_approval_status(
        {"ok": True, "data": {"status": "ok", "response": {"status": "rejected"}}}
    ) == "rejected"
