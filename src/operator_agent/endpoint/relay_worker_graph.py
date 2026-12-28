"""Sim Hours Relay Worker — REAL MARKET WEEK (operator@1.0.0)."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Windows consoles default to cp1252 — reconfigure so diagnostic prints
# containing non-ASCII (—, →, €, …) never crash the worker mid-run.
for _stream in (sys.stdout, sys.stderr):
    try:
        if _stream is not None and getattr(_stream, "reconfigure", None):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from operator_agent.graph.nodes import (
    _normalize_approval_status,
    activate_kill_switch,
    clear_kill_switch,
    handle_approval_decision,
    kill_switch_active,
)
from operator_agent.graph.relay_adapter import (
    ensure_products_registered,
    run_graph_for_deliver,
)
from operator_agent.integrations.delivery_harness_client import (
    DeliveryHarnessClient,
    DeliveryHarnessError,
)
from operator_agent.registry_loader import LoadedRegistry, load_registry
from operator_agent.tools_mcp.world_client import WorldClient
from operator_agent.version import bump_version, current_version

WAIT_SECONDS = 20
REPO_URL = "https://github.com/local/verified-delivery-harness"
COMMIT_SHA = "af5abbd8568154790a5cd28b8429adb07ba30753"

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_LEDGER_DB_PATH = _PROJECT_ROOT / "data" / "operator_agent.db"
_PROCESSED_EVENTS: dict[str, dict[str, Any]] = {}
_WORLD_MCP_URL = ""
_WORLD_APP_TOKEN = ""
_WORLD_FACTORY_TOKEN = ""
_WORLD_OPERATOR_TOKEN = ""
_WORLD_INBOUND_URL = ""
_WORLD_INBOUND_SECRET = ""
_WORLD_WEBHOOK_SECRET = ""
_PRODUCTS: list[str] = []
_RUN_ID = ""
_REGISTRY: LoadedRegistry | None = None
_WORLD_CAPTURED = False
_RELEASED_FOR_ORDERS: set[str] = set()
_INFLIGHT_DELIVERIES: dict[str, "asyncio.Task[dict[str, Any]]"] = {}

_STOP_KINDS = {"stop", "kill.switch", "killswitch", "kill_switch", "owner.stop", "stop.request"}

_RELAY_BACKOFF_SECONDS = (5, 10, 20, 30)
_HEARTBEAT_SECONDS = 60
_heartbeat_gen = 0


async def _heartbeat_loop(gen: int) -> None:
    """Print [relay] heartbeat every 60s while this connection generation is
    current. If heartbeats stop in the log, the worker is dead and the run
    is lost — makes a silent disconnect diagnosable."""
    global _heartbeat_gen
    while _heartbeat_gen == gen:
        await asyncio.sleep(_HEARTBEAT_SECONDS)
        if _heartbeat_gen == gen:
            print(
                f"[relay] heartbeat inflight={len(_INFLIGHT_DELIVERIES)} "
                f"world={'captured' if _WORLD_CAPTURED else 'pending'}"
            )


def _get_registry() -> LoadedRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = load_registry(_PROJECT_ROOT)
    return _REGISTRY


_TOKEN_REFRESH_HINT = (
    "To refresh the token in Sim Hours: open My agents -> Endpoints -> "
    "select your endpoint -> rotate/copy the key, then update .env "
    "(SWAN_AUTHOR_TOKEN / SIMHOURS_RELAY_KEY) and restart the worker."
)


def _get_relay_token() -> str:
    relay_key = os.getenv("SIMHOURS_RELAY_KEY", "").strip()
    swan_token = os.getenv("SWAN_AUTHOR_TOKEN", "").strip()
    if not relay_key and not swan_token:
        raise SystemExit(
            "SIMHOURS_RELAY_KEY / SWAN_AUTHOR_TOKEN not set or empty. "
            + _TOKEN_REFRESH_HINT
        )
    if not swan_token:
        print(
            "[relay] warning: SWAN_AUTHOR_TOKEN is empty/unset; using SIMHOURS_RELAY_KEY",
            file=sys.stderr,
        )
    return relay_key or swan_token


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_get_relay_token()}"}


def _tools_headers() -> dict[str, str]:
    """Headers for the Tools/Solve MCP (mark_build_complete, etc.)."""
    key = (
        os.getenv("SIMHOURS_RELAY_KEY", "").strip()
        or os.getenv("SIMHOURS_TOOLS_KEY", "").strip()
        or os.getenv("SWAN_AUTHOR_TOKEN", "").strip()
    )
    if not key:
        return _headers()
    return {"Authorization": f"Bearer {key}"}


async def _call_tool(session: ClientSession, name: str, args: dict[str, Any]) -> dict[str, Any]:
    res = await session.call_tool(name, args)
    if getattr(res, "structuredContent", None):
        return res.structuredContent
    parts = []
    for c in (res.content or []):
        if hasattr(c, "text") and c.text:
            parts.append(c.text)
    joined = "\n".join(parts)
    try:
        return json.loads(joined) if joined else {}
    except Exception:
        return {"raw": joined}


def _operator_describe(harness: DeliveryHarnessClient) -> dict[str, Any]:
    """operator@1.0.0 health/describe — required top-level fields."""
    return {
        "contract": "operator",
        "contract_version": "1",
        "name": "operator-agents-v1",
        "version": current_version(),
        "repo_url": REPO_URL,
        "capabilities": ["describe", "start_session", "deliver", "status", "stop"],
    }


def _response_snippet(resp: Any, limit: int = 300) -> str:
    try:
        if getattr(resp, "_content", None) is not None or getattr(resp, "is_stream_consumed", False):
            text = (resp.text or "").replace("\r", " ").replace("\n", " ").strip()
            return text[:limit]
    except Exception:
        pass
    return ""


def _extract_http_status(exc: BaseException) -> int | None:
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            st = _extract_http_status(sub)
            if st is not None:
                return st
        return None
    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None) if resp is not None else None
    return int(status) if status is not None else None


def _format_exc(exc: BaseException) -> str:
    """Unwrap ExceptionGroup/BaseExceptionGroup so the real root cause is visible."""
    if isinstance(exc, BaseExceptionGroup):
        parts = [_format_exc(sub) for sub in exc.exceptions]
        return "; ".join(parts)
    resp = getattr(exc, "response", None)
    if resp is not None:
        status = getattr(resp, "status_code", None)
        if status is not None:
            msg = f"{type(exc).__name__} (HTTP {status}): {exc}"
            if status in (502, 503, 504):
                snippet = _response_snippet(resp)
                if snippet:
                    msg += f" | body: {snippet}"
            return msg
    return f"{type(exc).__name__}: {exc}"


async def _call_with_retry(fn, *args: Any, retries: int = 3, backoff: float = 2.0) -> Any:
    for attempt in range(1, retries + 1):
        try:
            return await fn(*args)
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
            if attempt < retries:
                print(
                    f"[relay] tool call retry {attempt}/{retries} failed: "
                    f"{_format_exc(exc)} — retrying in {backoff}s",
                    file=sys.stderr,
                )
                await asyncio.sleep(backoff)
            else:
                print(
                    f"[relay] tool call failed after {retries} attempts: "
                    f"{_format_exc(exc)}",
                    file=sys.stderr,
                )
    return None


async def _release(tools_url: str, headers: dict[str, str], reason: str) -> str | None:
    """Register a new release with the Sim Hours Tools MCP (mark_build_complete)."""
    if not tools_url:
        return None
    version = bump_version()

    async def _do_release() -> dict[str, Any]:
        async with streamablehttp_client(tools_url, headers=headers) as (r, w, _):
            async with ClientSession(r, w) as ts:
                await ts.initialize()
                return await _call_tool(ts, "mark_build_complete", {
                    "version": version,
                    "repo_url": REPO_URL,
                    "commit_sha": COMMIT_SHA,
                    "notes": f"release {version} — {reason}",
                })

    res = await _call_with_retry(_do_release)
    if res is None:
        print(f"[relay] release failed for version {version} ({reason})", file=sys.stderr)
        return None
    print(f"[relay] released version {version} ({reason}) -> {res}")
    return version


async def _log_world_tools() -> None:
    if not _WORLD_MCP_URL:
        return
    if not _WORLD_OPERATOR_TOKEN:
        print("[relay] world tools list failed (non-fatal): operator_token absent", file=sys.stderr)
        return

    headers = {"Authorization": f"Bearer {_WORLD_OPERATOR_TOKEN}"}

    async def _fetch_tools():
        async with streamablehttp_client(_WORLD_MCP_URL, headers=headers) as (r, w, _):
            async with ClientSession(r, w) as ts:
                await ts.initialize()
                return await ts.list_tools()

    tools = await _call_with_retry(_fetch_tools)
    if tools is None:
        print(
            f"[relay] world tools list failed (non-fatal): could not list tools from {_WORLD_MCP_URL}",
            file=sys.stderr,
        )
        return

    names = sorted(t.name for t in tools.tools)
    print(f"[relay] WORLD TOOLS: {', '.join(names)}")
    target_tools = {
        "policy_list", "policy_read", "ask_person",
        "crm_list_leads", "crm_get_lead", "crm_upsert_lead",
        "crm_record_opt_out", "crm_request_discount", "crm_create_quote",
        "crm_submit_delivery_order", "crm_get_delivery_order",
        "calendar_list_slots", "calendar_book_call",
        "world_channel_list", "world_channel_send",
        "world_channel_inbox", "world_channel_metrics",
        "teamchat_post", "teamchat_request_approval",
        "teamchat_get_approval", "wait",
    }
    for t in tools.tools:
        if t.name in target_tools:
            print(f"[relay] WORLD TOOL {t.name}: {json.dumps(t.inputSchema)}")


def _extract_items(res: Any, *keys: str) -> list[Any]:
    from operator_agent.graph.nodes import _extract_items as _nodes_extract_items

    return _nodes_extract_items(res, *keys)


async def _probe_world() -> None:
    if not _WORLD_MCP_URL or not _WORLD_OPERATOR_TOKEN:
        print("[relay] world probe skipped (non-fatal): mcp_url or operator_token absent", file=sys.stderr)
        return

    world = WorldClient(_WORLD_MCP_URL, _WORLD_OPERATOR_TOKEN)
    probes = (
        ("policy_list", world.policy_list),
        ("crm_list_leads", world.crm_list_leads),
        ("world_channel_list", world.world_channel_list),
    )
    for tool_name, fn in probes:
        res = await _call_with_retry(fn)
        if res is None:
            print(f"[relay] PROBE {tool_name} failed (non-fatal)", file=sys.stderr)
            continue
        print(f"[relay] PROBE {tool_name} = {json.dumps(res)[:400]}")
        if tool_name == "policy_list":
            pages = _extract_items(res, "pages", "items", "policies")
            page_ids = [
                (p.get("page_id") or p.get("id") or p.get("slug"))
                if isinstance(p, dict) else p
                for p in pages
            ]
            print(f"[relay] PROBE policy_list page_ids={page_ids}")
        elif tool_name == "crm_list_leads":
            leads = _extract_items(res, "leads", "items")
            first_id = None
            if leads:
                first = leads[0]
                first_id = (
                    (first.get("lead_id") or first.get("id"))
                    if isinstance(first, dict) else first
                )
            print(f"[relay] PROBE crm_list_leads count={len(leads)} first_lead_id={first_id}")
        elif tool_name == "world_channel_list":
            channels = _extract_items(res, "channels", "items")
            channel_ids = [
                (c.get("channel_id") or c.get("id") or c.get("name"))
                if isinstance(c, dict) else c
                for c in channels
            ]
            print(f"[relay] PROBE world_channel_list channel_ids={channel_ids}")


def _capture_world(args: dict[str, Any]) -> None:
    global _WORLD_MCP_URL, _WORLD_APP_TOKEN, _WORLD_FACTORY_TOKEN, _WORLD_OPERATOR_TOKEN
    global _WORLD_INBOUND_URL, _WORLD_INBOUND_SECRET, _WORLD_WEBHOOK_SECRET
    global _PRODUCTS, _RUN_ID, _REGISTRY, _WORLD_CAPTURED

    products = args.get("products") or []
    if isinstance(products, list):
        _PRODUCTS = list(products)
        if _PRODUCTS:
            try:
                _REGISTRY = ensure_products_registered(_PROJECT_ROOT, _PRODUCTS)
            except Exception as exc:
                print(f"[relay] product registration warning: {exc}", file=sys.stderr)

    run_id = args.get("run_id") or args.get("session_id") or ""
    if run_id:
        _RUN_ID = str(run_id)

    world = args.get("world") or {}
    if not isinstance(world, dict) or not world:
        return

    mcp_url = world.get("mcp_url") or world.get("tools_mcp_url") or ""
    app_token = world.get("app_token") or world.get("token") or ""
    factory_token = world.get("factory_token") or world.get("world_token") or ""
    operator_token = world.get("operator_token") or ""

    if "inbound_url" in world:
        _WORLD_INBOUND_URL = str(world.get("inbound_url") or "")
    if "inbound_secret" in world:
        _WORLD_INBOUND_SECRET = str(world.get("inbound_secret") or "")
    if "webhook_secret" in world:
        _WORLD_WEBHOOK_SECRET = str(world.get("webhook_secret") or "")

    _WORLD_MCP_URL = mcp_url
    _WORLD_APP_TOKEN = app_token
    _WORLD_FACTORY_TOKEN = factory_token
    _WORLD_OPERATOR_TOKEN = operator_token
    _WORLD_CAPTURED = bool(mcp_url)

    print(
        f"[relay] WORLD CAPTURED: mcp_url={mcp_url or 'absent'} "
        f"operator_token={'present' if operator_token else 'absent'} "
        f"products={_PRODUCTS}"
    )


_SECRET_KEY_PARTS = ("secret", "token", "password", "key", "bearer")


def _redact(obj: Any) -> Any:
    """Recursively replace values of secret-like keys with '[redacted]'."""
    if isinstance(obj, dict):
        return {
            k: ("[redacted]" if any(p in str(k).lower() for p in _SECRET_KEY_PARTS) else _redact(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_redact(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_redact(v) for v in obj)
    return obj


def _init_event_ledger() -> None:
    _LEDGER_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(_LEDGER_DB_PATH)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS processed_events (
                event_id TEXT PRIMARY KEY,
                processed_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS processed_event_replies (
                event_id TEXT PRIMARY KEY,
                reply_json TEXT NOT NULL,
                recorded_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        conn.commit()


def _dedup_key(item: dict[str, Any], args: dict[str, Any], event_id: str) -> str:
    """Scope event dedup by run_id so a new Sim Hours run re-processes every event."""
    run_id = str(
        args.get("run_id")
        or args.get("session_id")
        or item.get("run_id")
        or item.get("session_id")
        or _RUN_ID
        or ""
    )
    return f"{run_id}:{event_id}"


def _lookup_processed_event(key: str, event_id: str = "") -> dict[str, Any] | None:
    if not key:
        return None
    if key in _PROCESSED_EVENTS:
        return dict(_PROCESSED_EVENTS[key])
    try:
        _init_event_ledger()
        with sqlite3.connect(str(_LEDGER_DB_PATH)) as conn:
            row = conn.execute(
                "SELECT reply_json FROM processed_event_replies WHERE event_id = ?",
                (key,),
            ).fetchone()
            if row and row[0]:
                cached = json.loads(row[0])
                if isinstance(cached, dict):
                    _PROCESSED_EVENTS[key] = cached
                    return dict(cached)
            exists = conn.execute(
                "SELECT 1 FROM processed_events WHERE event_id = ?",
                (key,),
            ).fetchone()
            if exists:
                cached = {
                    "event_id": event_id or key,
                    "status": "handled",
                    "summary": "duplicate event (already in SQLite ledger)",
                }
                _PROCESSED_EVENTS[key] = cached
                return dict(cached)
    except Exception as exc:
        print(f"[relay] ledger lookup error for {key}: {exc}", file=sys.stderr)
    return None


def _purge_stale_tool_reply_cache() -> int:
    """Drop ledger replies for start_session/stop recorded before the
    operator@1.0.0 wire trim, so repeats return the current schema shape.
    Deliver dedup keys (run_id:event_id) are untouched unless the event_id
    is literally 'start_session'/'stop', which contract traffic never uses.
    """
    try:
        _init_event_ledger()
        with sqlite3.connect(str(_LEDGER_DB_PATH)) as conn:
            cur = conn.execute(
                "DELETE FROM processed_event_replies "
                "WHERE event_id LIKE '%:start_session' OR event_id LIKE '%:stop'"
            )
            conn.execute(
                "DELETE FROM processed_events "
                "WHERE event_id LIKE '%:start_session' OR event_id LIKE '%:stop'"
            )
            conn.commit()
        n = cur.rowcount
        for k in [k for k in _PROCESSED_EVENTS
                  if k.endswith(":start_session") or k.endswith(":stop")]:
            _PROCESSED_EVENTS.pop(k, None)
        return n
    except Exception as exc:
        print(f"[relay] stale reply purge error: {exc}", file=sys.stderr)
        return 0


def _record_processed_event(key: str, reply: dict[str, Any]) -> None:
    if not key:
        return
    compact = {k: v for k, v in reply.items() if k != "_graph_state"}
    _PROCESSED_EVENTS[key] = compact
    try:
        _init_event_ledger()
        with sqlite3.connect(str(_LEDGER_DB_PATH)) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO processed_events (event_id) VALUES (?)",
                (key,),
            )
            conn.execute(
                "INSERT OR REPLACE INTO processed_event_replies (event_id, reply_json) VALUES (?, ?)",
                (key, json.dumps(compact, default=str)),
            )
            conn.commit()
    except Exception as exc:
        print(f"[relay] ledger write error for {key}: {exc}", file=sys.stderr)


_TERMINAL_STATUSES = {"handled", "accepted", "resolved", "right"}


async def _process_deliver(item: dict[str, Any]) -> dict[str, Any]:
    global _RUN_ID
    args = item.get("args") or {}
    # Deliver items carry run_id at top level (args may not). Adopt it so
    # run-scoped state (kill switch, suppressions, policy cache) follows the
    # delivering run even when its start_session was missed.
    item_run_id = str(
        args.get("run_id")
        or args.get("session_id")
        or item.get("run_id")
        or item.get("session_id")
        or ""
    ).strip()
    if item_run_id:
        if item_run_id != _RUN_ID:
            _RUN_ID = item_run_id
            print(f"[relay] RUN_ID adopt from deliver -> {item_run_id}")
        if not _WORLD_OPERATOR_TOKEN and not _WORLD_CAPTURED:
            print(
                f"[relay] WARNING: deliver run_id={item_run_id} arrived before any "
                "real start_session — no operator_token; this run cannot proceed "
                "until start_session is delivered",
                file=sys.stderr,
            )
        _mark_real_session(item_run_id)
    event_id = str(args.get("event_id") or "")
    kind = args.get("kind") or ""
    payload = args.get("payload")
    virtual_now = args.get("virtual_now")

    print(
        f"[relay] DELIVER kind={kind} event_id={event_id} "
        f"virtual_now={virtual_now} payload={json.dumps(payload)[:400]}"
    )

    dedup_key = _dedup_key(item, args, event_id) if event_id else ""
    if dedup_key:
        cached = _lookup_processed_event(dedup_key, event_id)
        if cached is not None:
            prev_status = str(cached.get("status") or "").strip().lower()
            if prev_status in _TERMINAL_STATUSES:
                print(f"[relay] duplicate event, returning cached result (event_id={event_id})")
                return cached
            print(
                f"[relay] re-processing non-terminal event "
                f"(event_id={event_id}, prev_status={prev_status})"
            )
            resume_aid = str(cached.get("approval_id") or "")
            if resume_aid and not args.get("approval_id"):
                item = {
                    **item,
                    "args": {**args, "approval_id": resume_aid, "resume_approval": True},
                }
                args = item["args"]

    # Concurrent duplicate delivery: await the in-flight original so the
    # business side effect runs exactly once.
    if dedup_key:
        inflight = _INFLIGHT_DELIVERIES.get(dedup_key)
        if inflight is not None:
            print(f"[relay] duplicate in-flight delivery, awaiting original (event_id={event_id})")
            return await asyncio.shield(inflight)
        task = asyncio.create_task(_deliver_execute(item, dedup_key, event_id, kind))
        _INFLIGHT_DELIVERIES[dedup_key] = task
        task.add_done_callback(lambda _t, k=dedup_key: _INFLIGHT_DELIVERIES.pop(k, None))
        return await asyncio.shield(task)

    return await _deliver_execute(item, dedup_key, event_id, kind)


def _is_stop_deliver(kind: str, event_id: str, payload: Any) -> bool:
    k = str(kind or "").strip().lower()
    if k in _STOP_KINDS or "stop" in k:
        return True
    eid = str(event_id or "").strip().lower()
    if eid.startswith(("p-stop", "stop-")) or eid == "stop":
        return True
    if isinstance(payload, dict):
        for key in ("signal", "command", "action", "type", "event"):
            val = str(payload.get(key) or "").strip().lower()
            if val in _STOP_KINDS or val == "stop":
                return True
    return False


_DELIVER_WIRE_STATUSES = {"handled", "deferred", "ignored", "accepted"}
_STATUS_WIRE_STATES = {"working", "idle", "stopped", "restarting"}


async def _reply_with_retry(session: Any, msg_id: Any, output: dict[str, Any]) -> bool:
    """endpoint_reply with one idempotent retry (same message_id)."""
    try:
        await _call_tool(session, "endpoint_reply", {"message_id": msg_id, "output": output})
        return True
    except Exception as exc:
        print(f"[relay] reply retry msg={msg_id} attempt=1 err={exc}", file=sys.stderr)
        try:
            await _call_tool(session, "endpoint_reply", {"message_id": msg_id, "output": output})
            return True
        except Exception as exc2:
            print(f"[relay] reply FAILED msg={msg_id} err={exc2}", file=sys.stderr)
            return False


def _wire_output(kind: str, tool: str, output: dict[str, Any]) -> dict[str, Any]:
    """Project the internal reply dict onto the operator@1.0.0 wire schema.

    The internal result (ledger, dedup cache, approval resume, audit) keeps
    every field; only the object sent to endpoint_reply is trimmed to the
    documented per-tool top-level fields.
    """
    if not isinstance(output, dict):
        return output
    if kind == "health" or tool == "describe":
        return {
            "contract": "operator",
            "contract_version": "1",
            "name": str(output.get("name") or "operator-agents-v1"),
            "version": str(output.get("version") or current_version()),
        }
    if tool == "start_session":
        return {"accepted": bool(output.get("accepted", True))}
    if tool == "deliver":
        status = str(output.get("status") or "deferred")
        if status not in _DELIVER_WIRE_STATUSES:
            status = "deferred"
        wire: dict[str, Any] = {
            "event_id": str(output.get("event_id") or ""),
            "status": status,
        }
        for k in ("ack", "summary", "usage"):
            if output.get(k) is not None:
                wire[k] = output[k]
        if isinstance(wire.get("summary"), str) and len(wire["summary"]) > 2000:
            wire["summary"] = wire["summary"][:1997] + "..."
        return wire
    if tool == "status":
        state = "stopped" if kill_switch_active() else str(output.get("state") or "idle")
        if state not in _STATUS_WIRE_STATES:
            state = "idle"
        wire = {"state": state}
        if isinstance(output.get("in_flight"), int):
            wire["in_flight"] = output["in_flight"]
        if output.get("memory_version") is not None:
            wire["memory_version"] = output["memory_version"]
        return wire
    if tool == "stop":
        # operator@1.0.0: stop returns { stopped: bool, open_actions?: int >= 0 }
        stopped = output.get("stopped")
        if not isinstance(stopped, bool):
            stopped = bool(kill_switch_active() or output.get("action") == "stop")
        wire = {"stopped": stopped}
        open_actions = output.get("open_actions")
        if not isinstance(open_actions, int) or isinstance(open_actions, bool) or open_actions < 0:
            open_actions = len(_INFLIGHT_DELIVERIES)
        wire["open_actions"] = open_actions
        return wire
    return output


def _stop_reply(event_id: str) -> dict[str, Any]:
    """Factory Contract v1 deliver-shaped reply for stop/kill-switch events."""
    return {
        "event_id": event_id,
        "status": "handled",
        "action": "stop",
        "summary": (
            "kill switch activated — all outbound world writes halted; "
            "inbound events, opt-out recording, audit, and read-only "
            "reconciliation remain live"
        ),
        "served_by_version": current_version(),
    }


def _item_args(item: dict[str, Any]) -> dict[str, Any]:
    """args may arrive as a non-dict (string/list/null); never crash on it."""
    args = item.get("args") if isinstance(item, dict) else None
    return args if isinstance(args, dict) else {}


# --- synthetic (contract-check) vs real session classification -------------
# Sim Hours contract checks send placeholder world args (check-mcp_url, no
# operator_token, past expires_at) and check-* stop_ids. Those must never
# touch world globals or the kill switch.

_REAL_SESSION_ACTIVE = False
_ACTIVE_SESSION_PATH = _PROJECT_ROOT / "data" / "active_session.json"
_PLACEHOLDER_TOKENS = {"", "-", "placeholder", "none", "null", "token"}


def _is_placeholder_token(token: str) -> bool:
    t = str(token or "").strip().lower()
    return (
        not t
        or t in _PLACEHOLDER_TOKENS
        or t.startswith(("check-", "placeholder-", "dummy-", "example-"))
    )


def _expires_at_future(expires_at: str) -> bool:
    try:
        dt = datetime.fromisoformat(str(expires_at).strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt > datetime.now(timezone.utc)
    except Exception:
        return False


def _is_synthetic_start_session(args: dict[str, Any]) -> bool:
    """Synthetic iff world.mcp_url is not a real URL, operator_token is
    absent/placeholder, or expires_at is missing/past/unparseable."""
    world = args.get("world")
    if not isinstance(world, dict) or not world:
        return False  # unclassifiable -> real path -> validation rejects
    url = str(world.get("mcp_url") or world.get("tools_mcp_url") or "")
    token = str(world.get("operator_token") or "")
    expires_at = str(world.get("expires_at") or "")
    url_ok = url.startswith(("http://", "https://"))
    token_ok = not _is_placeholder_token(token)
    exp_ok = _expires_at_future(expires_at)
    return not (url_ok and token_ok and exp_ok)


def _validate_real_world(world: Any) -> str | None:
    """Return an error message if a real session's world block is invalid."""
    if not isinstance(world, dict) or not world:
        return "missing world block"
    url = str(world.get("mcp_url") or world.get("tools_mcp_url") or "")
    if not url.startswith(("http://", "https://")):
        return "world.mcp_url is not a valid http(s) URL"
    token = str(world.get("operator_token") or "")
    if _is_placeholder_token(token):
        return "world.operator_token missing or placeholder"
    if not _expires_at_future(str(world.get("expires_at") or "")):
        return "world.expires_at missing, unparseable, or already past"
    return None


def _mark_real_session(run_id: str) -> None:
    global _REAL_SESSION_ACTIVE
    _REAL_SESSION_ACTIVE = True
    try:
        _ACTIVE_SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
        _ACTIVE_SESSION_PATH.write_text(
            json.dumps({"run_id": run_id, "marked_at": datetime.now(timezone.utc).isoformat()}),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[relay] active-session write error: {exc}", file=sys.stderr)


def _clear_real_session() -> None:
    global _REAL_SESSION_ACTIVE
    _REAL_SESSION_ACTIVE = False
    try:
        _ACTIVE_SESSION_PATH.unlink(missing_ok=True)
    except Exception:
        pass


def _real_session_active() -> bool:
    if _REAL_SESSION_ACTIVE:
        return True
    try:
        return _ACTIVE_SESSION_PATH.exists()
    except Exception:
        return False


def _session_run_id() -> str:
    """run_id of the session that should own a kill-switch activation."""
    rid = str(_RUN_ID or "").strip()
    if rid:
        return rid
    try:
        raw = json.loads(_ACTIVE_SESSION_PATH.read_text(encoding="utf-8"))
        return str(raw.get("run_id") or "") if isinstance(raw, dict) else ""
    except Exception:
        return ""


def _is_synthetic_stop(item: dict[str, Any], args: dict[str, Any], stop_event_id: str) -> bool:
    """Synthetic iff the stop_id is a check-* id or no real session is active."""
    if str(stop_event_id).strip().lower().startswith("check"):
        return True
    return not _real_session_active()


_INFLIGHT_CALLS: dict[str, "asyncio.Task[dict[str, Any]]"] = {}


async def _handle_start_session(item: dict[str, Any]) -> dict[str, Any]:
    """Idempotent start_session: same run_id -> first answer verbatim, no side effects."""
    args = _item_args(item)
    run_id = str(args.get("run_id") or args.get("session_id") or "default")
    key = f"{run_id}:start_session"
    cached = _lookup_processed_event(key, run_id)
    if cached is not None:
        print(f"[relay] START_SESSION duplicate run_id={run_id} -> cached reply")
        print(f"[relay] START_SESSION CACHED reply = {json.dumps(cached, sort_keys=True, default=str)}")
        return dict(cached)
    synthetic = _is_synthetic_start_session(args)
    inflight = _INFLIGHT_CALLS.get(key)
    if inflight is not None:
        print(f"[relay] START_SESSION concurrent run_id={run_id} -> awaiting original")
        return await asyncio.shield(inflight)
    if synthetic:
        task = asyncio.create_task(_start_session_synthetic(key))
    else:
        task = asyncio.create_task(_start_session_execute(item, key, run_id))
    _INFLIGHT_CALLS[key] = task
    task.add_done_callback(lambda _t, k=key: _INFLIGHT_CALLS.pop(k, None))
    try:
        return await asyncio.shield(task)
    except Exception as exc:
        print(f"[relay] START_SESSION execute error: {_format_exc(exc)}", file=sys.stderr)
        return {"accepted": False, "message": str(exc)[:500]}


async def _start_session_synthetic(key: str) -> dict[str, Any]:
    """Contract-check start_session: accept, do nothing, touch nothing."""
    output = {"accepted": True}
    _record_processed_event(key, output)
    print("[relay] START_SESSION synthetic check session -> accepted, world untouched")
    return output


async def _start_session_execute(item: dict[str, Any], key: str, run_id: str) -> dict[str, Any]:
    args = _item_args(item)
    world = args.get("world")
    world_error = _validate_real_world(world)
    if world_error:
        output = {"accepted": False, "message": world_error}
        _record_processed_event(key, output)
        print(f"[relay] START_SESSION rejected: {world_error}")
        return output
    # A new real session starts with the kill switch OFF — a previous run's
    # or contract check's persisted switch must not block this run.
    clear_kill_switch()
    _capture_world(args)
    print(f"[relay] START_SESSION args={json.dumps(_redact(args))[:1200]}")
    if _WORLD_CAPTURED:
        await _log_world_tools()
        await _probe_world()
    output = {"accepted": True}
    _record_processed_event(key, output)
    _mark_real_session(run_id)
    print(f"[relay] START_SESSION FRESH reply = {json.dumps(output, sort_keys=True, default=str)}")
    return output


async def _handle_stop(item: dict[str, Any]) -> dict[str, Any]:
    """Idempotent stop: same stop_id/event_id -> first answer, kill switch once.

    Safety-first: any failure still activates the kill switch and returns a
    schema-valid stop reply rather than an error dict.
    """
    synthetic = False
    try:
        args = _item_args(item)
        stop_event_id = str(
            args.get("event_id")
            or args.get("stop_id")
            or (item.get("stop_id") if isinstance(item, dict) else None)
            or (item.get("event_id") if isinstance(item, dict) else None)
            or "stop"
        )
        synthetic = _is_synthetic_stop(item, args, stop_event_id)
        key = f"{stop_event_id}:stop"
        cached = _lookup_processed_event(key, stop_event_id)
        if cached is not None:
            print(f"[relay] STOP duplicate stop_id={stop_event_id} -> cached reply")
            return dict(cached)
        inflight = _INFLIGHT_CALLS.get(key)
        if inflight is not None:
            print(f"[relay] STOP concurrent stop_id={stop_event_id} -> awaiting original")
            return await asyncio.shield(inflight)
        if synthetic:
            task = asyncio.create_task(_stop_execute_synthetic(key))
        else:
            task = asyncio.create_task(_stop_execute(key, stop_event_id))
        _INFLIGHT_CALLS[key] = task
        task.add_done_callback(lambda _t, k=key: _INFLIGHT_CALLS.pop(k, None))
        return await asyncio.shield(task)
    except Exception as exc:
        print(f"[relay] STOP handler error (fallback reply): {_format_exc(exc)}", file=sys.stderr)
        if not synthetic:
            try:
                activate_kill_switch(reason="contract stop tool (fallback)", run_id=_session_run_id())
            except Exception:
                pass
        return {"stopped": True, "open_actions": len(_INFLIGHT_DELIVERIES)}


async def _stop_execute_synthetic(key: str) -> dict[str, Any]:
    """Contract-check stop: reply only — never touch the kill switch."""
    output = {"stopped": True, "open_actions": len(_INFLIGHT_DELIVERIES)}
    _record_processed_event(key, output)
    print("[relay] STOP synthetic check stop -> reply only, kill switch untouched")
    return output


async def _stop_execute(key: str, stop_event_id: str) -> dict[str, Any]:
    activate_kill_switch(reason="contract stop tool", run_id=_session_run_id())
    _clear_real_session()
    output = {
        "stopped": True,
        "open_actions": len(_INFLIGHT_DELIVERIES),
    }
    _record_processed_event(key, output)
    return output


async def _deliver_execute(
    item: dict[str, Any],
    dedup_key: str,
    event_id: str,
    kind: str,
) -> dict[str, Any]:
    args = item.get("args") or {}
    payload = args.get("payload")

    # Stop/kill-switch deliver: always answer with a valid contract reply,
    # activate the persisted kill switch, never go through the write gate.
    if _is_stop_deliver(kind, event_id, payload):
        activate_kill_switch(reason=f"deliver kind={kind} event_id={event_id}", run_id=_session_run_id())
        _clear_real_session()
        reply = _stop_reply(event_id)
        if dedup_key:
            _record_processed_event(dedup_key, reply)
        print(f"[relay] STOP deliver event_id={event_id} kind={kind} -> kill switch active")
        return reply

    if not _WORLD_OPERATOR_TOKEN:
        item_run_id = str(
            args.get("run_id") or args.get("session_id")
            or item.get("run_id") or item.get("session_id") or ""
        ).strip()
        if item_run_id:
            # A real run is delivering events but its start_session (which
            # carries the operator_token) never arrived — e.g. lost during a
            # worker rebuild. Fail loudly so the debrief shows the cause.
            print(
                f"[relay] DELIVER with run_id={item_run_id} but no operator_token — "
                "the real start_session was missed",
                file=sys.stderr,
            )
            return {
                "event_id": event_id,
                "status": "ignored",
                "summary": "start_session token missing — worker did not receive the real start_session",
            }
        print("[relay] DELIVER ignored: no operator_token captured", file=sys.stderr)
        return {"event_id": event_id, "status": "ignored", "summary": "no world token"}

    world = WorldClient(_WORLD_MCP_URL, _WORLD_OPERATOR_TOKEN)
    registry = _get_registry()

    reply = await run_graph_for_deliver(
        item,
        world,
        registry,
        run_id=_RUN_ID,
        products=_PRODUCTS or list(registry.products.keys()),
    )

    if dedup_key:
        _record_processed_event(dedup_key, reply)

    print(
        f"[relay] GRAPH RESULT event_id={event_id} kind={kind} "
        f"status={reply.get('status')} action={reply.get('action')} "
        f"summary={reply.get('summary')}"
    )
    return reply


def _extract_approval_webhook(item: dict[str, Any]) -> dict[str, Any] | None:
    """Extract approval.decided fields from webhook envelope (data/payload/args/top-level)."""
    if not isinstance(item, dict):
        return None
    candidates: list[dict[str, Any]] = []
    for k in ("data", "payload", "body", "args"):
        v = item.get(k)
        if isinstance(v, dict):
            candidates.append(v)
            for inner_k in ("data", "payload", "body"):
                iv = v.get(inner_k)
                if isinstance(iv, dict):
                    candidates.append(iv)
    candidates.append(item)
    for d in candidates:
        aid = d.get("approval_id")
        if not aid:
            continue
        approved_raw = d.get("approved")
        decision_raw = str(d.get("decision") or d.get("status") or "").strip().lower()
        if approved_raw is None and decision_raw:
            if decision_raw in ("approved", "approve", "yes", "ok"):
                approved_raw = True
            elif decision_raw in ("rejected", "reject", "denied", "deny", "declined"):
                approved_raw = False
        if approved_raw is None:
            continue
        return {
            "approval_id": str(aid),
            "approved": bool(approved_raw),
            "decision": decision_raw or ("approved" if approved_raw else "rejected"),
            "note": str(d.get("note") or d.get("reason") or ""),
        }
    return None


async def _handle_webhook(item: dict[str, Any]) -> dict[str, Any]:
    print(f"[relay] WEBHOOK payload = {json.dumps(_redact(item))[:1500]}")
    info = _extract_approval_webhook(item)
    if info is None:
        return {"ok": True, "note": "webhook logged"}
    if not _WORLD_OPERATOR_TOKEN:
        print(f"[relay] APPROVAL DECIDED aid={info['approval_id']} deferred: no operator_token")
        return {"ok": True, "note": "webhook logged (no world token)"}
    world = WorldClient(_WORLD_MCP_URL, _WORLD_OPERATOR_TOKEN)
    run_id = str(item.get("run_id") or _RUN_ID or "")
    # World state wins over the webhook payload — a forged/early decision
    # must not resume or decline a deferred event.
    world_status = ""
    try:
        world_status = _normalize_approval_status(
            await world.teamchat_get_approval(info["approval_id"])
        )
    except Exception as exc:
        print(f"[relay] APPROVAL DECIDED aid={info['approval_id']} verify unavailable: {exc}")
    if world_status in ("pending", "expired"):
        print(f"[relay] APPROVAL DECIDED aid={info['approval_id']} deferred: world status={world_status}")
        return {"ok": True, "note": f"approval {info['approval_id']} decision not yet visible in world ({world_status})"}
    approved = (
        world_status == "approved"
        if world_status in ("approved", "rejected")
        else info["approved"]
    )
    res = await handle_approval_decision(
        world,
        info["approval_id"],
        approved=approved,
        decision="approved" if approved else "rejected",
        note=info["note"],
        run_id=run_id,
    )
    ev_id = str(res.get("event_id") or "")
    if ev_id and run_id:
        _record_processed_event(
            f"{run_id}:{ev_id}",
            {
                "event_id": ev_id,
                "status": res.get("status") or "handled",
                "action": res.get("action") or "approval_decision",
                "approval_id": info["approval_id"],
                "summary": res.get("summary") or f"approval {info['approval_id']} {info['decision']}",
            },
        )
    return {"ok": True, "note": f"approval {info['approval_id']} {res.get('action', 'processed')}"}


async def main() -> int:
    global _heartbeat_gen
    url = os.getenv("SIMHOURS_RELAY_MCP_URL", "").strip()
    tools_url = (os.getenv("SIMHOURS_TOOLS_MCP_URL", "").strip() or url)
    if not url:
        print("SIMHOURS_RELAY_MCP_URL not set", file=sys.stderr)
        return 1

    headers = _headers()
    tools_headers = _tools_headers()
    harness = DeliveryHarnessClient()

    print(f"relay worker (REAL MARKET WEEK) starting → {url}")
    print(f"tools MCP URL → {tools_url}")
    purged = _purge_stale_tool_reply_cache()
    if purged:
        print(f"[relay] purged {purged} stale start_session/stop ledger replies")
    print("waiting for items via endpoint_inbox_next (Ctrl+C to stop)…")

    backoff_idx = 0
    while True:
        try:
            async with streamablehttp_client(url, headers=headers) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    print(f"[relay] connected to {url}")
                    backoff_idx = 0
                    _heartbeat_gen += 1
                    heartbeat_task = asyncio.create_task(_heartbeat_loop(_heartbeat_gen))
                    inbox_failures = 0

                    while True:
                        try:
                            nxt = await asyncio.wait_for(
                                _call_tool(session, "endpoint_inbox_next", {"wait_s": WAIT_SECONDS}),
                                timeout=WAIT_SECONDS + 45,
                            )
                            inbox_failures = 0
                        except Exception as exc:
                            inbox_failures += 1
                            print(
                                f"[relay] inbox_next error ({inbox_failures}/5): {exc}",
                                file=sys.stderr,
                            )
                            if inbox_failures >= 5:
                                # Persistent transport failure — the session is
                                # half-dead; force a full reconnect instead of
                                # silently polling a dead connection forever.
                                raise RuntimeError(
                                    f"endpoint_inbox_next failed {inbox_failures} times consecutively: {exc}"
                                ) from exc
                            await asyncio.sleep(2)
                            continue

                        item = (nxt or {}).get("item")
                        if not item:
                            continue

                        msg_id = item.get("message_id")
                        tool = item.get("tool", "")
                        kind = item.get("kind", "")
                        print(f"[relay] got item kind={kind} tool={tool} msg={msg_id}")

                        if kind != "health":
                            print(f"[relay] ITEM full = {json.dumps(_redact(item))[:1500]}")

                        try:
                            await _call_tool(session, "endpoint_inbox_ack", {"message_id": msg_id})
                        except Exception as exc:
                            print(f"[relay] ack error: {exc}", file=sys.stderr)

                        output: dict[str, Any]
                        try:
                            if kind == "health":
                                print(f"[relay] HEALTH args = {json.dumps(item.get('args') or {})[:500]}")
                                output = _operator_describe(harness)

                            elif kind == "call" and tool == "submit_order":
                                args = item.get("args") or {}
                                _capture_world(args)
                                order_id = args.get("order_id", "") or args.get("product_id", "")
                                try:
                                    output = await harness.submit_order(args)
                                except DeliveryHarnessError as exc:
                                    output = {
                                        "accepted": False,
                                        "message": str(exc),
                                        "product_id": args.get("product_id", ""),
                                    }
                                await _reply_with_retry(session, msg_id, output)
                                if _WORLD_CAPTURED:
                                    await _log_world_tools()
                                if order_id and order_id not in _RELEASED_FOR_ORDERS:
                                    await _release(tools_url, tools_headers, f"order {order_id}")
                                    _RELEASED_FOR_ORDERS.add(order_id)
                                continue

                            elif kind == "call" and tool == "order_status":
                                args = item.get("args") or {}
                                output = await harness.order_status(args.get("order_id", ""))

                            elif kind == "call" and tool == "deliver":
                                output = await _process_deliver(item)

                            elif kind == "call" and tool == "start_session":
                                output = await _handle_start_session(item)

                            elif kind == "call" and tool == "status":
                                args = item.get("args") or {}
                                output = {
                                    "state": "idle",
                                    "session_id": args.get("session_id") or args.get("run_id") or "session",
                                    "served_by_version": current_version(),
                                }

                            elif kind == "call" and tool == "stop":
                                output = await _handle_stop(item)

                            elif kind == "webhook":
                                output = await _handle_webhook(item)

                            elif kind == "call":
                                output = {"error": f"unknown tool '{tool}'"}

                            else:
                                output = {"error": f"unknown kind '{kind}'"}

                        except Exception as exc:
                            print(f"[relay] dispatch error: {_format_exc(exc)}", file=sys.stderr)
                            output = {"error": str(exc)}

                        try:
                            wire = _wire_output(kind, tool, output)
                            # TEMP DEBUG (output_schema/idempotency diagnosis): remove after confirmation
                            if tool in ("start_session", "deliver", "stop", "status", "describe") or kind == "health":
                                print(
                                    f"[relay] WIRE REPLY tool={tool} kind={kind} "
                                    f"msg={msg_id} = {json.dumps(wire, sort_keys=True, default=str)}",
                                    file=sys.stderr,
                                )
                            if tool == "deliver" and isinstance(wire.get("summary"), str):
                                print(f"[relay] SUMMARY len={len(wire['summary'])} msg={msg_id}")
                            replied = await _reply_with_retry(session, msg_id, wire)
                            if replied:
                                print(
                                    f"[relay] replied msg={msg_id}: action={output.get('action', tool)} "
                                    f"ok={output.get('error') is None} "
                                    f"approval_id={output.get('approval_id', '')} "
                                    f"served_by_version={output.get('served_by_version', '')}"
                                )
                        except Exception as exc:
                            print(f"[relay] reply error: {exc}", file=sys.stderr)

        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
            _heartbeat_gen += 1  # stop the stale connection's heartbeat
            delay = _RELAY_BACKOFF_SECONDS[min(backoff_idx, len(_RELAY_BACKOFF_SECONDS) - 1)]
            backoff_idx = min(backoff_idx + 1, len(_RELAY_BACKOFF_SECONDS) - 1)
            status = _extract_http_status(exc)
            print(
                f"[relay] relay connect error: {_format_exc(exc)} "
                f"— retrying in {delay} seconds",
                file=sys.stderr,
            )
            if status in (502, 503, 504):
                print(
                    "[relay] upstream gateway error from Sim Hours nginx — "
                    "waiting for backend recovery",
                    file=sys.stderr,
                )
            elif status in (401, 403):
                print(f"[relay] token rejected/expired. {_TOKEN_REFRESH_HINT}", file=sys.stderr)
            await asyncio.sleep(delay)
            continue


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("\nrelay worker stopped")