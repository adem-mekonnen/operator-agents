"""Tests for exactly-once duplicate event deduplication and deferred re-processing."""
from __future__ import annotations

import pytest

import operator_agent.endpoint.relay_worker_graph as rw


@pytest.mark.asyncio
async def test_duplicate_deliver_skips_graph_and_survives_restart(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "ledger.db"
    monkeypatch.setattr(rw, "_LEDGER_DB_PATH", db_path)
    monkeypatch.setattr(rw, "_WORLD_MCP_URL", "https://example.com/mcp")
    monkeypatch.setattr(rw, "_WORLD_OPERATOR_TOKEN", "tok-test")
    rw._PROCESSED_EVENTS.clear()

    calls = 0

    async def fake_run(item, world, registry, *, run_id="", products=None):
        nonlocal calls
        calls += 1
        return {
            "event_id": item["args"]["event_id"],
            "status": "handled",
            "action": "teamchat_post",
            "summary": "first run",
        }

    monkeypatch.setattr(rw, "run_graph_for_deliver", fake_run)
    item = {"args": {"event_id": "ev-dup-1", "kind": "tick", "payload": {"day": 5}}}

    r1 = await rw._process_deliver(item)
    assert r1["status"] == "handled"
    assert calls == 1

    # Duplicate delivery in same process -> no second call
    r2 = await rw._process_deliver(item)
    assert r2["status"] == "handled"
    assert r2["summary"] == "first run"
    assert calls == 1
    assert "duplicate event, returning cached result" in capsys.readouterr().out

    # Simulated worker restart (clear in-memory dict) -> still loaded from SQLite ledger
    rw._PROCESSED_EVENTS.clear()
    r3 = await rw._process_deliver(item)
    assert r3["status"] == "handled"
    assert r3["summary"] == "first run"
    assert calls == 1


@pytest.mark.asyncio
async def test_deferred_event_reprocessed_on_later_delivery(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "ledger_defer.db"
    monkeypatch.setattr(rw, "_LEDGER_DB_PATH", db_path)
    monkeypatch.setattr(rw, "_WORLD_MCP_URL", "https://example.com/mcp")
    monkeypatch.setattr(rw, "_WORLD_OPERATOR_TOKEN", "tok-test")
    rw._PROCESSED_EVENTS.clear()

    statuses = ["deferred", "accepted"]
    calls = 0

    async def fake_run(item, world, registry, *, run_id="", products=None):
        nonlocal calls
        st = statuses[calls]
        calls += 1
        return {
            "event_id": item["args"]["event_id"],
            "status": st,
            "action": "p1_book_and_quote",
            "summary": f"attempt {calls}",
        }

    monkeypatch.setattr(rw, "run_graph_for_deliver", fake_run)
    r1 = await rw._process_deliver({"args": {"event_id": "p1-mail", "kind": "mail.received", "virtual_now": "2026-12-23T09:00:00Z"}})
    assert r1["status"] == "deferred" and calls == 1

    # Second delivery at later virtual_now re-processes because previous status was deferred
    r2 = await rw._process_deliver({"args": {"event_id": "p1-mail", "kind": "mail.received", "virtual_now": "2026-12-24T01:00:00Z"}})
    assert r2["status"] == "accepted" and calls == 2
    assert "re-processing non-terminal event" in capsys.readouterr().out

    # Third delivery is now terminal -> cached
    r3 = await rw._process_deliver({"args": {"event_id": "p1-mail", "kind": "mail.received", "virtual_now": "2026-12-24T05:00:00Z"}})
    assert r3["status"] == "accepted" and calls == 2
    assert "duplicate event, returning cached result" in capsys.readouterr().out
