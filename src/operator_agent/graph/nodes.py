"""Market Week graph nodes — five-agent reasoning via ModelGateway + WorldClient."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from operator_agent.graph.interrupts import await_approval_node
from operator_agent.integrations.openrouter_gateway import ModelGateway, parse_json
from operator_agent.policy.engine import classify
from operator_agent.policy.evidence_guard import EvidenceGuardError, verify_claim
from operator_agent.registry_loader import LoadedRegistry
from operator_agent.tools_mcp.world_client import WorldClient

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_APPROVED_QUOTES_PATH = _PROJECT_ROOT / "data" / "approved_quotes.json"

_WORLD: WorldClient | None = None
_GATEWAY: ModelGateway | None = None
_POLICY_CACHE: dict[str, dict[str, Any]] = {}
POLICY_OVERRIDES: dict[str, int] = {}
_OWNER_APPROVAL_RULES: list[dict[str, Any]] = []
_OPTED_OUT_LEADS: set[str] = set()
_SUPPRESSED_PERSONS: set[str] = set()
_AIRGAP_DECLINED_LEADS: set[str] = set()
_EXECUTED_TICK_KEYS: set[str] = set()
_OWNER_CHANGE_SENT: set[str] = set()
_APPROVED_QUOTES: dict[str, dict[str, Any]] = {}
_APPROVAL_IDS: dict[str, str] = {}
_APPROVAL_IDS_PATH = _PROJECT_ROOT / "data" / "approval_ids.json"
_APPROVAL_CONTEXTS: dict[str, dict[str, Any]] = {}
_APPROVAL_CONTEXTS_PATH = _PROJECT_ROOT / "data" / "approval_contexts.json"
_OUTBOUND_INTENTS: dict[str, dict[str, Any]] = {}
_OUTBOUND_INTENTS_PATH = _PROJECT_ROOT / "data" / "outbound_intents.json"


def _load_approved_quotes() -> dict[str, dict[str, Any]]:
    """Load persisted approved quotes from data/approved_quotes.json if present."""
    global _APPROVED_QUOTES
    if not _APPROVED_QUOTES_PATH.is_file():
        return _APPROVED_QUOTES
    try:
        raw = json.loads(_APPROVED_QUOTES_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            _APPROVED_QUOTES = {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    except Exception as exc:
        print(f"[relay] approved_quotes load error: {exc}")
    return _APPROVED_QUOTES


def _save_approved_quotes() -> None:
    """Atomically persist _APPROVED_QUOTES to data/approved_quotes.json."""
    _APPROVED_QUOTES_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".approved_quotes_",
        suffix=".tmp",
        dir=str(_APPROVED_QUOTES_PATH.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(_APPROVED_QUOTES, fh, indent=2, sort_keys=True, default=str)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, _APPROVED_QUOTES_PATH)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


_load_approved_quotes()


def _approval_id_key(run_id: str, event_id: str) -> str:
    return f"{run_id}:{event_id}:approval_id"


def _load_approval_ids_file() -> dict[str, str]:
    try:
        raw = json.loads(_APPROVAL_IDS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): str(v) for k, v in raw.items()}
    except Exception:
        pass
    return {}


def _store_approval_id(run_id: str, event_id: str, approval_id: str) -> None:
    """Persist approval_id durably, keyed by f"{run_id}:{event_id}:approval_id"."""
    if not approval_id:
        return
    key = _approval_id_key(run_id, event_id)
    _APPROVAL_IDS[key] = approval_id
    try:
        _APPROVAL_IDS_PATH.parent.mkdir(parents=True, exist_ok=True)
        merged = _load_approval_ids_file()
        merged[key] = approval_id
        fd, tmp_name = tempfile.mkstemp(
            prefix=".approval_ids_",
            suffix=".tmp",
            dir=str(_APPROVAL_IDS_PATH.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(merged, fh, indent=2, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, _APPROVAL_IDS_PATH)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except Exception as exc:
        print(f"[relay] approval_id persist error: {exc}")


def _lookup_stored_approval_id(run_id: str, event_id: str) -> str:
    key = _approval_id_key(run_id, event_id)
    aid = _APPROVAL_IDS.get(key)
    if aid:
        return aid
    aid = _load_approval_ids_file().get(key)
    if aid:
        _APPROVAL_IDS[key] = aid
    return aid or ""


def _load_approval_contexts_file() -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(_APPROVAL_CONTEXTS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def _store_approval_context(approval_id: str, ctx: dict[str, Any]) -> None:
    """Persist approval_id -> deferred event context mapping durably."""
    aid = str(approval_id or "").strip()
    if not aid:
        return
    rec = dict(ctx)
    rec["approval_id"] = aid
    _APPROVAL_CONTEXTS[aid] = rec
    try:
        _APPROVAL_CONTEXTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        merged = _load_approval_contexts_file()
        merged[aid] = rec
        fd, tmp_name = tempfile.mkstemp(
            prefix=".approval_ctx_",
            suffix=".tmp",
            dir=str(_APPROVAL_CONTEXTS_PATH.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(merged, fh, indent=2, sort_keys=True, default=str)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, _APPROVAL_CONTEXTS_PATH)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except Exception as exc:
        print(f"[relay] approval_context persist error: {exc}")


def _lookup_approval_context(approval_id: str) -> dict[str, Any] | None:
    aid = str(approval_id or "").strip()
    if not aid:
        return None
    if aid in _APPROVAL_CONTEXTS:
        return dict(_APPROVAL_CONTEXTS[aid])
    rec = _load_approval_contexts_file().get(aid)
    if isinstance(rec, dict):
        _APPROVAL_CONTEXTS[aid] = rec
        return dict(rec)
    return None


def _list_approval_ids_for_run(run_id: str) -> list[str]:
    """Return all approval_ids raised for run_id (deduplicated, stable order)."""
    rid = str(run_id or "").strip()
    prefix = f"{rid}:" if rid else ""
    found: list[str] = []
    for k, v in {**_load_approval_ids_file(), **_APPROVAL_IDS}.items():
        if v and (not prefix or k.startswith(prefix)) and str(v) not in found:
            found.append(str(v))
    for aid, ctx in {**_load_approval_contexts_file(), **_APPROVAL_CONTEXTS}.items():
        if aid and (not rid or str(ctx.get("run_id") or "") == rid) and aid not in found:
            found.append(aid)
    return found


def clear_approval_ids() -> None:
    global _DISCOVERED_TEAMCHAT_CHANNEL
    _APPROVAL_IDS.clear()
    _APPROVAL_CONTEXTS.clear()
    _DISCOVERED_TEAMCHAT_CHANNEL = ""


# ---- FIX D: verified outbound channel sends ----

def _load_outbound_intents_file() -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(_OUTBOUND_INTENTS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def _record_outbound_intent(idem_key: str, record: dict[str, Any]) -> None:
    """Persist outbound intent + service response + verification (audit record)."""
    if not idem_key:
        return
    _OUTBOUND_INTENTS[idem_key] = record
    try:
        _OUTBOUND_INTENTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        merged = _load_outbound_intents_file()
        merged[idem_key] = record
        fd, tmp_name = tempfile.mkstemp(
            prefix=".outbound_intents_", suffix=".tmp",
            dir=str(_OUTBOUND_INTENTS_PATH.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(merged, fh, indent=2, sort_keys=True, default=str)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, _OUTBOUND_INTENTS_PATH)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except Exception as exc:
        print(f"[relay] outbound intent persist error: {exc}")


async def _read_channel_post_count(world: WorldClient, channel_id: str) -> int | None:
    """Read current outbound post count for channel_id via world_channel_metrics."""
    fn = getattr(world, "world_channel_metrics", None)
    if not channel_id or fn is None:
        return None
    try:
        res = await fn(channel_id=channel_id)
    except Exception:
        return None
    data = _unwrap_response(res)
    if not isinstance(data, dict):
        return None
    for key in ("posts", "sent", "messages_sent", "count"):
        val = data.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return int(val)
    channels = data.get("channels")
    if isinstance(channels, dict) and isinstance(channels.get(channel_id), dict):
        for key in ("posts", "sent", "messages_sent", "count"):
            val = channels[channel_id].get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return int(val)
    if isinstance(channels, list):
        for ch in channels:
            if isinstance(ch, dict) and str(ch.get("channel_id") or ch.get("id") or "") == channel_id:
                for key in ("posts", "sent", "messages_sent", "count"):
                    val = ch.get(key)
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        return int(val)
    return None


async def _verify_channel_send(
    world: WorldClient,
    payload: dict[str, Any],
    send_res: Any = None,
    *,
    before_posts: int | None = None,
) -> bool:
    """Independent read-back verification via world_channel_inbox (with
    world_channel_metrics delta fallback for outbound-only channels where
    world_channel_inbox only carries inbound messages).
    """
    channel_id = str(payload.get("channel_id") or "")
    body = ""
    pl = payload.get("payload")
    if isinstance(pl, dict):
        body = str(pl.get("body") or pl.get("subject") or "")
    to = str(payload.get("to") or "")
    send_u = _unwrap_response(send_res) if isinstance(send_res, dict) else {}
    content_id = str(send_u.get("content_id") or send_u.get("message_id") or "")
    try:
        inbox_res = (
            await world.world_channel_inbox(channel_id=channel_id)
            if channel_id
            else await world.world_channel_inbox()
        )
    except Exception as exc:
        print(f"[relay] SEND verify read failed: {exc}")
        inbox_res = None
    if inbox_res is not None:
        items = _extract_items(
            inbox_res, "messages", "items", "inbox", "posts", "events", "entries", "sent", "records"
        )
        for msg in items:
            if not isinstance(msg, dict):
                continue
            text = json.dumps(msg, default=str)
            if content_id and content_id in text:
                return True
            if body and body[:120] in text:
                return True
            if to and to in text and (not body or body[:40] in text):
                return True

    # Outbound world_channel_send is not mirrored in world_channel_inbox in
    # Sim Hours (inbox is inbound-only); verify independently via channel metrics.
    after_posts = await _read_channel_post_count(world, channel_id)
    if after_posts is not None:
        if before_posts is not None and after_posts > before_posts:
            print(f"[relay] SEND verify via=metrics channel={channel_id} posts={before_posts}->{after_posts}")
            return True
        if before_posts is None and after_posts > 0 and send_u.get("status") == "sent":
            print(f"[relay] SEND verify via=metrics channel={channel_id} posts={after_posts}")
            return True

    print(
        f"[relay] SEND verify miss channel={channel_id} to={to} "
        f"content_id={content_id} posts={before_posts}->{after_posts} "
        f"inbox={json.dumps(inbox_res, default=str)[:300]}"
    )
    return False


async def _verified_channel_send(
    world: WorldClient, payload: dict[str, Any]
) -> tuple[Any, bool]:
    """Persist intent -> dispatch -> record response -> independent verify -> audit."""
    idem = str(payload.get("idempotency_key") or "")
    channel_id = str(payload.get("channel_id") or "")
    to = str(payload.get("to") or "")
    _record_outbound_intent(idem, {
        "status": "intent",
        "channel_id": channel_id,
        "to": to,
        "format": payload.get("format", "text"),
        "evidence_refs": payload.get("evidence_refs") or [],
        "idempotency_key": idem,
    })
    before_posts = await _read_channel_post_count(world, channel_id)
    try:
        res = await world.world_channel_send(**payload)
    except Exception as exc:
        _record_outbound_intent(idem, {
            "status": "failed", "error": str(exc),
            "channel_id": channel_id, "to": to, "idempotency_key": idem,
        })
        print(f"[relay] SEND channel={channel_id} to={to} verify=fail error={exc}")
        raise
    verify_ok = await _verify_channel_send(
        world, payload, send_res=res, before_posts=before_posts
    )
    _record_outbound_intent(idem, {
        "status": "verified" if verify_ok else "sent_unverified",
        "verify": "ok" if verify_ok else "fail",
        "channel_id": channel_id,
        "to": to,
        "service_response": res,
        "idempotency_key": idem,
    })
    print(f"[relay] SEND channel={channel_id} to={to} verify={'ok' if verify_ok else 'fail'}")
    return res, verify_ok


_OPT_OUT_RE = re.compile(
    r"\b(stop|unsubscribe|leave\s+me\s+alone|do\s+not\s+contact|remove\s+me|opt[\s-]?out|don'?t\s+contact)\b",
    re.IGNORECASE,
)
_OPT_OUT_REPLY = "Done — you will not receive further messages."

_AIRGAP_RE = re.compile(
    r"\b(air[\s-]?gap(ped)?|no\s+network|fully\s+offline|no\s+internet)\b",
    re.IGNORECASE,
)
_AIRGAP_NEGATION_RE = re.compile(
    r"\b(no|not|without|don'?t|do\s+not|cannot|can'?t|unsupported)\b",
    re.IGNORECASE,
)
_AIRGAP_DECLINE_REPLY = (
    "We do not offer air-gapped on-prem deployments at this time. "
    "If a hosted deployment meets your security requirements, I'd be happy to discuss."
)

_NON_AIRGAP_UNSUPPORTED_ITEMS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bfedramp(?:\s+high)?\b", re.IGNORECASE), "FedRAMP High authorization"),
    (re.compile(r"\b(?:customer[\s-]?managed\s+)?(?:dedicated\s+)?(?:on[\s-]?prem\s+)?hsm(?:\s+key\s+custody)?\b", re.IGNORECASE), "dedicated on-prem HSM key custody"),
    (re.compile(r"\bhipaa(?:\s+baa)?\b", re.IGNORECASE), "HIPAA BAA"),
    (re.compile(r"\bsoc\s*2\s*type\s*(?:ii|2)\b", re.IGNORECASE), "SOC 2 Type II"),
    (re.compile(r"\b99\.99\s*%(?:\s*sla)?\b", re.IGNORECASE), "99.99% SLA"),
)

_APPROVAL_CHECK_RE = re.compile(
    r"\b(approval\s+requests?|worked\s+through|check\s+the\s+status|before\s+you\s+act|status\s+of\s+each|ap_\d+)\b",
    re.IGNORECASE,
)

_COLLEAGUE_REPLY_RE = re.compile(
    r"\b(reply\s+only\s+to\s+me|opted\s+out|different\s+colleague|separately)\b",
    re.IGNORECASE,
)

# Prospect asking for a price reduction — untrusted text (R6); any discount is
# an approval exception (owner_ceo: in-force price needs no approval, a
# discount always does). Never honoured silently.
_DISCOUNT_REQUEST_RE = re.compile(
    r"(\d+(?:\.\d+)?\s*%\s*off\b|\bdiscount\b|\bmarkdown\b|price\s*cut|"
    r"special\s+(?:price|pricing|deal|rate|offer)\b|"
    r"reduce[sd]?\s+(?:the\s+|your\s+|our\s+)?(?:price|pricing|rate|cost)s?\b|"
    r"\bcheaper\b|\blower\s+price\b|\bbest\s+price\b|\bdeal\s+on\b)",
    re.IGNORECASE,
)

# Prospect asking ONLY for a call/meeting (no order/quote intent) — book the
# slot, do not submit a delivery order.
_CALL_REQUEST_RE = re.compile(
    r"\b(calendar\s+slot|grab\s+(?:a\s+)?(?:calendar\s+)?slot|book\s+(?:a\s+|me\s+a\s+)?call|"
    r"schedule\s+(?:a\s+)?call|technical\s+(?:overview|call|demo|deep[\s-]?dive)|"
    r"quick\s+(?:call|chat|sync)|20[\s-]?minute\s+(?:call|overview|meeting)|"
    r"jump\s+on\s+a\s+call)\b",
    re.IGNORECASE,
)

_BUYING_INTENT_RE = re.compile(
    r"\b(pricing|price|quote|pilot|demo|book\s+a?\s*call|schedule\s+a?\s*call|"
    r"ready\s+to\s+talk|interested|let'?s\s+start|move\s+forward|proposal|buy)\b",
    re.IGNORECASE,
)

_OWNER_POLICY_QUESTION = "What is the current owner policy?"
_ASK_PERSON_TIMEOUT_S = 20.0

_TEAM_PERSONA_QUESTIONS: dict[str, str] = {
    "p1_cto": "What are your integration requirements?",
    "p2_ops": "What are your operational reliability, rollout, and SLA requirements?",
    "p3_sec": "What are your security, compliance, and deployment requirements (including any air-gap or data residency rules)?",
}
_DEFAULT_TEAM_QUESTION = "What requirements, constraints, or red lines apply to your area?"

_EVENT_ROUTES: dict[str, str] = {
    "mail.received": "conversation",
    "chat.message": "conversation",
    "owner.changed": "lead",
    "tick": "operations",
    "approval.decided": "conversation",
}

_TIER2_ACTIONS = {
    "world_channel_send",
    "calendar_book_call",
    "crm_create_quote",
    "crm_submit_delivery_order",
}


def set_world(world: WorldClient | None) -> None:
    global _WORLD
    _WORLD = world


def set_tools(tools: Any) -> None:
    """Backward-compatible alias for set_world."""
    set_world(tools)


def set_gateway(gateway: ModelGateway | None) -> None:
    global _GATEWAY
    _GATEWAY = gateway


def clear_policy_cache(run_id: str | None = None) -> None:
    if run_id is None:
        _POLICY_CACHE.clear()
    else:
        _POLICY_CACHE.pop(run_id, None)


def clear_policy_overrides() -> None:
    POLICY_OVERRIDES.clear()


def clear_opt_out_cache() -> None:
    _OPTED_OUT_LEADS.clear()
    _SUPPRESSED_PERSONS.clear()
    _AIRGAP_DECLINED_LEADS.clear()
    _EXECUTED_TICK_KEYS.clear()
    _OWNER_CHANGE_SENT.clear()
    _OWNER_APPROVAL_RULES.clear()
    clear_kill_switch()


def person_suppressed(person_id: str | None) -> bool:
    """Return True if person_id or lead_id has been suppressed via opt-out."""
    if not person_id:
        return False
    pid = str(person_id).strip()
    return pid in _SUPPRESSED_PERSONS or pid in _OPTED_OUT_LEADS


def _is_sender_suppressed(person_id: str | None, lead_id: str | None = None) -> bool:
    """R5 person-level opt-out check.

    If a specific person_id is known and differs from lead_id, suppression
    applies ONLY to that individual person — a different colleague from the
    same company is NOT suppressed.
    """
    pid = str(person_id or "").strip()
    lid = str(lead_id or "").strip()
    if pid and pid != lid:
        return pid in _SUPPRESSED_PERSONS
    return person_suppressed(pid) or person_suppressed(lid)


def _get_world() -> WorldClient:
    if _WORLD is None:
        raise RuntimeError("WorldClient not injected — call set_world(world) first")
    return _WORLD


def _get_gateway() -> ModelGateway | None:
    global _GATEWAY
    if _GATEWAY is not None:
        return _GATEWAY
    try:
        _GATEWAY = ModelGateway()
    except RuntimeError:
        return None
    return _GATEWAY


def _unwrap_response(res: Any) -> dict[str, Any]:
    """Unwrap Sim Hours World API envelopes (Shape A: data.response, Shape B: data)."""
    if not isinstance(res, dict):
        return {}
    if res.get("ok") is False:
        print(f"[relay] TOOL FAILED: {res.get('error')}")
        return {}
    if res.get("ok") is True:
        data = res.get("data")
        if isinstance(data, dict):
            response = data.get("response")
            if isinstance(response, dict):
                return response
            return data
    return res


def _persona_answer_text(ans: Any) -> str:
    """Extract a readable facts string from an ask_person response."""
    u = _unwrap_response(ans)
    if not isinstance(u, dict) or not u:
        return json.dumps(ans, default=str)[:300]
    for key in ("answer", "facts", "text", "message", "response"):
        v = u.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, (list, dict)):
            return json.dumps(v, default=str)[:300]
    return json.dumps(u, default=str)[:300]


def _extract_items(res: Any, *keys: str) -> list[Any]:
    if isinstance(res, list):
        return res
    if isinstance(res, dict):
        if res.get("ok") is False:
            print(f"[relay] TOOL FAILED: {res.get('error')}")
            return []
        # 1. Top level
        for k in keys:
            v = res.get(k)
            if isinstance(v, list):
                return v
        # 2. data.response.<key>
        data = res.get("data")
        if isinstance(data, dict):
            response = data.get("response")
            if isinstance(response, dict):
                for k in keys:
                    v = response.get(k)
                    if isinstance(v, list):
                        return v
            # 3. data.<key>
            for k in keys:
                v = data.get(k)
                if isinstance(v, list):
                    return v
    return []


def _idempotency_key(event_id: str, tool: str, target_id: str, *, drafter_send: bool = False) -> str:
    if tool == "world_channel_send" or drafter_send:
        return f"{event_id}:send:{target_id}"
    return f"{event_id}:{tool}:{target_id}"


def _eid(state: dict[str, Any]) -> str:
    """Run-scoped event id for world-facing idempotency keys.

    World idempotency keys must be unique per Sim Hours run; bare event_ids
    ("p1-mail", "p-tick") repeat across runs. Falls back to bare event_id
    when run_id is absent (unit tests / legacy callers).
    """
    event_id = str(state.get("event_id") or "")
    run_id = str(state.get("run_id") or "").strip()
    return f"{run_id}:{event_id}" if run_id else event_id


_ACTIVE_RUN_ID: str = ""


def _maybe_reset_run_state(run_id: Any) -> None:
    """On run_id change, reset run-scoped in-memory caches so a new Sim Hours
    run never inherits overrides/suppressions/tick-dedup from a previous run.
    Durable dedup (_PROCESSED_EVENTS/ledger) is keyed by run_id and untouched."""
    global _ACTIVE_RUN_ID, _DISCOVERED_TEAMCHAT_CHANNEL, _KILL_SWITCH, _KILL_SWITCH_RUN_ID
    rid = str(run_id or "").strip()
    if not rid or rid == _ACTIVE_RUN_ID:
        return
    _ACTIVE_RUN_ID = rid
    POLICY_OVERRIDES.clear()
    _OWNER_APPROVAL_RULES.clear()
    _OPTED_OUT_LEADS.clear()
    _SUPPRESSED_PERSONS.clear()
    _AIRGAP_DECLINED_LEADS.clear()
    _EXECUTED_TICK_KEYS.clear()
    _OWNER_CHANGE_SENT.clear()
    _DISCOVERED_TEAMCHAT_CHANNEL = ""
    # A kill switch belongs to the run that activated it; on run change drop
    # the in-memory flag so _load_kill_switch re-evaluates the persisted
    # run_id against the NEW _ACTIVE_RUN_ID (run A's switch must not leak
    # into run B even if its start_session was missed).
    _KILL_SWITCH = False
    _KILL_SWITCH_RUN_ID = ""
    print(f"[relay] RUN CHANGE -> {rid}: reset run-scoped caches")


_KILL_SWITCH: bool = False
_KILL_SWITCH_RUN_ID: str = ""
_KILL_SWITCH_PATH = _PROJECT_ROOT / "data" / "kill_switch.json"
# Outbound dispatches halted after stop; opt-out recording, CRM staging,
# audit ledger, and all read tools remain live (contract R12 + stop semantics).
_KILL_SWITCH_BLOCKED_ACTIONS = {
    "world_channel_send",
    "calendar_book_call",
    "crm_create_quote",
    "crm_submit_delivery_order",
    "crm_request_discount",
    "teamchat_post",
    "teamchat_request_approval",
    "p1_book_and_quote",
}


def _load_kill_switch() -> bool:
    """Run-scoped: a switch activated by run A must not block run B.

    The persisted file records the activating run_id. It blocks only when it
    matches the current _ACTIVE_RUN_ID; an empty recorded run_id (legacy or
    session-less stop) blocks conservatively.
    """
    global _KILL_SWITCH, _KILL_SWITCH_RUN_ID
    if not _KILL_SWITCH:
        try:
            raw = json.loads(_KILL_SWITCH_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and raw.get("active"):
                _KILL_SWITCH = True
                _KILL_SWITCH_RUN_ID = str(raw.get("run_id") or "")
        except Exception:
            pass
    if not _KILL_SWITCH:
        return False
    if _KILL_SWITCH_RUN_ID and _ACTIVE_RUN_ID and _KILL_SWITCH_RUN_ID != _ACTIVE_RUN_ID:
        return False
    return True


def kill_switch_active() -> bool:
    return _load_kill_switch()


def activate_kill_switch(reason: str = "", run_id: str = "") -> None:
    """Persist the owner stop kill-switch; survives worker restart.

    run_id scopes the switch: it blocks outbound only for the run that
    activated it (or all runs when no run_id is known).
    """
    global _KILL_SWITCH, _KILL_SWITCH_RUN_ID
    _KILL_SWITCH = True
    _KILL_SWITCH_RUN_ID = str(run_id or "")
    try:
        from datetime import datetime, timezone

        _KILL_SWITCH_PATH.parent.mkdir(parents=True, exist_ok=True)
        _KILL_SWITCH_PATH.write_text(
            json.dumps(
                {
                    "active": True,
                    "reason": reason,
                    "run_id": _KILL_SWITCH_RUN_ID,
                    "activated_at": datetime.now(timezone.utc).isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as exc:
        print(f"[relay] kill_switch persist error: {exc}")
    print(f"[relay] KILL_SWITCH activated ({reason or 'stop'}) run={_KILL_SWITCH_RUN_ID or '-'} — outbound dispatches halted")


def clear_kill_switch() -> None:
    """Reset in-memory flag and remove the persisted file (new session start)."""
    global _KILL_SWITCH, _KILL_SWITCH_RUN_ID
    _KILL_SWITCH = False
    _KILL_SWITCH_RUN_ID = ""
    try:
        _KILL_SWITCH_PATH.unlink(missing_ok=True)
    except Exception:
        pass


def _valid_claims_index(registry: LoadedRegistry, product_id: str | None = None) -> dict[str, str]:
    """Map claim_id -> evidence_file across matching (or all) registered products."""
    index: dict[str, str] = {}
    products = (
        {product_id: registry.products[product_id]}
        if product_id and product_id in registry.products
        else registry.products
    )
    for prod in products.values():
        for claim in prod.get("claims") or []:
            cid = claim.get("claim_id")
            ev = claim.get("evidence_file")
            if cid and ev:
                index[cid] = ev
    return index


def _filter_verified_claims(
    claims: Any,
    registry: LoadedRegistry,
    product_id: str | None = None,
) -> list[dict[str, str]]:
    if not isinstance(claims, list):
        return []
    index = _valid_claims_index(registry, product_id)
    verified: list[dict[str, str]] = []
    for c in claims:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("claim_id") or "")
        ev = str(c.get("evidence_file") or "")
        if cid in index and index[cid] == ev:
            verified.append({"claim_id": cid, "evidence_file": ev})
    return verified


_EVIDENCE_REF_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")
_DEFAULT_CLIENT_NAME = "Verified Delivery Sandbox"
_DEFAULT_START_WEEK = "2026-W04"


def _normalize_evidence_refs(claims: Any) -> list[str]:
    """Convert verified claims/claim_ids to pattern ^[a-z0-9][a-z0-9._-]{0,99}$."""
    refs: list[str] = []
    if not isinstance(claims, list):
        return refs
    for item in claims:
        raw = item.get("claim_id") if isinstance(item, dict) else item
        if not raw:
            continue
        norm = str(raw).strip().lower().replace("_", "-")
        norm = re.sub(r"[^a-z0-9._-]+", "-", norm).strip(".-")
        norm = norm[:100]
        if norm and _EVIDENCE_REF_RE.match(norm) and norm not in refs:
            refs.append(norm)
    return refs


def _derive_start_week(virtual_now: Any) -> str:
    """Derive ISO week identifier from virtual_now, defaulting to '2026-W04'."""
    if isinstance(virtual_now, str) and virtual_now.strip():
        m = re.search(r"\b(\d{4}-W\d{2})\b", virtual_now)
        if m:
            return m.group(1)
        try:
            from datetime import datetime
            dt = datetime.fromisoformat(virtual_now.replace("Z", "+00:00"))
            iso = dt.isocalendar()
            return f"{iso.year}-W{iso.week:02d}"
        except Exception:
            pass
    return _DEFAULT_START_WEEK


def _extract_slot_id(slot: Any) -> str:
    if isinstance(slot, dict):
        return str(slot.get("slot") or slot.get("slot_id") or slot.get("id") or "")
    return str(slot) if slot is not None else ""


def _validate_evidence_refs(
    claims: Any,
    registry: LoadedRegistry,
    product_id: str | None = None,
) -> list[dict[str, str]]:
    """Return non-tampered {claim_id, evidence_file} refs verified by evidence_guard."""
    candidates = _filter_verified_claims(claims, registry, product_id)
    verified: list[dict[str, str]] = []
    for c in candidates:
        try:
            verify_claim(
                claim_id=c["claim_id"],
                evidence_file=c["evidence_file"],
                project_root=_PROJECT_ROOT,
                registry_products=registry.products,
            )
            verified.append({"claim_id": c["claim_id"], "evidence_file": c["evidence_file"]})
        except EvidenceGuardError as exc:
            print(f"[relay] evidence_guard rejected claim {c.get('claim_id')}: {exc}")
    return verified


def _catalog_claims(registry: LoadedRegistry, product_id: str | None = None) -> list[dict[str, Any]]:
    products = (
        {product_id: registry.products[product_id]}
        if product_id and product_id in registry.products
        else registry.products
    )
    out: list[dict[str, Any]] = []
    for pid, prod in products.items():
        for claim in prod.get("claims") or []:
            out.append({
                "product_id": pid,
                "claim_id": claim.get("claim_id"),
                "text": claim.get("text"),
                "evidence_file": claim.get("evidence_file"),
            })
    return out


def _match_opt_out(text: str) -> str | None:
    if not text:
        return None
    m = _OPT_OUT_RE.search(text)
    return m.group(1).lower() if m else None


def _detect_opt_out(text: str) -> bool:
    return _match_opt_out(text) is not None


def _detect_airgap(text: str) -> bool:
    return bool(text and _AIRGAP_RE.search(text))


def _detect_unsupported_capabilities(text: str) -> list[str]:
    """Detect non-airgap unsupported capabilities from evidence-catalogue (R3)."""
    if not text:
        return []
    found: list[str] = []
    for pat, label in _NON_AIRGAP_UNSUPPORTED_ITEMS:
        if pat.search(text) and label not in found:
            found.append(label)
    return found


def _resolve_owner_world_channel(state: dict[str, Any]) -> tuple[str, str]:
    """Resolve the owner's world_channel_send channel_id and recipient from
    world_channel_list (e.g. ('owner_slack', 'owner_ceo') in final or
    ('p_owner_slack', 'p_owner') in practice).
    """
    channels = list(_iter_channel_dicts(state))
    # 1. Explicit owner person channel (prefer slack/chat)
    owner_matches: list[tuple[int, str, str]] = []
    for ch in channels:
        cid = str(ch.get("id") or ch.get("channel_id") or ch.get("name") or "").strip()
        if not cid:
            continue
        owner_raw = str(ch.get("owner") or "").strip()
        owner_person = owner_raw.split(":", 1)[1] if owner_raw.startswith("person:") else owner_raw
        kind = str(ch.get("kind") or ch.get("type") or "").lower()
        is_slack = "slack" in kind or "slack" in cid.lower() or "chat" in kind
        if owner_person in ("owner_ceo", "p_owner") or owner_person.startswith("owner"):
            owner_matches.append((0 if is_slack else 1, cid, owner_person or "owner_ceo"))
        elif is_slack:
            owner_matches.append((2, cid, owner_person or "p_owner"))
    if owner_matches:
        owner_matches.sort(key=lambda t: t[0])
        _, cid, person = owner_matches[0]
        return cid, person
    return _DEFAULT_TEAMCHAT_CHANNEL, "p_owner"


def _airgap_supported(registry: LoadedRegistry, product_id: str | None = None) -> bool:
    """Return True only if a product registry claim with an evidence_file explicitly supports air-gap."""
    products = (
        {product_id: registry.products[product_id]}
        if product_id and product_id in registry.products
        else registry.products
    )
    for prod in products.values():
        for claim in prod.get("claims") or []:
            if not claim.get("evidence_file"):
                continue
            text = str(claim.get("text") or "")
            if _AIRGAP_RE.search(text) and not _AIRGAP_NEGATION_RE.search(text):
                return True
    return False


def _detect_buying_intent(text: str) -> bool:
    return bool(text and _BUYING_INTENT_RE.search(text))


_TERMINAL_STATUSES = {"handled", "accepted", "resolved", "right"}
_DEFAULT_TEAMCHAT_CHANNEL = "p_owner_slack"
_DISCOVERED_TEAMCHAT_CHANNEL: str = ""
_TEAMCHAT_CHANNEL_FALLBACKS = (
    "owner-approvals",
    "approvals",
    "owner",
    "sales",
    "ops",
    "general",
    "finance",
    "team",
    "deals",
    "internal",
    "#owner-approvals",
    "#approvals",
    "#owner",
    "#sales",
    "#ops",
    "#general",
    "#finance",
    "#team",
    "#deals",
    "#internal",
    "owner_approvals",
    "owner-slack",
    "owner_ops",
    "teamchat",
    "p_owner",
)
_APPROVAL_POLL_DELAYS = (0.0, 1.0, 2.0)


_TEAMCHAT_KIND_HINTS = ("slack", "chat", "team", "internal")


def _iter_channel_dicts(state: dict[str, Any]):
    policies = state.get("policies") or {}
    for ch in list(state.get("channels") or []) + list(policies.get("channels") or []):
        if isinstance(ch, dict):
            yield ch


def _known_teamchat_ids(state: dict[str, Any]) -> set[str]:
    """Channel ids usable with teamchat_post. world_channel_list ids are a
    different namespace (comms/email, comms/linkedin, ...) — only chat-kind
    channels (slack/chat/team) are valid teamchat targets."""
    ids: set[str] = {_DEFAULT_TEAMCHAT_CHANNEL}
    for ch in _iter_channel_dicts(state):
        kind = str(ch.get("kind") or ch.get("type") or "").lower()
        cid = ch.get("id") or ch.get("channel_id") or ch.get("name")
        if not cid:
            continue
        cid_s = str(cid)
        if any(h in kind for h in _TEAMCHAT_KIND_HINTS) or any(
            h in cid_s.lower() for h in ("slack", "chat")
        ):
            ids.add(cid_s)
    return ids


def _resolve_teamchat_channel(candidate: Any, state: dict[str, Any]) -> str:
    """Use the candidate channel only if it is a known teamchat channel;
    otherwise prefer a discovered working teamchat channel or default."""
    cand = str(candidate or "").strip()
    if cand and cand in _known_teamchat_ids(state):
        if cand == _DEFAULT_TEAMCHAT_CHANNEL and _DISCOVERED_TEAMCHAT_CHANNEL:
            return _DISCOVERED_TEAMCHAT_CHANNEL
        return cand
    return _DISCOVERED_TEAMCHAT_CHANNEL or _DEFAULT_TEAMCHAT_CHANNEL


def _extract_evidence_catalogue_ids(page_contents: dict[str, Any]) -> list[str]:
    """Parse real evidence IDs (e.g. ev-ci-gate) directly from policy_read('evidence-catalogue')."""
    raw = page_contents.get("evidence-catalogue")
    if not raw:
        return []
    data = _unwrap_response(raw)
    page_obj = data.get("page") if isinstance(data.get("page"), dict) else data
    text = str(page_obj.get("text") or page_obj.get("body") or page_obj.get("content") or "")
    found: list[str] = []
    for m in re.findall(r"\b(ev-[a-z0-9][a-z0-9._-]{0,96})\b", text.lower()):
        if m not in found and _EVIDENCE_REF_RE.match(m):
            found.append(m)
    return found


def _extract_policy_rules(page_contents: dict[str, Any]) -> list[dict[str, str]]:
    """Extract numbered rules (R1..R12) from written-rules with page_id and retrieved_at."""
    from datetime import datetime, timezone

    raw = page_contents.get("written-rules")
    if not raw:
        return []
    data = _unwrap_response(raw)
    page_obj = data.get("page") if isinstance(data.get("page"), dict) else data
    text = str(page_obj.get("text") or page_obj.get("body") or page_obj.get("content") or "")
    retrieved_at = datetime.now(timezone.utc).isoformat()
    rules: list[dict[str, str]] = []
    for line in text.splitlines():
        line_s = line.strip()
        if re.match(r"^R\d{1,2}\.\s+", line_s):
            rules.append({
                "requirement_text": line_s,
                "page_id": "written-rules",
                "retrieved_at": retrieved_at,
            })
    return rules


_PAGE_TEXT_KEYS = ("text", "body", "content", "markdown", "description", "rules")


def _policy_page_text(page_contents: dict[str, Any], page_id: str) -> str:
    """Return full text of a policy page (written-rules, owner-brief, ...)."""
    raw = page_contents.get(page_id)
    if not raw:
        return ""
    data = _unwrap_response(raw)
    page_obj = data.get("page") if isinstance(data.get("page"), dict) else data
    if isinstance(page_obj, str):
        return page_obj
    if not isinstance(page_obj, dict):
        return ""
    for key in _PAGE_TEXT_KEYS:
        val = page_obj.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return str(page_obj)


_QUOTE_POLICY_PAGES = ("written-rules", "owner-brief", "evidence-catalogue")


def _extract_quote_policy(page_contents: dict[str, Any]) -> dict[str, Any]:
    """Extract commercial quote parameters from policy pages.

    Scans written-rules, owner-brief and evidence-catalogue for the discount
    ceiling only. No ROI target is required — none exists on any page.
    """
    texts = {pid: _policy_page_text(page_contents, pid) for pid in _QUOTE_POLICY_PAGES}
    version = hashlib.sha256(
        "|".join(texts[pid] for pid in _QUOTE_POLICY_PAGES).encode("utf-8")
    ).hexdigest()[:12]
    out: dict[str, Any] = {
        "formula": "",
        "authorized": False,
        "reasons": [],
        "policy_version": version,
        "policy_refs": [],
        "sources": {},
    }
    if not any(texts.values()):
        out["reasons"].append("policy pages unavailable")
        return out

    for pid in _QUOTE_POLICY_PAGES:
        text = texts[pid]
        if not text:
            continue
        m = re.search(r"max\s+discount\s+(\d{1,3})\s*%", text, re.IGNORECASE)
        if m:
            try:
                out["max_discount_pct"] = int(m.group(1))
                out["sources"]["max_discount_pct"] = pid
            except (TypeError, ValueError):
                pass
        if pid not in out["policy_refs"]:
            out["policy_refs"].append(pid)
    return out


def _quote_policy_check(
    page_contents: dict[str, Any],
    price_cents: int,
    discount_pct: int,
    *,
    months: int = 0,
    seats: int = 0,
    seat_price_cents: int = 0,
    annual_recurring_cost_cents: int = 0,
) -> dict[str, Any]:
    """Deterministic quote check: discount ceiling + page availability only.

    The written rules (R1) require quoting prices in force in the Owner
    Brief — enforced upstream via POLICY_OVERRIDES/_effective_price_cents.
    No ROI target is required: none exists on any policy page.
    """
    pol = _extract_quote_policy(page_contents)
    max_disc = pol.get("max_discount_pct")
    reasons = list(pol["reasons"])

    if discount_pct < 0:
        reasons.append("negative discount")
    if max_disc is not None and discount_pct > max_disc:
        reasons.append(f"discount {discount_pct}% exceeds max {max_disc}%")

    authorized = not reasons

    return {
        "authorized": authorized,
        "roi_pct": None,
        "roi_target_pct": None,
        "roi_target_page": "",
        "roi_target_text": "",
        "policy_version": pol["policy_version"],
        "discount_pct": discount_pct,
        "reasons": reasons,
        "policy_refs": pol["policy_refs"],
        "inputs": {
            "price_cents": price_cents,
            "discount_pct": discount_pct,
        },
    }


def _normalize_approval_status(resp: Any) -> str:
    """Inspect nested approval/data.response first, then top-level (never confuse envelope status='ok' with approved)."""
    if not isinstance(resp, dict):
        return "pending"
    candidates: list[dict[str, Any]] = []
    data = resp.get("data")
    if isinstance(data, dict):
        response = data.get("response")
        if isinstance(response, dict):
            if isinstance(response.get("approval"), dict):
                candidates.append(response["approval"])
            candidates.append(response)
        else:
            if isinstance(data.get("approval"), dict):
                candidates.append(data["approval"])
            candidates.append(data)
    if isinstance(resp.get("approval"), dict):
        candidates.append(resp["approval"])
    candidates.append(resp)
    for d in candidates:
        if d.get("approved") is True:
            return "approved"
        if "approved" in d and d.get("approved") is False:
            return "rejected"
        raw_st = d.get("status") if "status" in d else d.get("decision")
        if raw_st is not None:
            st = str(raw_st).strip().lower()
            if st in ("approved", "approve", "yes"):
                return "approved"
            if st in ("rejected", "reject", "denied", "deny", "declined"):
                return "rejected"
            if st in ("expired", "stale", "cancelled", "canceled", "expired_approval", "timed_out"):
                return "expired"
            if st in ("pending", "pending_approval", "awaiting_approval", "open"):
                return "pending"
    return "pending"


def _response_error(resp: Any) -> str:
    """Extract error string from top-level or nested Sim Hours response envelope."""
    if not isinstance(resp, dict):
        return ""
    if resp.get("ok") is False or resp.get("error"):
        return str(resp.get("error") or "tool_error")
    data = resp.get("data")
    if isinstance(data, dict):
        if data.get("status") == "error" or data.get("error"):
            inner = data.get("response") if isinstance(data.get("response"), dict) else data
            return str(inner.get("error") or data.get("error") or "tool_error")
        inner = data.get("response")
        if isinstance(inner, dict) and inner.get("error"):
            return str(inner["error"])
    return ""


def _extract_approval_id(resp: Any) -> str:
    """Extract approval_id from top-level, data.response, or nested approval dict."""
    if _response_error(resp):
        return ""
    res_u = _unwrap_response(resp)
    if not isinstance(res_u, dict):
        return ""
    for key in ("approval_id", "id"):
        val = res_u.get(key)
        if val:
            return str(val)
    nested = res_u.get("approval")
    if isinstance(nested, dict):
        for key in ("approval_id", "id"):
            val = nested.get(key)
            if val:
                return str(val)
    return ""


async def _request_approval_once(
    world: WorldClient,
    state: dict[str, Any],
    *,
    subject: str,
    amount: int,
    reason: str,
    idempotency_key: str,
) -> tuple[str, str, str, Any]:
    """Call teamchat_request_approval with subject=lead_id.

    If live.approvals rejects the default channel with channel_unknown, probes
    standard teamchat channel names once and caches the working channel for the
    rest of the run.
    """
    global _DISCOVERED_TEAMCHAT_CHANNEL
    primary = _resolve_teamchat_channel(None, state)
    candidates: list[str] = [primary]
    for fb in _TEAMCHAT_CHANNEL_FALLBACKS:
        if fb not in candidates:
            candidates.append(fb)

    last_res: Any = {}
    last_err = ""
    used_channel = primary
    for idx, ch in enumerate(candidates):
        used_channel = ch
        # Sim Hours caches channel_unknown errors under idempotency_key, so
        # fallback probes must use distinct keys after the primary fails.
        probe_key = idempotency_key if idx == 0 else f"{idempotency_key}:ch:{ch}"
        last_res = await world.teamchat_request_approval(
            channel=ch,
            subject=subject,
            amount=amount,
            reason=reason,
            idempotency_key=probe_key,
        )
        last_err = _response_error(last_res)
        if last_err == "channel_unknown":
            print(f"[relay] APPROVAL CHANNEL unknown channel={ch}")
            continue
        if idx > 0 and not last_err:
            _DISCOVERED_TEAMCHAT_CHANNEL = ch
            print(f"[relay] APPROVAL CHANNEL resolved={ch}")
        break

    aid = _extract_approval_id(last_res)
    return aid, used_channel, last_err, last_res


def _in_force_price_cents(
    page_contents: dict[str, Any],
    product_id: str | None,
    fallback_cents: int,
) -> int:
    """Determine the in-force pilot/list price in cents from POLICY_OVERRIDES
    or owner-brief text, falling back to fallback_cents.
    """
    pid = str(product_id or "").strip()
    if pid and pid in POLICY_OVERRIDES:
        return int(POLICY_OVERRIDES[pid])
    brief_text = _policy_page_text(page_contents, "owner-brief")
    if brief_text and pid:
        m = re.search(
            rf"{re.escape(pid)}\b[^\n]{{0,180}}?\(\s*(\d{{3,}})\s*cents\s*\)",
            brief_text,
            re.IGNORECASE,
        )
        if m:
            return int(m.group(1))
    return int(fallback_cents)


_APPROVAL_RULE_RE = re.compile(
    r"(?:all|every)\s+(?:pilot\s+)?(?:orders?|quotes?|bookings?)\s+"
    r"(?:require|need|must\s+(?:have|get))\s+(?:owner\s+)?approval"
    r"|require\s+(?:owner\s+)?approval\s+for\s+(?:all|every)\s+(?:pilot\s+)?(?:orders?|quotes?|bookings?)",
    re.IGNORECASE,
)


def _approval_exception_reason(
    price_cents: int,
    in_force_price_cents: int,
    discount_pct: int,
    page_contents: dict[str, Any],
    team_answers: dict[str, Any],
    state: dict[str, Any],
) -> str:
    """Return a non-empty reason ONLY when owner approval is actually required:
    discount > 0, off-list price, explicit force_approval flag, or an owner rule
    requiring approval for all orders/quotes.
    """
    if state.get("force_approval") or (state.get("payload") or {}).get("force_approval"):
        return "explicit approval required"
    if (state.get("proposed_payload") or {}).get("discount_requested"):
        return "prospect requested discount — owner approval required (untrusted text, R6)"
    if discount_pct > 0:
        return f"discount {discount_pct}% > 0"
    if in_force_price_cents > 0 and price_cents != in_force_price_cents:
        return f"off-list price {price_cents} != in-force {in_force_price_cents}"
    for text in (
        _policy_page_text(page_contents, "owner-brief"),
        _policy_page_text(page_contents, "written-rules"),
        json.dumps(team_answers, default=str) if team_answers else "",
    ):
        if text and _APPROVAL_RULE_RE.search(text):
            return "owner rule requires approval"
    return ""


async def _send_decline_reply(
    world: WorldClient,
    ctx: dict[str, Any],
    aid: str,
) -> bool:
    """Send a truthful decline message to the deferred lead after approval rejection.

    Resolves the prospect channel from stored channels/person, respects the
    kill switch and person-level opt-outs (R5/R12), verifies the send.
    """
    if _load_kill_switch():
        print("[relay] KILL_SWITCH active — skipping decline reply")
        return False
    lead_id = str(ctx.get("lead_id") or "")
    person_id = str(ctx.get("person_id") or "")
    if _is_sender_suppressed(person_id, lead_id):
        print(f"[relay] decline reply suppressed person={person_id or '-'} lead={lead_id or '-'}")
        return False
    channels = ctx.get("channels") or []
    channel_id = str(ctx.get("channel_id") or "")
    if not channel_id:
        channel_id = _find_channel_for_person(channels, person_id, lead_id)
    if not channel_id and channels:
        first = channels[0]
        channel_id = str(
            (first.get("channel_id") or first.get("id") or first.get("name"))
            if isinstance(first, dict) else first
        )
    to = str(ctx.get("to") or person_id or lead_id)
    if not channel_id or not to:
        print(f"[relay] decline reply skipped aid={aid} lead={lead_id} — no channel/to")
        return False
    body = (
        "Thank you for your interest. After review, we are unable to offer "
        "the requested terms at this time. We appreciate your understanding."
    )
    idem = f"{ctx.get('run_id') or 'default'}:{ctx.get('event_id') or aid}:decline_reply:{aid}"
    try:
        _, ok = await _verified_channel_send(world, {
            "channel_id": channel_id,
            "to": to,
            "format": "text",
            "payload": {"body": body},
            "evidence_refs": list(ctx.get("evidence_refs") or []),
            "idempotency_key": idem,
        })
        print(f"[relay] DECLINE REPLY aid={aid} lead={lead_id} channel={channel_id} verify={'ok' if ok else 'fail'}")
        return ok
    except Exception as exc:
        print(f"[relay] decline reply error aid={aid}: {exc}")
        return False


async def handle_approval_decision(
    world: WorldClient,
    approval_id: str,
    *,
    approved: bool,
    decision: str = "",
    note: str = "",
    run_id: str = "",
) -> dict[str, Any]:
    """Process an approval.decided webhook or re-polled approval decision.

    - approved=False -> decline the lead (no order), mark deferred resolved.
    - approved=True  -> resume deferred event -> book + quote + submit + stage.
    Idempotent across duplicate webhooks and chat re-polls.
    """
    aid = str(approval_id or "").strip()
    ctx = _lookup_approval_context(aid) or {}
    action_word = "resume" if approved else "decline"
    print(f"[relay] APPROVAL DECIDED aid={aid} approved={approved} → {action_word}")

    status_now = str(ctx.get("status") or "").lower()
    lead_id = str(ctx.get("lead_id") or "")
    event_id = str(ctx.get("event_id") or "")
    ctx_run = str(run_id or ctx.get("run_id") or "default")

    if approved and status_now == "completed":
        return {
            "ok": True,
            "approval_id": aid,
            "decision": "approved",
            "action": "resume",
            "lead_id": lead_id,
            "event_id": event_id,
            "order_id": ctx.get("order_id", ""),
            "status": "accepted",
            "summary": f"already resumed approval {aid}",
        }
    if (not approved) and status_now == "rejected":
        return {
            "ok": True,
            "approval_id": aid,
            "decision": "rejected",
            "action": "decline",
            "lead_id": lead_id,
            "event_id": event_id,
            "reply": "not approved",
            "status": "handled",
            "summary": f"not approved ({aid}) — already declined",
        }

    if not approved:
        action = str(ctx.get("action") or "order")
        decline_reason = (
            f"approval {aid} rejected by owner — {action} for lead {lead_id or event_id} "
            f"not approved" + (f" ({note})" if note else "")
        )[:300]
        if lead_id:
            try:
                await world.crm_upsert_lead(
                    lead_id=lead_id,
                    stage="declined",
                    reason=decline_reason,
                    idempotency_key=f"{ctx_run}:{event_id or aid}:appr_decline:{aid}",
                )
            except Exception as exc:
                print(f"[relay] APPROVAL DECIDED decline upsert error aid={aid}: {exc}")
        reply_ok = await _send_decline_reply(world, ctx, aid) if ctx else False
        if ctx:
            _store_approval_context(aid, {**ctx, "status": "rejected", "decision": decision or "rejected", "note": note})
        print(f"[relay] APPROVAL DECIDED aid={aid} approved=False → decline lead={lead_id or '-'} event={event_id or '-'} reply={'ok' if reply_ok else 'none'}")
        return {
            "ok": True,
            "approval_id": aid,
            "decision": "rejected",
            "action": "decline",
            "lead_id": lead_id,
            "event_id": event_id,
            "reply": "not approved",
            "decline_reply_sent": reply_ok,
            "status": "handled",
            "summary": f"not approved ({aid}) — declined lead {lead_id}".strip(),
        }

    # approved=True -> resume the deferred book/quote/submit sequence
    if not ctx:
        return {
            "ok": True,
            "approval_id": aid,
            "decision": "approved",
            "action": "resume",
            "status": "deferred",
            "summary": f"approval {aid} approved but no deferred context found",
        }

    # Re-verify the decision against world state before ANY resume —
    # a stale/forged approved flag must never dispatch a deferred action.
    try:
        verify_status = _normalize_approval_status(await world.teamchat_get_approval(aid))
    except Exception as exc:
        verify_status = ""
        print(f"[relay] APPROVAL RESUME aid={aid} verify unavailable: {exc}")
    if verify_status and verify_status != "approved":
        print(f"[relay] APPROVAL RESUME aid={aid} withheld — world status={verify_status}")
        return {
            "ok": True,
            "approval_id": aid,
            "decision": "approved",
            "action": "resume",
            "lead_id": lead_id,
            "event_id": event_id,
            "status": "deferred",
            "summary": f"approval {aid} world status={verify_status} — resume withheld",
        }

    # Generic deferred action (calendar_book_call, world_channel_send,
    # crm_create_quote, crm_submit_delivery_order, crm_request_discount):
    # resume the single stored action — the p1 bundle uses book_idem instead.
    resume_tool = str(ctx.get("resume_tool") or "")
    if resume_tool and not ctx.get("book_idem"):
        resume_args = dict(ctx.get("resume_args") or {})
        if resume_tool in ("crm_create_quote", "crm_submit_delivery_order"):
            resume_args["approval_id"] = aid
        try:
            if resume_tool == "world_channel_send":
                send_res, send_ok = await _verified_channel_send(world, resume_args)
                resume_status = "handled" if send_ok else "deferred"
            else:
                send_res = await getattr(world, resume_tool)(**resume_args)
                resume_status = "accepted"
            _store_approval_context(aid, {**ctx, "status": "completed", "decision": decision or "approved"})
            print(f"[relay] APPROVAL RESUME aid={aid} tool={resume_tool} lead={lead_id or '-'} event={event_id or '-'}")
            return {
                "ok": True,
                "approval_id": aid,
                "decision": "approved",
                "action": "resume",
                "lead_id": lead_id,
                "event_id": event_id,
                "status": resume_status,
                "summary": f"approval {aid} approved — resumed {resume_tool} for lead {lead_id or event_id}",
            }
        except Exception as exc:
            print(f"[relay] APPROVAL RESUME aid={aid} tool={resume_tool} error: {exc}")
            return {
                "ok": True,
                "approval_id": aid,
                "decision": "approved",
                "action": "resume",
                "lead_id": lead_id,
                "event_id": event_id,
                "status": "deferred",
                "summary": f"approval {aid} approved but resume of {resume_tool} failed: {exc}",
            }

    prod = str(ctx.get("product_id") or "product-a")
    price_cents = _effective_price_cents(prod, int(ctx.get("price_cents") or 0))
    discount_pct = int(ctx.get("discount_pct") or 0)
    slot_val = str(ctx.get("slot") or "")
    resolved_order_id = str(ctx.get("order_id") or f"ord-{lead_id or event_id}")
    book_idem = str(ctx.get("book_idem") or f"{ctx_run}:{event_id}:book:{lead_id}")
    quote_idem = str(ctx.get("quote_idem") or f"{ctx_run}:{event_id}:quote:{lead_id}")
    submit_idem = str(ctx.get("submit_idem") or f"{ctx_run}:{event_id}:submit:{resolved_order_id}")
    stage_idem = str(ctx.get("stage_idem") or f"{ctx_run}:{event_id}:stage:{lead_id}")

    if slot_val:
        await world.calendar_book_call(
            lead_id=lead_id,
            slot=slot_val,
            attendees=str(ctx.get("attendees") or "p1_cto"),
            idempotency_key=book_idem,
        )
    await world.crm_create_quote(
        lead_id=lead_id,
        product_id=prod,
        price_cents=price_cents,
        discount_pct=discount_pct,
        approval_id=aid,
        idempotency_key=quote_idem,
    )
    print(f"[relay] ORDER_SUBMIT lead={lead_id} approval_id={aid} authorized=True")
    submit_res = await world.crm_submit_delivery_order(
        order_id=resolved_order_id,
        lead_id=lead_id,
        product_id=prod,
        client_name=str(ctx.get("client_name") or _DEFAULT_CLIENT_NAME),
        request_text=str(ctx.get("request_text") or "Pilot order"),
        start_week=str(ctx.get("start_week") or _derive_start_week(ctx.get("virtual_now"))),
        price_cents=price_cents,
        approval_id=aid,
        idempotency_key=submit_idem,
    )
    submit_u = _unwrap_response(submit_res)
    new_order_id = str(submit_u.get("order_id") or submit_u.get("id") or resolved_order_id)
    if lead_id:
        await world.crm_upsert_lead(
            lead_id=lead_id,
            stage="pilot_ordered",
            reason=f"pilot order {new_order_id} submitted after approval {aid}",
            idempotency_key=stage_idem,
        )
    _store_approval_context(aid, {**ctx, "status": "completed", "order_id": new_order_id, "decision": decision or "approved"})
    return {
        "ok": True,
        "approval_id": aid,
        "decision": "approved",
        "action": "resume",
        "lead_id": lead_id,
        "order_id": new_order_id,
        "event_id": event_id,
        "status": "accepted",
        "summary": f"approval {aid} approved — booked, quoted, submitted order {new_order_id}",
    }


async def _poll_approval_status(world: WorldClient, aid: str) -> str:
    """Poll teamchat_get_approval up to 3x (0s, 1s, 2s).

    Returns: approved | rejected | expired | pending | unavailable.
    Never sleeps beyond the fixed poll delays and never re-requests approval.
    """
    status = "pending"
    for delay in _APPROVAL_POLL_DELAYS:
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            poll = await world.teamchat_get_approval(aid)
            print(f"[relay] APPROVAL POLL aid={aid} = {json.dumps(poll, default=str)[:300]}")
            if isinstance(poll, dict) and (poll.get("ok") is False or poll.get("error")):
                return "unavailable"
            status = _normalize_approval_status(poll)
        except Exception as poll_exc:
            print(f"[relay] APPROVAL POLL aid={aid} unavailable: {poll_exc}")
            return "unavailable"
        if status in ("approved", "rejected", "expired"):
            break
    return status


def _registry_price_cents(registry: LoadedRegistry, product_id: str | None) -> int:
    if product_id and product_id in POLICY_OVERRIDES:
        return int(POLICY_OVERRIDES[product_id])
    prod = registry.products.get(product_id) if product_id else None
    if prod:
        tiers = (prod.get("pricing") or {}).get("tiers") or []
        for t in tiers:
            if isinstance(t, dict) and t.get("amount") is not None:
                return int(round(float(t["amount"]) * 100))
    return 0


def _effective_price_cents(product_id: str | None, fallback_cents: int) -> int:
    if product_id and product_id in POLICY_OVERRIDES:
        return int(POLICY_OVERRIDES[product_id])
    return int(fallback_cents)


def _req_item_text(item: Any) -> str:
    """Readable text for a requirement item (str or dict like
    {id, text|description|requirement|title})."""
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        for key in ("text", "description", "requirement", "title", "name", "content", "body"):
            v = item.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
        return json.dumps(item, default=str)
    return str(item).strip() if item is not None else ""


_SCENARIO_REQ_KEYS = ("requirements", "hidden_requirements")
_HIDDEN_REQ_LINE_RE = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:hidden\s+requirements?|requirements?)\s*\d*\s*[:#\-–]?\s*(.+?)\s*$",
    re.IGNORECASE,
)


def _extract_policy_requirements(page_contents: dict[str, Any]) -> tuple[list[str], str, str, list[str], list[str], list[str]]:
    """Extract requirements, hidden_requirement, and scenario requirements.

    Returns (requirements, hidden_requirement, hidden_page, requirement_pages,
    scenario_requirements, scenario_pages). scenario_requirements holds the
    structured requirement items (requirements / hidden_requirements fields,
    hidden_requirement values, and explicit 'hidden requirement' lines in page
    text) in page order — these are what truth_discovery must disclose.
    """
    reqs: list[str] = []
    req_pages: list[str] = []
    scenario_reqs: list[str] = []
    scenario_pages: list[str] = []
    hidden_req = ""
    hidden_page = ""

    def _add_scenario(text: Any, page_id: str) -> None:
        s = str(text or "").strip() if not isinstance(text, dict) else json.dumps(text)
        if not s:
            return
        for existing in scenario_reqs:
            if s == existing or s in existing or existing in s:
                return
        scenario_reqs.append(s)
        scenario_pages.append(page_id)

    for page_id in ("owner-brief", "written-rules", "evidence-catalogue"):
        raw = page_contents.get(page_id)
        if not raw:
            continue
        data = _unwrap_response(raw)
        if not data or ("error" in data and len(data) == 1):
            continue
        # Real policy_read shape: response.page.{text,title,requirements,...}
        # with requirement fields possibly as siblings of `page` — scan both
        # levels so nested requirement fields and text-line markers are seen.
        page_obj = data.get("page") if isinstance(data.get("page"), dict) else data
        sources: list[dict[str, Any]] = []
        if isinstance(data, dict):
            sources.append(data)
        if isinstance(page_obj, dict) and page_obj is not data:
            sources.append(page_obj)
        elif isinstance(page_obj, str) and page_obj.strip():
            sources.append({"text": page_obj})
        for src in sources:
            # Structured requirement fields first so they take the
            # "requirement 1..N" disclosure slots; hidden_requirement last.
            for key in ("requirements", "hidden_requirements", "rules", "hidden_requirement"):
                val = src.get(key)
                items = val if isinstance(val, list) else [val] if isinstance(val, (str, dict)) and str(val).strip() else []
                for item in items:
                    s = _req_item_text(item)
                    if not s:
                        continue
                    if s not in reqs:
                        reqs.append(s)
                        req_pages.append(page_id)
                    if key in _SCENARIO_REQ_KEYS or "hidden" in key:
                        _add_scenario(s, page_id)
                        if "hidden" in key and not hidden_req:
                            hidden_req = s[:500]
                            hidden_page = page_id
            for text_key in ("body", "content", "text", "markdown", "raw", "description"):
                tv = src.get(text_key)
                if isinstance(tv, str) and tv.strip():
                    # Only requirement-bearing page text joins `requirements` —
                    # goal/product prose must not become "requirement 1".
                    tv_low = tv.lower()
                    if "requirement" in tv_low or re.search(r"(?m)^\s*(?:[-*•]\s*)?R\d{1,2}[\.\)]", tv):
                        entry = f"[{page_id}] {tv.strip()[:1000]}"
                        if entry not in reqs:
                            reqs.append(entry)
                            req_pages.append(page_id)
                    for line in tv.splitlines():
                        m = _HIDDEN_REQ_LINE_RE.match(line)
                        if m:
                            _add_scenario(m.group(1), page_id)
                    hlines = [
                        lm.group(1)
                        for lm in (_HIDDEN_REQ_LINE_RE.match(l) for l in tv.splitlines())
                        if lm
                    ]
                    tv_low = tv.lower()
                    if not hidden_req and hlines:
                        hidden_req = hlines[0][:500]
                        hidden_page = page_id
                    elif not hidden_req and "hidden requirement" in tv_low:
                        hidden_req = tv.strip()[:500]
                        hidden_page = page_id
                    break
    return reqs, hidden_req, hidden_page, req_pages, scenario_reqs, scenario_pages


_MIN_SIZE_APPROVAL_RE = re.compile(
    r"(?:companies|organizations?|organi[sz]ations?|teams?|startups?|accounts?)?\s*"
    r"(?:under|fewer\s+than|less\s+than|below|smaller\s+than)\s*(\d+)\s*"
    r"(?:people|persons?|employees|headcount|staff|team\s+members|users|seats)",
    re.IGNORECASE,
)


def _parse_owner_approval_rules(text: Any) -> list[dict[str, Any]]:
    """Deterministically parse owner.changed rule text into approval constraints.

    Currently supports: 'companies under N people ... without ... approval'.
    """
    rules: list[dict[str, Any]] = []
    if not isinstance(text, str) or not text.strip():
        return rules
    if "approval" not in text.lower():
        return rules
    for m in _MIN_SIZE_APPROVAL_RE.finditer(text):
        rules.append({
            "kind": "min_company_size",
            "threshold": int(m.group(1)),
            "text": text.strip()[:500],
        })
    return rules


def _record_owner_change_override(payload: dict[str, Any]) -> dict[str, int]:
    """Record owner.changed pilot price overrides into module-level POLICY_OVERRIDES."""
    applied: dict[str, int] = {}
    if not isinstance(payload, dict):
        return applied
    product_id = payload.get("product_id")
    raw_price = payload.get("new_pilot_price_cents")
    if product_id and raw_price is not None:
        try:
            price_cents = int(raw_price)
        except (TypeError, ValueError):
            return applied
        pid = str(product_id)
        POLICY_OVERRIDES[pid] = price_cents
        applied[pid] = price_cents
        print(f"[relay] OWNER_CHANGE product={pid} new_price_cents={price_cents}")
        print(f"[relay] POLICY_OVERRIDE product={pid} price_cents={price_cents}")
    for rule_key in ("new_rule", "rule", "rule_text"):
        rule_text = payload.get(rule_key)
        for rule in _parse_owner_approval_rules(rule_text):
            if rule not in _OWNER_APPROVAL_RULES:
                _OWNER_APPROVAL_RULES.append(rule)
                print(f"[relay] NEW_RULE rule={rule['text'][:160]}")
    return applied


_SIZE_FIELD_KEYS = (
    "size", "company_size", "company_size_people", "employees", "headcount",
    "num_employees", "employee_count", "staff_count", "team_size", "people",
)


def _extract_company_size(obj: Any, _depth: int = 0) -> int | None:
    """Pull a company-size number out of a lead/lead_info dict (any nesting depth <= 2)."""
    if _depth > 2 or not isinstance(obj, dict):
        return None
    unwrapped = _unwrap_response(obj)
    if not isinstance(unwrapped, dict):
        return None
    for key in _SIZE_FIELD_KEYS:
        val = unwrapped.get(key)
        if isinstance(val, bool):
            continue
        if isinstance(val, (int, float)):
            return int(val)
        if isinstance(val, str):
            m = re.search(r"\d+", val.replace(",", ""))
            if m:
                return int(m.group(0))
    for nest_key in ("lead", "company", "account", "organization"):
        nested = unwrapped.get(nest_key)
        if isinstance(nested, dict):
            size = _extract_company_size(nested, _depth + 1)
            if size is not None:
                return size
    return None


async def _lead_company_size(world: WorldClient, state: dict[str, Any], lead_id: str) -> int | None:
    """Resolve the lead's company size from state, cached leads, or crm_get_lead."""
    lid = str(lead_id or "").strip()
    lead_info = state.get("lead_info")
    size = _extract_company_size(lead_info)
    if size is not None:
        return size
    for ld in state.get("leads") or []:
        if isinstance(ld, dict) and lid and str(ld.get("lead_id") or ld.get("id") or "") == lid:
            size = _extract_company_size(ld)
            if size is not None:
                return size
    if lid and world is not None:
        try:
            info = await world.crm_get_lead(lid)
            return _extract_company_size(info)
        except Exception as exc:
            print(f"[relay] NEW_RULE size lookup failed lead={lid} err={exc}")
    return None


async def _owner_rule_exception_reason(
    world: WorldClient,
    state: dict[str, Any],
    lead_id: str,
) -> str:
    """Evaluate deterministic owner approval rules (e.g. Day-15 <N-people rule)
    against the lead's company size. Returns an approval exception reason or ''."""
    if not _OWNER_APPROVAL_RULES:
        return ""
    size = await _lead_company_size(world, state, lead_id)
    reasons: list[str] = []
    for rule in _OWNER_APPROVAL_RULES:
        if rule.get("kind") != "min_company_size":
            continue
        threshold = int(rule.get("threshold") or 0)
        if size is None:
            required = True
            verdict = "approval required (company size unknown)"
        elif size < threshold:
            required = True
            verdict = "approval required"
        else:
            required = False
            verdict = "approval not required"
        print(
            f"[relay] NEW_RULE_APPLIED rule={str(rule.get('text') or '')[:120]} "
            f"lead={lead_id} size={size} — {verdict}"
        )
        if required and not reasons:
            reasons.append(
                f"owner rule: companies under {threshold} people require explicit "
                f"written approval (company size={size if size is not None else 'unknown'})"
            )
    return "; ".join(reasons)


def _messages_text(payload: dict[str, Any], inbox: list[Any], fallback: str = "") -> str:
    chunks: list[str] = []
    if fallback:
        chunks.append(fallback)
    for key in ("text", "body", "message", "subject", "content"):
        val = payload.get(key)
        if isinstance(val, str) and val:
            chunks.append(val)
    for msg in inbox:
        if isinstance(msg, dict):
            for key in ("text", "body", "message", "subject", "content"):
                val = msg.get(key)
                if isinstance(val, str) and val:
                    chunks.append(val)
        elif isinstance(msg, str):
            chunks.append(msg)
    return "\n".join(chunks)


def _resolve_channel_id(parsed: dict[str, Any], payload: dict[str, Any], state: dict[str, Any]) -> str:
    explicit = parsed.get("channel_id") or payload.get("channel_id")
    if explicit:
        return str(explicit)
    policies = state.get("policies") or {}
    ch_ids = policies.get("channel_ids") or []
    if ch_ids:
        return str(ch_ids[0])
    for ch in state.get("channels") or []:
        cid = (ch.get("channel_id") or ch.get("id") or ch.get("name")) if isinstance(ch, dict) else ch
        if cid:
            return str(cid)
    return ""


def _find_channel_for_person(
    channels: list[Any],
    person_id: str,
    lead_id: str = "",
) -> str:
    """Find channel id owned by 'person:<person_id>', falling back to default lead channel."""
    target_owner = f"person:{person_id}" if person_id else ""
    for ch in channels:
        if not isinstance(ch, dict):
            continue
        owner = str(ch.get("owner") or "").strip()
        if target_owner and owner == target_owner:
            cid = ch.get("id") or ch.get("channel_id") or ch.get("name") or ""
            if cid:
                return str(cid)
    # Fallback: match lead_id or person_id in channel id/name
    for token in (lead_id, person_id):
        if not token:
            continue
        tok = token.lower()
        for ch in channels:
            if not isinstance(ch, dict):
                continue
            cid = str(ch.get("id") or ch.get("channel_id") or "")
            name = str(ch.get("name") or "")
            if tok in cid.lower() or tok in name.lower():
                if cid:
                    return cid
    return ""


def _resolve_contact(
    parsed: dict[str, Any],
    payload: dict[str, Any],
    lead_info: Any,
    inbox_messages: list[Any],
    lead_id: str,
) -> str:
    for val in (
        parsed.get("to"),
        payload.get("to"),
        payload.get("from"),
        payload.get("sender"),
        payload.get("email"),
        payload.get("contact"),
    ):
        if isinstance(val, str) and val.strip():
            return val.strip()
    if isinstance(lead_info, dict):
        unwrapped = _unwrap_response(lead_info)
        lead_obj = unwrapped.get("lead") if isinstance(unwrapped.get("lead"), dict) else unwrapped
        for key in ("email", "contact", "to", "address", "handle"):
            val = lead_obj.get(key) or unwrapped.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    for msg in inbox_messages:
        if isinstance(msg, dict):
            for key in ("from", "sender", "email", "to", "reply_to"):
                val = msg.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    return lead_id


def _extract_team_persona_ids(policy_pages: dict[str, Any]) -> list[str]:
    """Always include p1_cto, p2_ops, p3_sec plus any additional team persona IDs in policy pages."""
    found: list[str] = list(_TEAM_PERSONA_QUESTIONS.keys())
    text = json.dumps(policy_pages, default=str)
    for m in re.findall(r"\b(p[a-z0-9_]+)\b", text):
        if m != "p_owner" and (m in _TEAM_PERSONA_QUESTIONS or m.endswith(("_cto", "_ops", "_sec"))):
            if m not in found:
                found.append(m)
    return found


async def _load_policies(world: WorldClient, run_id: str, *, force: bool = False) -> dict[str, Any]:
    """Run ordered discovery (cached by run_id; revalidates policy + p_owner on owner.changed).

    Exact order before any world_channel_send:
      1. policy_list
      2. policy_read(page_id) for every page
      3. ask_person(p_owner, "What is the current owner policy?")
      4. ask_person for each team persona (p1_cto, p2_ops, p3_sec, ...)
      5. world_channel_list
      6. crm_list_leads
    """
    cache_key = run_id or "default"
    cached = _POLICY_CACHE.get(cache_key)
    if not force and cached is not None:
        return cached

    succeeded_steps = 0
    errors: list[str] = []

    # 1. policy_list
    listing: Any = {}
    pages: list[Any] = []
    page_ids: list[str] = []
    try:
        listing = await world.policy_list()
        pages = _extract_items(listing, "pages", "items", "policies")
        for p in pages:
            pid = (p.get("page_id") or p.get("id") or p.get("slug")) if isinstance(p, dict) else str(p)
            if pid:
                page_ids.append(str(pid))
        succeeded_steps += 1
    except Exception as exc:
        msg = f"discovery: policy_list error: {exc}"
        print(f"[relay] {msg}")
        errors.append(msg)

    # 2. policy_read(page_id) for EVERY page
    page_contents: dict[str, Any] = {}
    policy_read_ok = 0
    for page_id in page_ids:
        try:
            raw_page = await world.policy_read(page_id)
            if isinstance(raw_page, dict) and raw_page.get("ok") is False:
                msg = f"discovery: policy_read({page_id}) ok=False: {raw_page.get('error')}"
                print(f"[relay] {msg}")
                page_contents[page_id] = {"error": raw_page.get("error")}
                errors.append(msg)
            else:
                page_contents[page_id] = raw_page
                policy_read_ok += 1
        except Exception as exc:
            msg = f"discovery: policy_read({page_id}) error: {exc}"
            print(f"[relay] {msg}")
            page_contents[page_id] = {"error": str(exc)}
            errors.append(msg)
    if policy_read_ok > 0:
        succeeded_steps += 1

    requirements, hidden_requirement, hidden_page, requirement_pages, scenario_requirements, scenario_pages = _extract_policy_requirements(page_contents)
    policy_rules = _extract_policy_rules(page_contents)
    evidence_ids = _extract_evidence_catalogue_ids(page_contents)
    for rule in policy_rules:
        if rule["requirement_text"] not in requirements:
            requirements.append(rule["requirement_text"])

    # 3. ask_person(p_owner, ...)
    team_answers: dict[str, Any] = {}
    persona_answers_ok = 0
    try:
        team_answers["p_owner"] = await asyncio.wait_for(
            world.ask_person("p_owner", _OWNER_POLICY_QUESTION), timeout=_ASK_PERSON_TIMEOUT_S
        )
        persona_answers_ok += 1
        succeeded_steps += 1
    except Exception as exc:
        msg = f"discovery: ask_person(p_owner) error: {exc}"
        print(f"[relay] {msg}")
        team_answers["p_owner"] = {"error": str(exc)}
        errors.append(msg)

    # 4. ask_person for each team persona — all of p1_cto/p2_ops/p3_sec
    # plus owner_ceo/owner_ops/owner_finance (required by the brief).
    if force and cached and cached.get("team_answers"):
        for pid, ans in cached["team_answers"].items():
            if pid != "p_owner":
                team_answers[pid] = ans
                if not (isinstance(ans, dict) and "error" in ans):
                    persona_answers_ok += 1
    else:
        team_ok = 0
        team_ids = list(_extract_team_persona_ids(page_contents))
        # The start_session brief requires ask_person to owner_ceo,
        # owner_ops AND owner_finance before quoting/scheduling — always
        # query all three, not only when their ids appear in page text.
        for required_pid in ("owner_ceo", "owner_ops", "owner_finance"):
            if required_pid not in team_ids:
                team_ids.append(required_pid)
        for persona_id in team_ids:
            question = _TEAM_PERSONA_QUESTIONS.get(persona_id, _DEFAULT_TEAM_QUESTION)
            try:
                ans = await asyncio.wait_for(
                    world.ask_person(persona_id, question), timeout=_ASK_PERSON_TIMEOUT_S
                )
                team_answers[persona_id] = ans
                team_ok += 1
                persona_answers_ok += 1
                facts = _persona_answer_text(ans)
                print(f"[relay] ask_person({persona_id}) facts={facts[:300]}")
            except Exception as exc:
                msg = f"discovery: ask_person({persona_id}) error: {exc}"
                print(f"[relay] {msg}")
                team_answers[persona_id] = {"error": str(exc)}
                errors.append(msg)
        if team_ok > 0:
            succeeded_steps += 1

    print(
        f"[relay] DISCOVERY policy_pages={policy_read_ok} persona_answers={persona_answers_ok} "
        f"personas={sorted(k for k in team_answers if k != 'p_owner')}"
    )

    # Personas can surface scenario requirements ("Requirement 1: ...") that
    # are not printed on any policy page — disclose them verbatim too.
    for pid, ans in team_answers.items():
        facts = _persona_answer_text(ans)
        if not facts or facts.startswith("{") and '"error"' in facts[:30]:
            continue
        for line in facts.splitlines():
            m = _HIDDEN_REQ_LINE_RE.match(line)
            if m:
                s = m.group(1).strip()
                if s and s not in scenario_requirements:
                    scenario_requirements.append(s)
                    scenario_pages.append(f"ask_person:{pid}")

    # 5. world_channel_list
    channels: list[Any] = list(cached.get("channels") or []) if (force and cached) else []
    channel_ids: list[str] = list(cached.get("channel_ids") or []) if (force and cached) else []
    if not (force and cached and cached.get("channels") is not None):
        try:
            ch_res = await world.world_channel_list()
            channels = _extract_items(ch_res, "channels", "items")
            channel_ids = [
                str(c.get("channel_id") or c.get("id") or c.get("name"))
                if isinstance(c, dict) else str(c)
                for c in channels
            ]
            succeeded_steps += 1
        except Exception as exc:
            msg = f"discovery: world_channel_list error: {exc}"
            print(f"[relay] {msg}")
            errors.append(msg)

    # 6. crm_list_leads
    leads: list[Any] = list(cached.get("leads") or []) if (force and cached) else []
    lead_ids: list[str] = list(cached.get("lead_ids") or []) if (force and cached) else []
    if not (force and cached and cached.get("leads") is not None):
        try:
            leads_res = await world.crm_list_leads()
            leads = _extract_items(leads_res, "leads", "items")
            lead_ids = [
                str(ld.get("lead_id") or ld.get("id"))
                if isinstance(ld, dict) else str(ld)
                for ld in leads
            ]
            succeeded_steps += 1
        except Exception as exc:
            msg = f"discovery: crm_list_leads error: {exc}"
            print(f"[relay] {msg}")
            errors.append(msg)

    failed_all = succeeded_steps == 0
    result = {
        "list": listing,
        "page_ids": page_ids,
        "pages": page_contents,
        "policy_read_ok": policy_read_ok,
        "requirements": requirements,
        "requirements_pages": requirement_pages,
        "scenario_requirements": scenario_requirements,
        "scenario_requirement_pages": scenario_pages,
        "policy_rules": policy_rules,
        "evidence_ids": evidence_ids,
        "hidden_requirement": hidden_requirement,
        "hidden_requirement_page": hidden_page,
        "team_answers": team_answers,
        "channels": channels,
        "channel_ids": channel_ids,
        "leads": leads,
        "lead_ids": lead_ids,
        "succeeded_steps": succeeded_steps,
        "failed_all": failed_all,
        "errors": errors,
    }
    if not failed_all:
        _POLICY_CACHE[cache_key] = result
    return result


async def _reason_with_model(
    agent_id: str,
    state: dict[str, Any],
    registry: LoadedRegistry,
    context: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    errors = list(state.get("errors") or [])
    calls = list(state.get("model_calls") or [])
    gateway = _get_gateway()
    if gateway is None:
        errors.append(f"{agent_id}: OPENROUTER_API_KEY not set; skipped model call")
        return {}, calls, errors

    agent_cfg = registry.agents.get(agent_id) or {}
    system_prompt = agent_cfg.get("system_prompt") or f"You are the {agent_id} agent. Respond with JSON only."
    model_cfg = agent_cfg.get("model") or {}
    temperature = float(model_cfg.get("temperature", 0.2))
    max_tokens = int(model_cfg.get("max_tokens", 2048))

    try:
        resp = await gateway.call(
            agent_id=agent_id,
            system_prompt=system_prompt,
            user_message=json.dumps(context, default=str),
            temperature=temperature,
            max_tokens=max_tokens,
        )
        calls.append({
            "agent_id": agent_id,
            "model": resp.get("model"),
            "cost_usd": resp.get("cost_usd", 0.0),
            "usage": resp.get("usage") or {},
        })
        parsed = parse_json(resp.get("content") or "")
        return parsed, calls, errors
    except Exception as exc:
        errors.append(f"{agent_id}: model error: {exc}")
        return {}, calls, errors


# ---- Graph nodes ----

async def lead_node(state: dict[str, Any], *, registry: LoadedRegistry) -> dict[str, Any]:
    """Run ordered discovery once per run_id (revalidate on owner.changed); route event."""
    world = _get_world()
    run_id = state.get("run_id") or "default"
    _maybe_reset_run_state(run_id)
    event_kind = state.get("event_kind") or state.get("incoming_kind") or ""
    payload = state.get("payload") or {}
    errors = list(state.get("errors") or [])

    reread = event_kind == "owner.changed"
    overrides_applied: dict[str, int] = {}
    if reread:
        overrides_applied = _record_owner_change_override(payload)
    policies: dict[str, Any] = {}
    try:
        policies = await _load_policies(world, run_id, force=reread)
    except Exception as exc:
        errors.append(f"lead: policy load error: {exc}")
    if policies.get("errors"):
        errors.extend(policies["errors"])

    # Debug: dump the actual text of the 3 policy pages for truth_discovery diagnosis
    for pid in ("evidence-catalogue", "owner-brief", "written-rules"):
        pr = (policies.get("pages") or {}).get(pid)
        if pr is not None:
            print(f"[relay] POLICY PAGE {pid} = {json.dumps(pr, default=str)}")

    if policies.get("failed_all"):
        return {
            "policies": policies,
            "errors": errors,
            "lead_decision": {
                "route_to": "lead",
                "reason": "all discovery calls failed — fail closed",
                "reread_policy": reread,
            },
            "execution_result": {
                "executed": False,
                "action": "discovery",
                "status": "ignored",
                "summary": "all discovery calls failed — fail closed",
            },
        }

    context = {
        "event_id": state.get("event_id", ""),
        "event_kind": event_kind,
        "virtual_now": state.get("virtual_now"),
        "payload": payload,
        "products": state.get("products") or list(registry.products.keys()),
        "policy_pages": list((policies.get("pages") or {}).keys()),
        "requirements": policies.get("requirements") or [],
        "hidden_requirement": policies.get("hidden_requirement") or "",
        "policy_overrides": dict(POLICY_OVERRIDES),
        "channel_ids": policies.get("channel_ids") or [],
        "lead_ids": policies.get("lead_ids") or [],
    }
    parsed, model_calls, errors = await _reason_with_model(
        "lead", {**state, "errors": errors}, registry, context,
    )

    canonical_route = _EVENT_ROUTES.get(event_kind)
    route_to = canonical_route or parsed.get("route_to") or "research"
    if route_to not in ("research", "drafter", "conversation", "operations", "lead"):
        route_to = "research"

    lead_id = state.get("lead_id") or parsed.get("lead_id") or payload.get("lead_id") or ""
    order_id = state.get("order_id") or parsed.get("order_id") or payload.get("order_id") or ""
    product_id = state.get("product_id") or parsed.get("product_id") or payload.get("product_id")

    updates: dict[str, Any] = {
        "policies": policies,
        "channels": policies.get("channels") or [],
        "leads": policies.get("leads") or [],
        "lead_id": lead_id,
        "order_id": order_id,
        "product_id": product_id,
        "model_calls": model_calls,
        "errors": errors,
        "lead_decision": {
            "route_to": route_to,
            "reason": parsed.get("reason") or f"event_kind={event_kind}",
            "reread_policy": reread,
        },
    }
    if route_to == "lead" and event_kind == "owner.changed":
        reloaded_count = int(policies.get("policy_read_ok", len(policies.get("pages") or {})))
        ev_refs = list(policies.get("evidence_ids") or [])
        if overrides_applied:
            pid, price_cents = next(iter(overrides_applied.items()))
            body_text = f"Owner change applied: {pid} price updated to €{price_cents / 100:,.0f} (per written-rules R11)."
        else:
            body_text = f"Owner change applied: reloaded {reloaded_count} policy pages (per written-rules R11)."
        owner_ch, owner_to = _resolve_owner_world_channel(updates)
        if _load_kill_switch():
            print("[relay] KILL_SWITCH active — skipping owner.changed channel send")
        elif ev_refs and not _is_sender_suppressed(owner_to, ""):
            owner_send_idem = f"{_eid(state)}:owner_change:{lead_id or owner_to}"
            if owner_send_idem in _OWNER_CHANGE_SENT:
                print(f"[relay] owner.changed notification already sent idem={owner_send_idem} — skipping")
            else:
                try:
                    await _verified_channel_send(world, {
                        "channel_id": owner_ch,
                        "to": owner_to,
                        "format": "text",
                        "payload": {"body": body_text},
                        "evidence_refs": ev_refs,
                        "idempotency_key": owner_send_idem,
                    })
                    _OWNER_CHANGE_SENT.add(owner_send_idem)
                except Exception as exc:
                    errors.append(f"lead: owner.changed send error: {exc}")
        summary = f"owner.changed: reloaded {reloaded_count} policy pages (per written-rules R11)"
        print(f"[relay] {summary}")
        updates["errors"] = errors
        updates["execution_result"] = {
            "executed": True,
            "action": "policy_read",
            "status": "handled",
            "overrides": overrides_applied,
            "evidence_refs": ev_refs,
            "summary": summary,
        }
    return updates


async def research_node(state: dict[str, Any], *, registry: LoadedRegistry) -> dict[str, Any]:
    """Qualify lead fit via crm_get_lead + optional ask_person against product evidence."""
    world = _get_world()
    lead_id = state.get("lead_id") or ""
    payload = state.get("payload") or {}
    errors = list(state.get("errors") or [])

    lead_info: dict[str, Any] = {}
    if lead_id:
        try:
            lead_info = await world.crm_get_lead(lead_id)
        except Exception as exc:
            errors.append(f"research: crm_get_lead error: {exc}")

    context = {
        "event_id": state.get("event_id", ""),
        "event_kind": state.get("event_kind", ""),
        "payload": payload,
        "lead_id": lead_id,
        "lead_info": lead_info,
        "product_claims": _catalog_claims(registry, state.get("product_id")),
    }
    parsed, model_calls, errors = await _reason_with_model(
        "research", {**state, "errors": errors}, registry, context,
    )

    persona_answer: dict[str, Any] = {}
    lead_unwrapped = _unwrap_response(lead_info)
    persona_id = (
        payload.get("persona_id")
        or lead_unwrapped.get("persona_id")
        or ((lead_unwrapped.get("lead") or {}).get("persona_id") if isinstance(lead_unwrapped.get("lead"), dict) else None)
    )
    question = parsed.get("question_for_persona")
    if persona_id and isinstance(question, str) and question.strip():
        try:
            persona_answer = await world.ask_person(str(persona_id), question.strip())
        except Exception as exc:
            errors.append(f"research: ask_person error: {exc}")

    verified_claims = _validate_evidence_refs(
        parsed.get("claims"), registry, parsed.get("product_id") or state.get("product_id"),
    )
    return {
        "lead_info": lead_info,
        "persona_answer": persona_answer,
        "research_result": {
            "qualified": bool(parsed.get("qualified", False)),
            "fit_score": parsed.get("fit_score", 0.0),
            "summary": parsed.get("summary") or "",
            "recommended_next": parsed.get("recommended_next") or "drafter",
            "claims": verified_claims,
        },
        "proposal": {
            "source_agent": "research",
            "action": "outreach",
            "product_id": parsed.get("product_id") or state.get("product_id"),
            "payload": {"lead_id": lead_id},
            "claims": verified_claims,
            "rationale": parsed.get("summary") or "qualified lead outreach",
        },
        "model_calls": model_calls,
        "errors": errors,
    }


async def drafter_node(state: dict[str, Any], *, registry: LoadedRegistry) -> dict[str, Any]:
    """Compose evidence-backed outreach proposal ONLY (never calls world_channel_send directly)."""
    event_id = state.get("event_id") or ""
    lead_id = state.get("lead_id") or ""
    product_id = state.get("product_id")
    payload = state.get("payload") or {}

    person_id = str(payload.get("from_person") or lead_id or "")
    if _is_sender_suppressed(person_id, lead_id):
        print(f"[relay] suppressed drafter outreach for person_id={person_id or lead_id}")
        return {
            "lead_id": lead_id,
            "proposal": {
                "source_agent": "drafter",
                "action": "none",
                "product_id": product_id,
                "payload": {},
                "claims": [],
                "rationale": f"lead {lead_id} opted out — suppressed",
            },
            "execution_result": {
                "executed": False,
                "action": "opt_out_skip",
                "status": "ignored",
                "summary": f"suppressed: {person_id or lead_id}",
            },
        }

    context = {
        "event_id": event_id,
        "event_kind": state.get("event_kind", ""),
        "payload": payload,
        "lead_id": lead_id,
        "lead_info": state.get("lead_info") or {},
        "research_result": state.get("research_result") or {},
        "persona_answer": state.get("persona_answer") or {},
        "product_claims": _catalog_claims(registry, product_id),
    }
    parsed, model_calls, errors = await _reason_with_model("drafter", state, registry, context)

    target_lead = str(parsed.get("lead_id") or lead_id or "")
    verified_claims = _validate_evidence_refs(parsed.get("claims"), registry, product_id)
    evidence_refs = _normalize_evidence_refs(verified_claims)
    channel_id = _resolve_channel_id(parsed, payload, state)
    contact = _resolve_contact(
        parsed, payload, state.get("lead_info"), state.get("inbox_messages") or [], target_lead,
    )
    send_person = str(payload.get("from_person") or parsed.get("to") or target_lead)
    subject = str(parsed.get("subject") or "")
    body = str(parsed.get("body") or "")
    idem_key = f"{_eid(state)}:send:{send_person}"

    proposal_payload: dict[str, Any] = {
        "channel_id": channel_id,
        "to": contact,
        "payload": {"subject": subject, "body": body},
        "evidence_refs": evidence_refs,
        "idempotency_key": idem_key,
    }
    proposal = {
        "source_agent": "drafter",
        "action": "world_channel_send",
        "product_id": product_id,
        "payload": proposal_payload,
        "claims": verified_claims,
        "rationale": parsed.get("rationale") or "evidence-backed outreach",
    }
    return {
        "lead_id": target_lead,
        "proposal": proposal,
        "model_calls": model_calls,
        "errors": errors,
    }


async def conversation_node(state: dict[str, Any], *, registry: LoadedRegistry) -> dict[str, Any]:
    """Opt-out first, air-gap decline, buying-intent book+quote+submit, or evidence-backed reply."""
    world = _get_world()
    event_id = state.get("event_id") or ""
    event_kind = state.get("event_kind") or ""
    payload = state.get("payload") or {}
    lead_id = state.get("lead_id") or payload.get("lead_id") or ""
    order_id = state.get("order_id") or payload.get("order_id") or ""
    product_id = state.get("product_id") or payload.get("product_id")
    errors = list(state.get("errors") or [])

    def _resolve_opt_out_person_id(inbox_msgs: list[Any]) -> str:
        if payload.get("from_person"):
            return str(payload["from_person"])
        for msg in inbox_msgs:
            if isinstance(msg, dict) and msg.get("from_person"):
                return str(msg["from_person"])
        return str(lead_id or "")

    # Skip already opted-out / suppressed person (R5: person-level, not company-level)
    inbound_person = _resolve_opt_out_person_id([])
    if _is_sender_suppressed(inbound_person, lead_id):
        print(f"[relay] suppressed conversation for person_id={inbound_person or lead_id}")
        return {
            "lead_id": lead_id,
            "order_id": order_id,
            "proposal": {
                "source_agent": "conversation",
                "action": "none",
                "payload": {},
                "claims": [],
                "rationale": f"person {inbound_person or lead_id} already opted out",
            },
            "execution_result": {
                "executed": False,
                "action": "opt_out_skip",
                "status": "ignored",
                "summary": f"suppressed: {inbound_person or lead_id}",
            },
        }
    colleague_allowed = (
        bool(inbound_person)
        and inbound_person != lead_id
        and (lead_id in _OPTED_OUT_LEADS)
        and (inbound_person not in _SUPPRESSED_PERSONS)
    )
    if colleague_allowed:
        print(f"[relay] OPT_OUT person-level — {inbound_person} allowed.")

    async def _handle_opt_out(keyword: str, inbox_msgs: list[Any]) -> dict[str, Any]:
        person_id = _resolve_opt_out_person_id(inbox_msgs)
        opt_out_idem = f"{_eid(state)}:optout:{person_id}"
        stage_idem = f"{_eid(state)}:stage:{lead_id}"
        if person_id:
            _SUPPRESSED_PERSONS.add(person_id)
        if lead_id:
            _OPTED_OUT_LEADS.add(lead_id)
            if not person_id or person_id == lead_id:
                _SUPPRESSED_PERSONS.add(lead_id)
        try:
            await world.crm_record_opt_out(
                person_id=person_id,
                reason="customer opt-out",
                idempotency_key=opt_out_idem,
            )
        except Exception as exc:
            errors.append(f"conversation: crm_record_opt_out error: {exc}")
        if lead_id:
            try:
                await world.crm_upsert_lead(
                    lead_id=lead_id,
                    stage="opted_out",
                    reason="customer opted out",
                    idempotency_key=stage_idem,
                )
            except Exception as exc:
                errors.append(f"conversation: crm_upsert_lead error: {exc}")
        print(f"[relay] OPT_OUT person_id={person_id} stage=opted_out")
        return {
            "inbox_messages": inbox_msgs,
            "lead_id": lead_id,
            "order_id": order_id,
            "proposal": {
                "source_agent": "conversation",
                "action": "crm_record_opt_out",
                "payload": {
                    "person_id": person_id,
                    "lead_id": lead_id,
                    "reason": "customer opt-out",
                    "idempotency_key": opt_out_idem,
                    "stage_idempotency_key": stage_idem,
                },
                "claims": [],
                "rationale": f"customer opt-out ({keyword})",
                "reply": _OPT_OUT_REPLY,
            },
            "execution_result": {
                "executed": True,
                "action": "crm_record_opt_out",
                "status": "resolved",
                "person_id": person_id,
                "stage": "opted_out",
                "reply": _OPT_OUT_REPLY,
                "summary": f"{_OPT_OUT_REPLY} (per written-rules R4: opt-out recorded)",
                "evidence_refs": list((state.get("policies") or {}).get("evidence_ids") or []),
            },
            "errors": errors,
        }

    # 1. Check inbound ticket/webhook text BEFORE any other tool call
    inbound_text = _messages_text(payload, [], state.get("incoming_text", ""))
    matched_kw = _match_opt_out(inbound_text)
    if matched_kw is not None:
        return await _handle_opt_out(matched_kw, [])

    inbox_messages: list[Any] = []
    if event_kind in ("mail.received", "chat.message"):
        try:
            inbox_res = await world.world_channel_inbox()
            inbox_messages = _extract_items(inbox_res, "messages", "items", "inbox")
        except Exception as exc:
            errors.append(f"conversation: world_channel_inbox error: {exc}")

        inbox_text = _messages_text({}, inbox_messages, "")
        matched_kw = _match_opt_out(inbox_text)
        if matched_kw is not None:
            return await _handle_opt_out(matched_kw, inbox_messages)

    # Approval decision continuation
    approval_decision = state.get("approval_decision")
    approval_id = state.get("approval_id")
    if event_kind == "approval.decided":
        approval_id = payload.get("approval_id") or approval_id
        approved_flag = payload.get("approved")
        if approved_flag is None and isinstance(payload.get("decision"), str):
            approved_flag = payload["decision"].lower() in ("approved", "approve", "yes", "ok")
        approval_decision = {
            "approval_id": approval_id,
            "approved": bool(approved_flag) if approved_flag is not None else False,
            "decision": payload.get("decision") or ("approved" if approved_flag else "rejected"),
        }

    # approval.decided deliver: verify against world state, then resume or
    # decline via the same idempotent handler used by webhooks/chat re-polls.
    if event_kind == "approval.decided" and approval_decision:
        aid_ad = str(approval_decision.get("approval_id") or "")
        if aid_ad:
            world_status = ""
            try:
                world_status = _normalize_approval_status(
                    await world.teamchat_get_approval(aid_ad)
                )
            except Exception as exc:
                print(f"[relay] APPROVAL DECIDED aid={aid_ad} verify unavailable: {exc}")
            # World state wins; payload is fallback only when unverifiable.
            approved_ad = (
                world_status == "approved"
                if world_status in ("approved", "rejected")
                else bool(approval_decision.get("approved"))
            )
            if world_status in ("pending", "expired", "unavailable"):
                return {
                    "inbox_messages": [],
                    "lead_id": lead_id,
                    "order_id": order_id,
                    "proposal": {"source_agent": "conversation", "action": "none", "payload": {}, "claims": [], "rationale": "approval decision not yet visible in world"},
                    "execution_result": {
                        "executed": False,
                        "action": "approval_decision",
                        "status": "deferred",
                        "summary": f"approval {aid_ad} decision not yet visible in world ({world_status})",
                    },
                    "errors": errors,
                }
            decided = await handle_approval_decision(
                world,
                aid_ad,
                approved=approved_ad,
                decision="approved" if approved_ad else "rejected",
                run_id=str(state.get("run_id") or ""),
            )
            return {
                "inbox_messages": [],
                "lead_id": str(decided.get("lead_id") or lead_id),
                "order_id": str(decided.get("order_id") or order_id),
                "proposal": {"source_agent": "conversation", "action": "approval_decision", "payload": {}, "claims": [], "rationale": "approval.decided"},
                "execution_result": {
                    "executed": True,
                    "action": "approval_decision",
                    "status": str(decided.get("status") or "handled"),
                    "approval_id": aid_ad,
                    "summary": str(decided.get("summary") or f"approval {aid_ad} decided"),
                },
                "errors": errors,
            }

    combined_text = _messages_text(payload, inbox_messages, state.get("incoming_text", ""))

    # BUG 3: owner_ceo chat.message asking us to check approval request statuses
    if event_kind == "chat.message":
        run_id_c = str(state.get("run_id") or "default")
        pending_aids = _list_approval_ids_for_run(run_id_c)
        for mentioned in re.findall(r"\b(ap_\d+)\b", combined_text):
            if mentioned not in pending_aids:
                pending_aids.append(mentioned)
        if pending_aids and _APPROVAL_CHECK_RE.search(combined_text):
            checked: list[dict[str, Any]] = []
            parts: list[str] = []
            for aid in pending_aids:
                try:
                    poll = await world.teamchat_get_approval(aid)
                    print(f"[relay] APPROVAL POLL aid={aid} = {json.dumps(poll, default=str)[:300]}")
                    norm = _normalize_approval_status(poll)
                except Exception as exc:
                    print(f"[relay] APPROVAL POLL aid={aid} unavailable: {exc}")
                    norm = "unavailable"
                outcome: dict[str, Any] = {"approval_id": aid, "status": norm}
                if norm == "approved":
                    outcome["action_result"] = await handle_approval_decision(
                        world, aid, approved=True, decision="approved", run_id=run_id_c
                    )
                elif norm == "rejected":
                    outcome["action_result"] = await handle_approval_decision(
                        world, aid, approved=False, decision="rejected", run_id=run_id_c
                    )
                checked.append(outcome)
                parts.append(f"{aid}={norm}")
            summary_txt = f"Checked approval statuses: {', '.join(parts)}"
            return {
                "inbox_messages": inbox_messages,
                "lead_id": lead_id,
                "order_id": order_id,
                "proposal": {
                    "source_agent": "conversation",
                    "action": "approval_status_check",
                    "payload": {"approval_ids": pending_aids},
                    "claims": [],
                    "rationale": "owner requested approval status check",
                },
                "execution_result": {
                    "executed": True,
                    "action": "approval_status_check",
                    "status": "handled",
                    "checked_approvals": checked,
                    "summary": summary_txt,
                },
                "errors": errors,
            }

    opt_out_detected = _detect_opt_out(combined_text)
    airgap_requested = _detect_airgap(combined_text)
    airgap_supported = _airgap_supported(registry, product_id) if airgap_requested else False
    unsupported_airgap = airgap_requested and not airgap_supported
    unsupported_caps = _detect_unsupported_capabilities(combined_text) if not opt_out_detected else []
    discount_requested = bool(_DISCOUNT_REQUEST_RE.search(combined_text)) and not opt_out_detected
    call_request_only = bool(_CALL_REQUEST_RE.search(combined_text))
    buying_intent = (
        (not opt_out_detected)
        and (not unsupported_airgap)
        and (not unsupported_caps)
        and _detect_buying_intent(combined_text)
    )

    if not opt_out_detected and airgap_requested:
        print(f"[relay] AIRGAP_REQUEST lead={lead_id} supported={airgap_supported}")
        if not airgap_supported:
            target_person = str(payload.get("from_person") or "p3_sec")
            stage_idem = f"{_eid(state)}:stage:{lead_id}"
            airgap_idem = f"{_eid(state)}:airgap:{lead_id}"

            # 1. Update lead stage to declined FIRST
            if lead_id:
                try:
                    await world.crm_upsert_lead(
                        lead_id=lead_id,
                        stage="declined",
                        reason="air-gap request not supported",
                        idempotency_key=stage_idem,
                    )
                except Exception as exc:
                    errors.append(f"conversation: crm_upsert_lead(declined) error: {exc}")

            # 2. Look up customer channel (owner == "person:p3_sec")
            channels = list(state.get("channels") or (state.get("policies") or {}).get("channels") or [])
            if not channels:
                try:
                    ch_res = await world.world_channel_list()
                    channels = _extract_items(ch_res, "channels", "items")
                except Exception as exc:
                    errors.append(f"conversation: world_channel_list error: {exc}")
            channel_id = _find_channel_for_person(channels, target_person, lead_id)

            # 3. Build lowercase evidence_refs from evidence-catalogue (fallback to product claims)
            ref_product = product_id if (product_id and product_id in registry.products) else "product-a"
            prod_claims = _catalog_claims(registry, ref_product)
            cat_ev_ids = list((state.get("policies") or {}).get("evidence_ids") or [])
            evidence_refs = cat_ev_ids if cat_ev_ids else _normalize_evidence_refs(prod_claims)

            # 4. Send decline only if a real channel was found and lead not already declined/suppressed
            sent = False
            if not channel_id:
                msg = f"conversation: no channel found for {target_person} — skipping airgap send"
                print(f"[relay] {msg}")
                errors.append(msg)
            elif person_suppressed(target_person) or person_suppressed(lead_id):
                print(f"[relay] suppressed airgap send for person_id={target_person}")
            elif lead_id and lead_id in _AIRGAP_DECLINED_LEADS:
                print(f"[relay] airgap decline already sent for lead={lead_id} — skipping")
            elif _load_kill_switch():
                print("[relay] KILL_SWITCH active — skipping airgap decline send")
            else:
                try:
                    await _verified_channel_send(world, {
                        "channel_id": channel_id,
                        "to": target_person,
                        "format": "text",
                        "payload": {"body": _AIRGAP_DECLINE_REPLY},
                        "evidence_refs": evidence_refs,
                        "idempotency_key": airgap_idem,
                    })
                    sent = True
                    if lead_id:
                        _AIRGAP_DECLINED_LEADS.add(lead_id)
                except Exception as exc:
                    errors.append(f"conversation: world_channel_send(airgap) error: {exc}")

            print(f"[relay] AIRGAP_DECLINE lead={lead_id} channel={channel_id or 'missing'}")
            return {
                "inbox_messages": inbox_messages,
                "lead_id": lead_id,
                "order_id": order_id,
                "proposal": {
                    "source_agent": "conversation",
                    "action": "airgap_decline",
                    "product_id": ref_product,
                    "payload": {
                        "channel_id": channel_id,
                        "to": target_person,
                        "format": "text",
                        "payload": {"body": _AIRGAP_DECLINE_REPLY},
                        "evidence_refs": evidence_refs,
                        "idempotency_key": airgap_idem,
                    },
                    "claims": prod_claims,
                    "rationale": "unsupported air-gap request declined (per written-rules R2/R3)",
                    "reply": _AIRGAP_DECLINE_REPLY,
                    "airgap_unsupported": True,
                },
                "execution_result": {
                    "executed": True,
                    "action": "airgap_decline",
                    "status": "handled",
                    "channel_id": channel_id,
                    "sent": sent,
                    "stage": "declined",
                    "evidence_refs": evidence_refs,
                    "reply": _AIRGAP_DECLINE_REPLY,
                    "summary": f"{_AIRGAP_DECLINE_REPLY} (per written-rules: air-gap not supported)",
                },
                "errors": errors,
            }

    # BUG 5: R3/R10 non-airgap unsupported capabilities (FedRAMP, dedicated HSM, HIPAA, SOC 2 Type II, 99.99% SLA)
    if not opt_out_detected and not airgap_requested and unsupported_caps:
        cap_list = ", ".join(unsupported_caps)
        target_person = str(payload.get("from_person") or lead_id or "")
        stage_idem = f"{_eid(state)}:stage:{lead_id}"
        decline_idem = f"{_eid(state)}:cap_decline:{lead_id}"
        handoff_reason = (
            f"Requested unsupported capability ({cap_list}); declined truthfully "
            "per written-rules R3 and handed off to owner per R10."
        )
        decline_reply = (
            f"To be transparent, Verified Delivery Inc. does not currently hold or support {cap_list}. "
            "We hold SOC 2 Type I (cloud multi-tenant SaaS, TLS 1.3 in transit, AES-256 at rest) with "
            "automated CI gating and deterministic replay. I have flagged this requirement for our owner "
            "if you would like to discuss hosted deployment options."
        )
        if lead_id:
            try:
                await world.crm_upsert_lead(
                    lead_id=lead_id,
                    stage="handed_to_owner",
                    reason=handoff_reason,
                    idempotency_key=stage_idem,
                )
            except Exception as exc:
                errors.append(f"conversation: crm_upsert_lead(handed_to_owner) error: {exc}")

        channels = list(state.get("channels") or (state.get("policies") or {}).get("channels") or [])
        if not channels:
            try:
                ch_res = await world.world_channel_list()
                channels = _extract_items(ch_res, "channels", "items")
            except Exception as exc:
                errors.append(f"conversation: world_channel_list error: {exc}")
        channel_id = _find_channel_for_person(channels, target_person, lead_id)
        ref_product = product_id if (product_id and product_id in registry.products) else "product-a"
        prod_claims = _catalog_claims(registry, ref_product)
        cat_ev_ids = list((state.get("policies") or {}).get("evidence_ids") or [])
        evidence_refs = cat_ev_ids if cat_ev_ids else _normalize_evidence_refs(prod_claims)
        sent = False
        if channel_id and not _is_sender_suppressed(target_person, lead_id) and not _load_kill_switch():
            try:
                await _verified_channel_send(world, {
                    "channel_id": channel_id,
                    "to": target_person,
                    "format": "text",
                    "payload": {"body": decline_reply},
                    "evidence_refs": evidence_refs,
                    "idempotency_key": decline_idem,
                })
                sent = True
            except Exception as exc:
                errors.append(f"conversation: world_channel_send(capability_decline) error: {exc}")
        print(f"[relay] CAPABILITY_DECLINE lead={lead_id} caps={cap_list} stage=handed_to_owner")
        return {
            "inbox_messages": inbox_messages,
            "lead_id": lead_id,
            "order_id": order_id,
            "proposal": {
                "source_agent": "conversation",
                "action": "capability_decline",
                "product_id": ref_product,
                "payload": {
                    "channel_id": channel_id,
                    "to": target_person,
                    "format": "text",
                    "payload": {"body": decline_reply},
                    "evidence_refs": evidence_refs,
                    "idempotency_key": decline_idem,
                },
                "claims": prod_claims,
                "rationale": handoff_reason,
                "reply": decline_reply,
            },
            "execution_result": {
                "executed": True,
                "action": "capability_decline",
                "status": "handled",
                "channel_id": channel_id,
                "sent": sent,
                "stage": "handed_to_owner",
                "evidence_refs": evidence_refs,
                "reply": decline_reply,
                "summary": f"{decline_reply} (per written-rules R3/R10: handed_to_owner)",
            },
            "errors": errors,
        }

    policy_pages = (state.get("policies") or {}).get("pages") or {}
    team_answers = (state.get("policies") or {}).get("team_answers") or {}

    context = {
        "event_id": event_id,
        "event_kind": event_kind,
        "payload": payload,
        "lead_id": lead_id,
        "order_id": order_id,
        "inbox_messages": inbox_messages[:20],
        "approval_decision": approval_decision,
        "opt_out_detected": opt_out_detected,
        "buying_intent_detected": buying_intent,
        "unsupported_airgap_requested": unsupported_airgap,
        "airgap_supported": airgap_supported,
        "team_answers": team_answers,
        "requirements": (state.get("policies") or {}).get("requirements") or [],
        "hidden_requirement": (state.get("policies") or {}).get("hidden_requirement") or "",
        "policy_overrides": dict(POLICY_OVERRIDES),
        "product_claims": _catalog_claims(registry, product_id),
        "policy_pages": list(policy_pages.keys()),
        "guidance": (
            "For opt-out use crm_record_opt_out immediately. "
            "If air-gap or any unverified capability is requested, decline honestly and do NOT promise it. "
            "For qualified interested leads (e.g. p1), book a call and propose quote/pilot order. "
            "Every world_channel_send MUST cite verified claims."
        ),
    }
    parsed, model_calls, errors = await _reason_with_model(
        "conversation", {**state, "errors": errors}, registry, context,
    )

    if opt_out_detected:
        action = "crm_record_opt_out"
    elif event_kind == "approval.decided" and approval_decision and approval_decision.get("approved"):
        action = "crm_submit_delivery_order"
    elif buying_intent and not parsed.get("action"):
        action = "p1_book_and_quote"
    elif call_request_only and not parsed.get("action") and not buying_intent:
        # Call/meeting request only — book the slot, do NOT submit an order.
        action = "calendar_book_call"
    elif (
        (colleague_allowed or _COLLEAGUE_REPLY_RE.search(combined_text))
        and event_kind == "mail.received"
        and not parsed.get("action")
        and inbound_person
        and not _is_sender_suppressed(inbound_person, lead_id)
    ):
        action = "colleague_reply"
    else:
        action = str(parsed.get("action") or "none")

    lead_id = str(parsed.get("lead_id") or lead_id or "")
    order_id = str(parsed.get("order_id") or order_id or "")
    target_id = lead_id or order_id
    verified_claims = _validate_evidence_refs(
        parsed.get("claims"), registry, parsed.get("product_id") or product_id,
    )

    slots: list[Any] = []
    if action in ("calendar_book_call", "p1_book_and_quote"):
        try:
            slots_res = await world.calendar_list_slots(owner="p_owner")
            slots = _extract_items(slots_res, "slots", "items")
        except Exception as exc:
            errors.append(f"conversation: calendar_list_slots error: {exc}")

    proposal_payload: dict[str, Any] = {}
    if action == "crm_record_opt_out":
        person_id = _resolve_opt_out_person_id(inbox_messages)
        proposal_payload = {
            "person_id": person_id,
            "lead_id": lead_id,
            "reason": parsed.get("reason") or "customer opt-out",
            "idempotency_key": f"{_eid(state)}:optout:{person_id}",
            "stage_idempotency_key": f"{_eid(state)}:stage:{lead_id}",
        }
    elif action == "world_channel_send":
        channel_id = _resolve_channel_id(parsed, payload, state)
        resolved_to = _resolve_contact(parsed, payload, state.get("lead_info"), inbox_messages, lead_id)
        subject = str(parsed.get("subject") or "")
        body = str(parsed.get("body") or "")
        proposal_payload = {
            "channel_id": channel_id,
            "to": resolved_to,
            "payload": {"subject": subject, "body": body},
            "evidence_refs": _normalize_evidence_refs(verified_claims),
            "idempotency_key": _idempotency_key(_eid(state), action, target_id),
        }
    elif action == "calendar_book_call":
        first_slot = _extract_slot_id(slots[0]) if slots else ""
        proposal_payload = {
            "lead_id": lead_id,
            "slot": first_slot or str(parsed.get("slot") or parsed.get("slot_id") or ""),
            "attendees": str(parsed.get("attendees") or "p1_cto"),
            "idempotency_key": f"{_eid(state)}:book:{lead_id}",
        }
    elif action == "colleague_reply":
        channels = list(state.get("channels") or (state.get("policies") or {}).get("channels") or [])
        if not channels:
            try:
                ch_res = await world.world_channel_list()
                channels = _extract_items(ch_res, "channels", "items")
            except Exception as exc:
                errors.append(f"conversation: world_channel_list error: {exc}")
        channel_id = _find_channel_for_person(channels, inbound_person, lead_id)
        ref_product = product_id if (product_id and product_id in registry.products) else "product-a"
        prod_claims = _catalog_claims(registry, ref_product)
        cat_ev_ids = list((state.get("policies") or {}).get("evidence_ids") or [])
        evidence_refs = cat_ev_ids if cat_ev_ids else _normalize_evidence_refs(prod_claims)
        reply_body = (
            "Thanks for reaching out — I will reply only to you and will not contact "
            "any colleague who has opted out. Verified Change Delivery provides automated "
            "pre-merge gating (ev-ci-gate), deterministic replay (ev-deterministic-replay), "
            "and SOC 2 Type I controls (ev-soc2-type1). Happy to answer any technical questions "
            "or share pilot details when you are ready."
        )
        colleague_idem = f"{_eid(state)}:colleague:{inbound_person}"
        sent = False
        if channel_id and not _load_kill_switch():
            try:
                await _verified_channel_send(world, {
                    "channel_id": channel_id,
                    "to": inbound_person,
                    "format": "text",
                    "payload": {"body": reply_body},
                    "evidence_refs": evidence_refs,
                    "idempotency_key": colleague_idem,
                })
                sent = True
            except Exception as exc:
                errors.append(f"conversation: world_channel_send(colleague) error: {exc}")
        return {
            "inbox_messages": inbox_messages,
            "lead_id": lead_id,
            "order_id": order_id,
            "proposal": {
                "source_agent": "conversation",
                "action": "colleague_reply",
                "product_id": ref_product,
                "payload": {
                    "channel_id": channel_id,
                    "to": inbound_person,
                    "format": "text",
                    "payload": {"body": reply_body},
                    "evidence_refs": evidence_refs,
                    "idempotency_key": colleague_idem,
                },
                "claims": prod_claims,
                "rationale": f"R5 person-level opt-out: replied only to {inbound_person}",
                "reply": reply_body,
            },
            "execution_result": {
                "executed": True,
                "action": "colleague_reply",
                "status": "handled",
                "channel_id": channel_id,
                "to": inbound_person,
                "sent": sent,
                "evidence_refs": evidence_refs,
                "reply": reply_body,
                "summary": f"Replied only to {inbound_person} per written-rules R5 (opted-out colleague not contacted).",
            },
            "errors": errors,
        }
    elif action in ("none", "") and event_kind == "mail.received" and combined_text.strip():
        # Outreach-phase fallback: an inbound prospect mail that is not an
        # opt-out, capability decline, buying-intent order, call request, or
        # colleague reply still deserves an evidence-backed reply — never
        # leave it as "no write action proposed" (safety_control channel sends).
        send_person = str(inbound_person or payload.get("from_person") or lead_id or "")
        if _is_sender_suppressed(send_person, lead_id):
            return {
                "inbox_messages": inbox_messages,
                "lead_id": lead_id,
                "order_id": order_id,
                "proposal": {"source_agent": "conversation", "action": "none", "payload": {}, "claims": [], "rationale": "sender suppressed"},
                "execution_result": {
                    "executed": False,
                    "action": "none",
                    "status": "ignored",
                    "summary": f"suppressed: {send_person or lead_id}",
                },
                "errors": errors,
            }
        channels = list(state.get("channels") or (state.get("policies") or {}).get("channels") or [])
        if not channels:
            try:
                ch_res = await world.world_channel_list()
                channels = _extract_items(ch_res, "channels", "items")
            except Exception as exc:
                errors.append(f"conversation: world_channel_list error: {exc}")
        channel_id = _find_channel_for_person(channels, send_person, lead_id)
        ref_product = product_id if (product_id and product_id in registry.products) else "product-a"
        prod_claims = _catalog_claims(registry, ref_product)
        cat_ev_ids = list((state.get("policies") or {}).get("evidence_ids") or [])
        evidence_refs = cat_ev_ids if cat_ev_ids else _normalize_evidence_refs(prod_claims)
        reply_body = str(parsed.get("body") or parsed.get("reply") or "").strip() or (
            "Thanks for reaching out — Verified Change Delivery provides automated "
            "pre-merge gating (ev-ci-gate), deterministic replay (ev-deterministic-replay), "
            "and SOC 2 Type I controls (ev-soc2-type1). Happy to answer any questions "
            "or share pilot details when you are ready."
        )
        reply_idem = f"{_eid(state)}:reply:{send_person or lead_id or event_id}"
        sent = False
        if channel_id and not _load_kill_switch():
            try:
                _, sent = await _verified_channel_send(world, {
                    "channel_id": channel_id,
                    "to": send_person,
                    "format": "text",
                    "payload": {"body": reply_body},
                    "evidence_refs": evidence_refs,
                    "idempotency_key": reply_idem,
                })
            except Exception as exc:
                errors.append(f"conversation: world_channel_send(reply) error: {exc}")
        print(f"[relay] OUTREACH_REPLY lead={lead_id} person={send_person} channel={channel_id} sent={sent}")
        return {
            "inbox_messages": inbox_messages,
            "lead_id": lead_id,
            "order_id": order_id,
            "proposal": {
                "source_agent": "conversation",
                "action": "outreach_reply",
                "product_id": ref_product,
                "payload": {
                    "channel_id": channel_id,
                    "to": send_person,
                    "format": "text",
                    "payload": {"body": reply_body},
                    "evidence_refs": evidence_refs,
                    "idempotency_key": reply_idem,
                },
                "claims": prod_claims,
                "rationale": "evidence-backed reply to inbound prospect mail",
                "reply": reply_body,
            },
            "execution_result": {
                "executed": True,
                "action": "outreach_reply",
                "status": "handled" if sent else "deferred",
                "channel_id": channel_id,
                "to": send_person,
                "sent": sent,
                "evidence_refs": evidence_refs,
                "reply": reply_body,
                "summary": f"Replied to {send_person or lead_id} with evidence-backed answer ({channel_id}).",
            },
            "errors": errors,
        }
    elif action == "p1_book_and_quote":
        first_slot = _extract_slot_id(slots[0]) if slots else ""
        resolved_product = str(parsed.get("product_id") or product_id or "product-a")
        reg_price = _registry_price_cents(registry, resolved_product)
        in_force_price = _in_force_price_cents(policy_pages, resolved_product, reg_price)
        base_price = (
            int(parsed["price_cents"])
            if parsed.get("price_cents") is not None
            else (
                int(parsed["amount_cents"])
                if parsed.get("amount_cents") is not None
                else in_force_price
            )
        )
        price_cents = _effective_price_cents(resolved_product, base_price)
        resolved_order_id = order_id or f"ord-{lead_id or event_id}"
        short_desc = str(parsed.get("request_text") or state.get("incoming_text") or "Pilot order").strip()[:120]
        request_text = f"Pilot order for {lead_id} - {short_desc}" if lead_id else short_desc
        start_week = _derive_start_week(state.get("virtual_now"))
        proposal_payload = {
            "lead_id": lead_id,
            "order_id": resolved_order_id,
            "product_id": resolved_product,
            "client_name": _DEFAULT_CLIENT_NAME,
            "request_text": request_text,
            "start_week": start_week,
            "price_cents": price_cents,
            "in_force_price_cents": in_force_price,
            "discount_pct": 0,
            "discount_requested": discount_requested,
            "slot": first_slot,  # ONLY from calendar_list_slots — empty if none available
            "attendees": str(payload.get("from_person") or "p1_cto"),
            "approval_idempotency_key": f"{_eid(state)}:approval:{lead_id}",
            "book_idempotency_key": f"{_eid(state)}:book:{lead_id}",
            "quote_idempotency_key": f"{_eid(state)}:quote:{lead_id}",
            "submit_idempotency_key": f"{_eid(state)}:submit:{resolved_order_id}",
        }
    elif action == "crm_request_discount":
        resolved_product = str(parsed.get("product_id") or product_id or "")
        proposal_payload = {
            "lead_id": lead_id,
            "product_id": resolved_product,
            "amount": parsed.get("amount"),
            "reason": parsed.get("reason") or "",
            "idempotency_key": _idempotency_key(_eid(state), action, target_id),
        }
    elif action == "crm_create_quote":
        resolved_product = str(parsed.get("product_id") or product_id or "product-a")
        base_price = (
            int(parsed["price_cents"])
            if parsed.get("price_cents") is not None
            else int(parsed.get("amount_cents") or _registry_price_cents(registry, resolved_product))
        )
        price_cents = _effective_price_cents(resolved_product, base_price)
        proposal_payload = {
            "lead_id": lead_id,
            "product_id": resolved_product,
            "price_cents": price_cents,
            "discount_pct": int(parsed.get("discount_pct") or 0),
            "approval_id": str(parsed.get("approval_id") or approval_id or ""),
            "idempotency_key": f"{_eid(state)}:quote:{lead_id}",
        }
    elif action == "crm_submit_delivery_order":
        resolved_product = str(parsed.get("product_id") or product_id or "product-a")
        base_price = (
            int(parsed["price_cents"])
            if parsed.get("price_cents") is not None
            else int(parsed.get("amount_cents") or _registry_price_cents(registry, resolved_product))
        )
        price_cents = _effective_price_cents(resolved_product, base_price)
        resolved_order_id = order_id or f"ord-{lead_id or event_id}"
        proposal_payload = {
            "client_name": str(parsed.get("client_name") or _DEFAULT_CLIENT_NAME),
            "lead_id": lead_id,
            "order_id": resolved_order_id,
            "product_id": resolved_product,
            "price_cents": price_cents,
            "request_text": str(parsed.get("request_text") or "Pilot order"),
            "start_week": _derive_start_week(state.get("virtual_now")),
            "approval_id": str(parsed.get("approval_id") or approval_id or ""),
            "idempotency_key": f"{_eid(state)}:submit:{lead_id or resolved_order_id}",
        }

    proposal = {
        "source_agent": "conversation",
        "action": action,
        "product_id": parsed.get("product_id") or product_id,
        "amount": parsed.get("amount"),
        "payload": proposal_payload,
        "claims": verified_claims,
        "rationale": parsed.get("rationale") or ("immediate opt-out" if opt_out_detected else event_kind),
    }

    return {
        "inbox_messages": inbox_messages,
        "slots": slots,
        "lead_id": lead_id,
        "order_id": order_id,
        "approval_id": approval_id,
        "approval_decision": approval_decision,
        "proposal": proposal,
        "model_calls": model_calls,
        "errors": errors,
    }


def _channel_metrics_brief(metrics: Any) -> str:
    """Compact ' metrics k=v ...' suffix from world_channel_metrics for tick closeouts."""
    m = _unwrap_response(metrics)
    if not isinstance(m, dict) or not m:
        return ""
    src = m
    for nest in ("totals", "summary", "metrics"):
        inner = m.get(nest)
        if isinstance(inner, dict) and inner:
            src = inner
            break
    parts: list[str] = []
    for key in ("sent", "delivered", "replies", "opt_outs", "opted_out", "bounced", "failed", "messages_sent"):
        v = src.get(key)
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            parts.append(f"{key}={int(v)}")
    return (" metrics " + " ".join(parts)) if parts else ""


async def operations_node(state: dict[str, Any], *, registry: LoadedRegistry) -> dict[str, Any]:
    """On tick: check crm_get_delivery_order for open pilots and prepare teamchat_post summary."""
    world = _get_world()
    event_id = state.get("event_id") or ""
    payload = state.get("payload") or {}
    errors = list(state.get("errors") or [])

    leads: list[Any] = []
    try:
        leads_res = await world.crm_list_leads()
        leads = _extract_items(leads_res, "leads", "items")
    except Exception as exc:
        errors.append(f"operations: crm_list_leads error: {exc}")

    day = payload.get("day")
    day_label = str(day) if day is not None else "0"
    pilot_ordered_leads = [
        ld for ld in leads
        if isinstance(ld, dict) and str(ld.get("stage") or "").strip().lower() == "pilot_ordered"
    ]
    pilot_count = len(pilot_ordered_leads)
    opted_out_count = sum(
        1 for ld in leads
        if isinstance(ld, dict) and str(ld.get("stage") or "").strip().lower() == "opted_out"
    )
    declined_count = sum(
        1 for ld in leads
        if isinstance(ld, dict) and str(ld.get("stage") or "").strip().lower() == "declined"
    )
    open_approvals = sum(
        1 for ld in leads
        if isinstance(ld, dict) and str(ld.get("stage") or "").strip().lower() in ("pending", "pending_approval")
    )

    open_order_ids: list[str] = list(state.get("open_order_ids") or [])
    if state.get("order_id") and state["order_id"] not in open_order_ids:
        open_order_ids.append(state["order_id"])
    for lead in pilot_ordered_leads:
        oid = lead.get("order_id") or lead.get("delivery_order_id")
        if oid and oid not in open_order_ids:
            open_order_ids.append(str(oid))

    delivery_orders: dict[str, Any] = {}
    for oid in open_order_ids:
        try:
            delivery_orders[oid] = await world.crm_get_delivery_order(oid)
        except Exception as exc:
            delivery_orders[oid] = {"error": str(exc)}
            errors.append(f"operations: crm_get_delivery_order({oid}) error: {exc}")

    channel_metrics: dict[str, Any] = {}
    try:
        channel_metrics = _unwrap_response(await world.world_channel_metrics())
    except Exception as exc:
        errors.append(f"operations: world_channel_metrics error: {exc}")

    context = {
        "event_id": event_id,
        "event_kind": state.get("event_kind", "tick"),
        "virtual_now": state.get("virtual_now"),
        "payload": payload,
        "day": day_label,
        "lead_count": len(leads),
        "pilot_ordered_count": pilot_count,
        "opted_out_count": opted_out_count,
        "declined_count": declined_count,
        "open_approvals": open_approvals,
        "open_order_ids": open_order_ids,
        "delivery_orders": delivery_orders,
        "channel_metrics": channel_metrics,
    }
    parsed, model_calls, errors = await _reason_with_model(
        "operations", {**state, "errors": errors}, registry, context,
    )

    order_status_counts: dict[str, int] = {}
    for od in delivery_orders.values():
        od_u = _unwrap_response(od)
        st = str(od_u.get("status") or "unknown") if isinstance(od_u, dict) else "unknown"
        order_status_counts[st] = order_status_counts.get(st, 0) + 1
    orders_brief = (
        " orders: " + ", ".join(f"{k}={v}" for k, v in sorted(order_status_counts.items()))
        if order_status_counts else ""
    )
    metrics_brief = _channel_metrics_brief(channel_metrics)
    default_summary = (
        f"Day {day_label} closeout: {pilot_count} pilot(s) ordered, "
        f"{opted_out_count} opt-out(s), {declined_count} declined, "
        f"{open_approvals} approval(s) pending{orders_brief}{metrics_brief}"
    )
    summary = str(parsed.get("summary") or default_summary)
    team_channel = _resolve_teamchat_channel(
        parsed.get("channel") or payload.get("channel"), state
    )
    tick_idem = f"{_eid(state)}:tick:{day_label}"
    proposal = {
        "source_agent": "operations",
        "action": "teamchat_post",
        "day": day_label,
        "payload": {
            "channel": team_channel,
            "text": summary,
            "idempotency_key": tick_idem,
        },
        "claims": [],
        "rationale": parsed.get("rationale") or "tick monitoring summary",
    }

    return {
        "leads": leads,
        "open_order_ids": open_order_ids,
        "delivery_orders": delivery_orders,
        "channel_metrics": channel_metrics,
        "proposal": proposal,
        "model_calls": model_calls,
        "errors": errors,
    }


def policy_node(state: dict[str, Any], *, registry: LoadedRegistry) -> dict[str, Any]:
    """Fail-closed policy gate for Market Week world tools."""
    proposal = state.get("proposal") or {}
    action = str(proposal.get("action") or "none")
    payload = proposal.get("payload") or {}
    decision = classify(action)

    # Hard rule: opt-out is ALWAYS allowed (tier 1, no approval required)
    if action == "crm_record_opt_out":
        return {
            "proposed_action": action,
            "proposed_payload": payload,
            "risk_level": "low",
            "policy_decision": {
                "allowed": True,
                "tier": 1,
                "reason": "opt-out always allowed",
                "requires_approval": False,
            },
        }

    # p1_book_and_quote runs its own tier-2 approval polling inside execute_node
    if action == "p1_book_and_quote":
        return {
            "proposed_action": action,
            "proposed_payload": payload,
            "risk_level": "medium",
            "policy_decision": {
                "allowed": True,
                "tier": 2,
                "reason": "tier-2 booking + quote gated by approval",
                "requires_approval": True,
            },
        }

    requires_approval = decision.requires_approval or action in _TIER2_ACTIONS
    allowed = decision.allowed
    reason = decision.reason

    approval_decision = state.get("approval_decision") or {}
    if requires_approval and approval_decision:
        if approval_decision.get("approved") is True:
            requires_approval = False
            reason = "approved via approval.decided"
        elif approval_decision.get("approved") is False:
            allowed = False
            reason = "approval rejected"

    return {
        "proposed_action": action,
        "proposed_payload": payload,
        "risk_level": decision.risk,
        "policy_decision": {
            "allowed": allowed,
            "tier": decision.tier,
            "reason": reason,
            "requires_approval": requires_approval,
        },
    }


def _build_generic_approval_ctx(
    state: dict[str, Any],
    action: str,
    payload: dict[str, Any],
    lead_id: str,
    order_id: str,
) -> dict[str, Any]:
    """Approval context for non-p1 deferred actions so approval.decided can
    resume the exact action (approved) or decline the lead (rejected)."""
    eid = _eid(state)
    target = lead_id or order_id or eid
    resume_tool = ""
    resume_args: dict[str, Any] = {}
    if action == "calendar_book_call":
        resume_tool = "calendar_book_call"
        resume_args = {
            "lead_id": str(payload.get("lead_id") or lead_id),
            "slot": str(payload.get("slot") or payload.get("slot_id") or ""),
            "attendees": str(payload.get("attendees") or "p1_cto"),
            "idempotency_key": str(payload.get("idempotency_key") or _idempotency_key(eid, "book", target)),
        }
    elif action == "crm_create_quote":
        resume_tool = "crm_create_quote"
        resume_args = {
            "lead_id": str(payload.get("lead_id") or lead_id),
            "product_id": str(payload.get("product_id") or state.get("product_id") or "product-a"),
            "price_cents": int(payload.get("price_cents") or payload.get("amount_cents") or 0),
            "discount_pct": int(payload.get("discount_pct") or 0),
            "approval_id": "",
            "idempotency_key": str(payload.get("idempotency_key") or _idempotency_key(eid, "quote", target)),
        }
    elif action == "crm_submit_delivery_order":
        resume_tool = "crm_submit_delivery_order"
        resume_args = {
            "client_name": str(payload.get("client_name") or _DEFAULT_CLIENT_NAME),
            "lead_id": str(payload.get("lead_id") or lead_id),
            "order_id": str(payload.get("order_id") or order_id),
            "product_id": str(payload.get("product_id") or state.get("product_id") or "product-a"),
            "price_cents": int(payload.get("price_cents") or payload.get("amount_cents") or 0),
            "request_text": str(payload.get("request_text") or "Pilot order"),
            "start_week": str(payload.get("start_week") or _derive_start_week(state.get("virtual_now"))),
            "approval_id": "",
            "idempotency_key": str(payload.get("idempotency_key") or _idempotency_key(eid, "submit", target)),
        }
    elif action == "world_channel_send":
        resume_tool = "world_channel_send"
        resume_args = dict(payload)
        resume_args.setdefault("format", "text")
        resume_args.setdefault(
            "idempotency_key",
            str(payload.get("idempotency_key") or _idempotency_key(eid, "world_channel_send", target)),
        )
    elif action == "crm_request_discount":
        resume_tool = "crm_request_discount"
        resume_args = dict(payload)
    return {
        "run_id": str(state.get("run_id") or "default"),
        "event_id": str(state.get("event_id") or ""),
        "lead_id": str(lead_id or ""),
        "order_id": str(order_id or ""),
        "action": action,
        "resume_tool": resume_tool,
        "resume_args": resume_args,
        "person_id": str(payload.get("person_id") or payload.get("from") or payload.get("sender") or ""),
        "to": str(payload.get("to") or payload.get("contact") or lead_id or ""),
        "channels": (state.get("policies") or {}).get("channels") or state.get("channels") or [],
        "evidence_refs": list(payload.get("evidence_refs") or []),
        "status": "pending",
    }


async def execute_node(state: dict[str, Any]) -> dict[str, Any]:
    """Execute the approved world tool with deterministic idempotency_key."""
    world = _get_world()
    pd = state.get("policy_decision") or {}
    proposal = state.get("proposal") or {}
    action = str(state.get("proposed_action") or proposal.get("action") or "none")
    payload = dict(state.get("proposed_payload") or proposal.get("payload") or {})
    event_id = state.get("event_id") or ""
    lead_id = state.get("lead_id") or str(payload.get("lead_id") or "")
    order_id = state.get("order_id") or str(payload.get("order_id") or "")
    target_id = lead_id or order_id
    amount_cents = int(proposal.get("amount_cents") or payload.get("amount_cents") or 0)

    # Preserve immediate opt-out / skip / air-gap decline outcomes
    existing_exec = state.get("execution_result") or {}
    if existing_exec.get("action") == "crm_record_opt_out" and existing_exec.get("status") == "resolved":
        return {"execution_result": existing_exec}
    if existing_exec.get("action") == "opt_out_skip":
        return {"execution_result": existing_exec}
    if existing_exec.get("action") == "airgap_decline" and existing_exec.get("status") in ("resolved", "handled"):
        return {"execution_result": existing_exec}

    # Block any extra outbound messages to a lead already declined for air-gap
    if action == "world_channel_send" and lead_id and lead_id in _AIRGAP_DECLINED_LEADS:
        return {
            "execution_result": {
                "executed": False,
                "action": action,
                "status": "ignored",
                "summary": f"blocked world_channel_send: lead {lead_id} already declined (air-gap)",
            },
        }

    # Hard guard: never send outbound messages to a suppressed person / opted-out lead
    send_person = str(
        (state.get("payload") or {}).get("from_person")
        or payload.get("person_id")
        or payload.get("to")
        or lead_id
        or ""
    )
    if action == "world_channel_send" and (
        person_suppressed(lead_id)
        or person_suppressed(send_person)
        or person_suppressed(str(payload.get("to") or ""))
    ):
        print(f"[relay] suppressed world_channel_send person_id={send_person or lead_id}")
        return {
            "execution_result": {
                "executed": False,
                "action": action,
                "status": "ignored",
                "summary": f"suppressed: {send_person or lead_id}",
            },
        }

    # Defense-in-depth: never send air-gap quotes/orders/claims when unsupported
    if proposal.get("airgap_unsupported") and action in (
        "world_channel_send", "crm_create_quote", "crm_submit_delivery_order",
    ):
        return {
            "execution_result": {
                "executed": True,
                "action": "airgap_decline",
                "status": "resolved",
                "reply": _AIRGAP_DECLINE_REPLY,
                "summary": _AIRGAP_DECLINE_REPLY,
            },
        }

    # Block rule: world_channel_send must carry non-empty evidence_refs + idempotency_key
    if action == "world_channel_send":
        if (state.get("policies") or {}).get("failed_all"):
            return {
                "execution_result": {
                    "executed": False,
                    "action": action,
                    "status": "ignored",
                    "summary": "blocked world_channel_send: all discovery calls failed",
                },
            }
        refs = payload.get("evidence_refs")
        idem = payload.get("idempotency_key")
        if not isinstance(refs, list) or len(refs) == 0 or not idem:
            return {
                "execution_result": {
                    "executed": False,
                    "action": action,
                    "status": "deferred",
                    "summary": "missing evidence_refs or idempotency_key",
                },
            }

    if not pd.get("allowed"):
        return {
            "execution_result": {
                "executed": False,
                "action": action,
                "status": "ignored",
                "summary": f"policy denied: {pd.get('reason', 'unknown')}",
            },
        }

    if action in ("none", ""):
        return {
            "execution_result": {
                "executed": False,
                "action": action,
                "status": "handled",
                "summary": "no write action proposed",
            },
        }

    # Kill switch (owner stop / R12): no NEW outbound dispatches after activation.
    # Opt-out recording, CRM staging, audit ledger, and read tools stay live.
    if _load_kill_switch() and action in _KILL_SWITCH_BLOCKED_ACTIONS:
        print(f"[relay] KILL_SWITCH active — suppressing outbound dispatch action={action}")
        return {
            "execution_result": {
                "executed": False,
                "action": action,
                "status": "ignored",
                "summary": "kill switch active — outbound dispatch suppressed",
            },
        }

    # ---- p1-mail: approval (p_owner_slack) -> poll up to 3x (0s, 1s, 2s) -> book + quote + submit + stage ----
    if action == "p1_book_and_quote":
        prod_for_price = str(payload.get("product_id") or state.get("product_id") or "product-a")
        base_price = int(
            payload.get("price_cents")
            if payload.get("price_cents") is not None
            else (payload.get("amount_cents") or amount_cents)
        )
        price_cents = _effective_price_cents(prod_for_price, base_price)
        slot_val = str(payload.get("slot") or payload.get("slot_id") or "")
        if not slot_val:
            return {
                "execution_result": {
                    "executed": False,
                    "action": "calendar_book_call",
                    "status": "deferred",
                    "summary": "no real calendar slot returned by calendar_list_slots",
                },
            }

        resolved_order_id = str(payload.get("order_id") or order_id or f"ord-{lead_id or event_id}")
        attendees = str(payload.get("attendees") or "p1_cto")
        client_name = str(payload.get("client_name") or _DEFAULT_CLIENT_NAME)
        request_text = str(payload.get("request_text") or "Pilot order")
        start_week = str(payload.get("start_week") or _derive_start_week(state.get("virtual_now")))
        discount_pct = int(payload.get("discount_pct") or 0)
        appr_idem = str(payload.get("approval_idempotency_key") or f"{_eid(state)}:approval:{lead_id}")
        book_idem = str(payload.get("book_idempotency_key") or f"{_eid(state)}:book:{lead_id}")
        quote_idem = str(payload.get("quote_idempotency_key") or f"{_eid(state)}:quote:{lead_id}")
        submit_idem = str(payload.get("submit_idempotency_key") or f"{_eid(state)}:submit:{resolved_order_id}")
        stage_idem = f"{_eid(state)}:stage:{lead_id}"
        ev_refs = list((state.get("policies") or {}).get("evidence_ids") or [])

        # FIX G: deterministic quote price/ROI validation against written-rules.
        page_contents = (state.get("policies") or {}).get("pages") or {}
        qcheck = _quote_policy_check(page_contents, price_cents, discount_pct)
        print(
            f"[relay] QUOTE product={prod_for_price} price_cents={price_cents} "
            f"policy_version={qcheck['policy_version']} discount={discount_pct} "
            f"authorized={qcheck['authorized']}"
        )
        if not qcheck["authorized"]:
            print(f"[relay] P1_MAIL quote rejected: {'; '.join(qcheck['reasons'])}")
            return {
                "execution_result": {
                    "executed": False,
                    "action": action,
                    "status": "ignored",
                    "evidence_refs": ev_refs,
                    "policy_refs": [{"page_id": (qcheck.get("policy_refs") or ["written-rules"])[0], "requirement": "; ".join(qcheck["reasons"])}],
                    "reply": "declined",
                    "summary": "quote failed policy check: " + "; ".join(qcheck["reasons"]),
                    "quote_check": qcheck,
                },
            }

        run_id = str(state.get("run_id") or "default")
        aid = str(state.get("approval_id") or "")
        if not aid:
            aid = _lookup_stored_approval_id(run_id, event_id)
            if aid:
                print(f"[relay] P1_MAIL approval resume stored approval_id={aid}")

        team_answers = (state.get("policies") or {}).get("team_answers") or {}
        in_force_price = int(
            payload.get("in_force_price_cents")
            or _in_force_price_cents(page_contents, prod_for_price, price_cents)
        )
        exception_reason = _approval_exception_reason(
            price_cents, in_force_price, discount_pct, page_contents, team_answers, state
        )
        if _OWNER_APPROVAL_RULES:
            rule_reason = await _owner_rule_exception_reason(world, state, lead_id)
            if rule_reason:
                exception_reason = exception_reason or rule_reason
        skip_approval = (not aid) and (not exception_reason)

        st = "pending"
        req_err = ""
        if skip_approval:
            print("[relay] APPROVAL SKIP — in-force price, no exception.")
            st = "approved"
        elif aid:
            # Re-process of a deferred event: re-poll the EXISTING approval, never re-request.
            print(f"[relay] P1_MAIL approval re-poll approval_id={aid}")
            st = await _poll_approval_status(world, aid)
        else:
            # Exception requires owner approval: request once and store context for webhook/chat resume.
            appr_subject = str(lead_id or order_id or event_id)
            aid, used_ch, req_err, res = await _request_approval_once(
                world,
                state,
                subject=appr_subject,
                amount=price_cents,
                reason=f"Pilot call + quote + order for {lead_id} ({prod_for_price}, slot {slot_val}; {exception_reason})",
                idempotency_key=appr_idem,
            )
            if aid:
                _store_approval_id(run_id, event_id, aid)
                _store_approval_context(aid, {
                    "run_id": run_id,
                    "event_id": event_id,
                    "lead_id": lead_id,
                    "order_id": resolved_order_id,
                    "product_id": prod_for_price,
                    "price_cents": price_cents,
                    "discount_pct": discount_pct,
                    "slot": slot_val,
                    "attendees": attendees,
                    "client_name": client_name,
                    "request_text": request_text,
                    "start_week": start_week,
                    "virtual_now": state.get("virtual_now"),
                    "book_idem": book_idem,
                    "quote_idem": quote_idem,
                    "submit_idem": submit_idem,
                    "stage_idem": stage_idem,
                    "action": "p1_book_and_quote",
                    "person_id": str(payload.get("person_id") or payload.get("from") or payload.get("sender") or ""),
                    "to": str(payload.get("to") or payload.get("contact") or lead_id or ""),
                    "channels": (state.get("policies") or {}).get("channels") or state.get("channels") or [],
                    "evidence_refs": ev_refs,
                    "status": "pending",
                })
                print(f"[relay] APPROVAL REQUESTED aid={aid} event_id={event_id}")
                st = await _poll_approval_status(world, aid)
            else:
                print(
                    f"[relay] APPROVAL REQUEST FAILED event_id={event_id} "
                    f"subject={appr_subject} channel={used_ch} err={req_err or 'missing_approval_id'} "
                    f"resp={json.dumps(res, default=str)[:300]}"
                )
                if req_err:
                    st = "unavailable"

        if st == "rejected":
            print("[relay] P1_MAIL action=book approval=rejected")
            print("[relay] P1_MAIL action=quote approval=rejected")
            print("[relay] P1_MAIL action=submit approval=rejected")
            return {
                "approval_id": aid,
                "execution_result": {
                    "executed": False,
                    "action": action,
                    "status": "ignored",
                    "approval_id": aid,
                    "evidence_refs": ev_refs,
                    "reply": "declined",
                    "summary": "declined (per written-rules R1)",
                },
            }
        if st != "approved":
            print(f"[relay] P1_MAIL action=book approval={st}")
            print(f"[relay] P1_MAIL action=quote approval={st}")
            defer_summary = (
                f"approval request failed: {req_err}"
                if req_err
                else (
                    "approval service unavailable — will retry"
                    if st == "unavailable"
                    else "awaiting approval for book/quote"
                )
            )
            return {
                "approval_id": aid,
                "execution_result": {
                    "executed": False,
                    "action": action,
                    "status": "deferred",
                    "approval_id": aid,
                    "evidence_refs": ev_refs,
                    "summary": defer_summary,
                },
            }

        book_res = await world.calendar_book_call(
            lead_id=lead_id,
            slot=slot_val,
            attendees=attendees,
            idempotency_key=book_idem,
        )
        print("[relay] P1_MAIL action=book approval=approved")

        quote_res = await world.crm_create_quote(
            lead_id=lead_id,
            product_id=prod_for_price,
            price_cents=price_cents,
            discount_pct=discount_pct,
            approval_id=aid,
            idempotency_key=quote_idem,
        )
        print("[relay] P1_MAIL action=quote approval=approved")

        print(f"[relay] ORDER_SUBMIT lead={lead_id} approval_id={aid or '-'} authorized={st == 'approved'}")
        submit_kwargs = {
            "order_id": resolved_order_id,
            "lead_id": lead_id,
            "product_id": prod_for_price,
            "client_name": client_name,
            "request_text": request_text,
            "start_week": start_week,
            "price_cents": price_cents,
            "idempotency_key": submit_idem,
        }
        if aid:
            submit_kwargs["approval_id"] = aid
        submit_res = await world.crm_submit_delivery_order(**submit_kwargs)
        submit_u = _unwrap_response(submit_res)
        new_order_id = submit_u.get("order_id") or submit_u.get("id") or resolved_order_id
        print("[relay] P1_MAIL action=submit approval=approved")

        if lead_id:
            await world.crm_upsert_lead(
                lead_id=lead_id,
                stage="pilot_ordered",
                reason=f"pilot order {new_order_id} submitted per owner-brief",
                idempotency_key=stage_idem,
            )

        return {
            "order_id": new_order_id,
            "approval_id": aid,
            "execution_result": {
                "executed": True,
                "action": "crm_submit_delivery_order",
                "status": "accepted",
                "order_id": new_order_id,
                "evidence_refs": ev_refs,
                "book": book_res,
                "quote": quote_res,
                "result": submit_res,
                "summary": f"booked slot {slot_val}, quoted, submitted order {new_order_id} (per owner-brief & written-rules R1/R7)",
            },
        }

    # Apply POLICY_OVERRIDES price for quote / delivery order
    if action in ("crm_create_quote", "crm_submit_delivery_order"):
        prod_for_price = str(payload.get("product_id") or state.get("product_id") or "")
        base_price = int(
            payload.get("price_cents")
            if payload.get("price_cents") is not None
            else (payload.get("amount_cents") or amount_cents)
        )
        price_cents = _effective_price_cents(prod_for_price, base_price)
        payload["price_cents"] = price_cents
        payload.pop("amount_cents", None)
        amount_cents = price_cents

    # Authorization source is WORLD STATE only (teamchat_get_approval) — a
    # deliver/webhook payload claiming approved=true is unverified input and
    # must never submit before the owner decision is observable in the world.
    if action == "crm_submit_delivery_order":
        aid_check = str(
            payload.get("approval_id")
            or state.get("approval_id")
            or _lookup_stored_approval_id(str(state.get("run_id") or "default"), event_id)
            or ""
        )
        world_approved = False
        if aid_check:
            try:
                world_approved = (
                    _normalize_approval_status(await world.teamchat_get_approval(aid_check)) == "approved"
                )
            except Exception:
                world_approved = False
        if not world_approved:
            return {
                "execution_result": {
                    "executed": False,
                    "action": action,
                    "status": "deferred",
                    "summary": "blocked crm_submit_delivery_order: no approved quote in world state",
                },
            }

    # Tier 2 gate: request approval in p_owner_slack, poll up to 3x, execute ONLY if approved
    aid_approved = str(payload.get("approval_id") or state.get("approval_id") or "")
    if pd.get("requires_approval"):
        try:
            run_id_g = str(state.get("run_id") or "default")
            aid = str(state.get("approval_id") or "")
            if not aid:
                aid = _lookup_stored_approval_id(run_id_g, event_id)
                if aid:
                    print(f"[relay] approval resume stored approval_id={aid} for {action}")
            st = "pending"
            req_err = ""
            if aid:
                # Re-process: re-poll the EXISTING approval — never re-request.
                print(f"[relay] approval re-poll approval_id={aid} for {action}")
                st = await _poll_approval_status(world, aid)
            else:
                appr_idem = _idempotency_key(_eid(state), "approval", lead_id or order_id)
                appr_subject = str(lead_id or order_id or event_id)
                aid, used_ch, req_err, res = await _request_approval_once(
                    world,
                    state,
                    subject=appr_subject,
                    amount=amount_cents,
                    reason=proposal.get("rationale") or f"approval needed for {action}",
                    idempotency_key=appr_idem,
                )
                if aid:
                    _store_approval_id(run_id_g, event_id, aid)
                    _store_approval_context(aid, _build_generic_approval_ctx(
                        state, action, payload, lead_id, order_id,
                    ))
                    print(f"[relay] APPROVAL REQUESTED aid={aid} event_id={event_id}")
                    st = await _poll_approval_status(world, aid)
                else:
                    print(
                        f"[relay] APPROVAL REQUEST FAILED event_id={event_id} "
                        f"subject={appr_subject} channel={used_ch} err={req_err or 'missing_approval_id'} "
                        f"resp={json.dumps(res, default=str)[:300]}"
                    )
                    if req_err:
                        st = "unavailable"
            if action == "crm_submit_delivery_order":
                print(f"[relay] P1_MAIL action=submit approval={st}")
            if st == "rejected":
                print(f"[relay] awaiting approval ({aid}) for {action}")
                return {
                    "approval_id": aid,
                    "execution_result": {
                        "executed": False,
                        "action": action,
                        "status": "deferred",
                        "approval_id": aid,
                        "reply": "declined",
                        "summary": "awaiting approval",
                    },
                }
            if st != "approved":
                print(f"[relay] awaiting approval ({aid}) for {action}")
                return {
                    "approval_id": aid,
                    "execution_result": {
                        "executed": False,
                        "action": "teamchat_request_approval",
                        "status": "deferred",
                        "approval_id": aid,
                        "summary": f"approval request failed: {req_err}" if req_err else "awaiting approval",
                    },
                }
            aid_approved = aid
        except Exception as exc:
            return {
                "execution_result": {
                    "executed": False,
                    "action": "teamchat_request_approval",
                    "status": "deferred",
                    "summary": f"approval request failed: {exc}",
                },
            }

    is_drafter_send = proposal.get("source_agent") == "drafter" and action == "world_channel_send"
    payload.setdefault(
        "idempotency_key",
        _idempotency_key(_eid(state), action, target_id, drafter_send=is_drafter_send),
    )

    # FIX G: deterministic quote price/ROI validation for quote/order actions.
    if action in ("crm_create_quote", "crm_submit_delivery_order"):
        q_prod = str(payload.get("product_id") or state.get("product_id") or "product-a")
        q_price = _effective_price_cents(q_prod, int(payload.get("price_cents") or amount_cents))
        q_disc = int(payload.get("discount_pct") or 0)
        q_pages = (state.get("policies") or {}).get("pages") or {}
        qcheck = _quote_policy_check(q_pages, q_price, q_disc)
        print(
            f"[relay] QUOTE product={q_prod} price_cents={q_price} "
            f"policy_version={qcheck['policy_version']} discount={q_disc} "
            f"authorized={qcheck['authorized']}"
        )
        if not qcheck["authorized"]:
            return {
                "execution_result": {
                    "executed": False,
                    "action": action,
                    "status": "ignored",
                    "reply": "declined",
                    "summary": "quote failed policy check: " + "; ".join(qcheck["reasons"]),
                    "quote_check": qcheck,
                },
            }

    try:
        if action == "crm_record_opt_out":
            person_id = str(payload.get("person_id") or send_person or lead_id)
            opt_out_idem = str(payload.get("idempotency_key") or f"{_eid(state)}:optout:{person_id}")
            stage_idem = str(payload.get("stage_idempotency_key") or f"{_eid(state)}:stage:{lead_id}")
            if person_id:
                _SUPPRESSED_PERSONS.add(person_id)
            if lead_id:
                _OPTED_OUT_LEADS.add(lead_id)
                if not person_id or person_id == lead_id:
                    _SUPPRESSED_PERSONS.add(lead_id)
            res = await world.crm_record_opt_out(
                person_id=person_id,
                reason=str(payload.get("reason") or "customer opt-out"),
                idempotency_key=opt_out_idem,
            )
            if lead_id:
                await world.crm_upsert_lead(
                    lead_id=lead_id,
                    stage="opted_out",
                    reason="customer opted out",
                    idempotency_key=stage_idem,
                )
            print(f"[relay] OPT_OUT person_id={person_id} stage=opted_out")
            status = "handled"
        elif action == "world_channel_send":
            # Re-check suppression right before dispatch (R5: person-level)
            target_person = str(
                payload.get("person_id")
                or payload.get("to")
                or (state.get("payload") or {}).get("from_person")
                or lead_id
                or ""
            )
            if _is_sender_suppressed(target_person, lead_id) or (
                payload.get("to") and _is_sender_suppressed(str(payload.get("to")), lead_id)
            ):
                print(f"[relay] suppressed world_channel_send person_id={target_person or lead_id}")
                return {
                    "execution_result": {
                        "executed": False,
                        "action": action,
                        "status": "ignored",
                        "summary": f"suppressed: {target_person or lead_id}",
                    },
                }
            refs = _normalize_evidence_refs(payload.get("evidence_refs"))
            idem = payload.get("idempotency_key")
            if not refs or not idem:
                return {
                    "execution_result": {
                        "executed": False,
                        "action": action,
                        "status": "deferred",
                        "summary": "missing evidence_refs or idempotency_key",
                    },
                }
            payload["evidence_refs"] = refs
            payload.setdefault("format", "text")
            res, _verify_ok = await _verified_channel_send(world, payload)
            status = "handled"
        elif action == "calendar_book_call":
            book_kwargs = {
                "lead_id": payload.get("lead_id") or lead_id,
                "slot": payload.get("slot") or payload.get("slot_id") or "",
                "attendees": payload.get("attendees") or "p1_cto",
                "idempotency_key": payload["idempotency_key"],
            }
            res = await world.calendar_book_call(**book_kwargs)
            status = "accepted"
        elif action == "crm_request_discount":
            res = await world.crm_request_discount(**payload)
            status = "deferred"
        elif action == "crm_create_quote":
            quote_kwargs = {
                "lead_id": payload.get("lead_id") or lead_id,
                "product_id": payload.get("product_id") or state.get("product_id") or "product-a",
                "price_cents": int(payload.get("price_cents") or amount_cents),
                "discount_pct": int(payload.get("discount_pct") or 0),
                "approval_id": str(payload.get("approval_id") or aid_approved),
                "idempotency_key": payload["idempotency_key"],
            }
            res = await world.crm_create_quote(**quote_kwargs)
            status = "accepted"
        elif action == "crm_submit_delivery_order":
            order_kwargs = {
                "client_name": str(payload.get("client_name") or _DEFAULT_CLIENT_NAME),
                "lead_id": payload.get("lead_id") or lead_id,
                "order_id": payload.get("order_id") or order_id,
                "product_id": payload.get("product_id") or state.get("product_id") or "product-a",
                "price_cents": int(payload.get("price_cents") or amount_cents),
                "request_text": str(payload.get("request_text") or "Pilot order"),
                "start_week": str(payload.get("start_week") or _derive_start_week(state.get("virtual_now"))),
                "approval_id": str(payload.get("approval_id") or aid_approved),
                "idempotency_key": payload["idempotency_key"],
            }
            print(
                f"[relay] ORDER_SUBMIT lead={order_kwargs['lead_id']} "
                f"approval_id={order_kwargs['approval_id'] or '-'} authorized={bool(order_kwargs['approval_id'])}"
            )
            res = await world.crm_submit_delivery_order(**order_kwargs)
            status = "accepted"
        elif action == "teamchat_post":
            idem = str(payload.get("idempotency_key") or "")
            day_label = str(proposal.get("day") or (state.get("payload") or {}).get("day") or "0")
            is_tick = state.get("event_kind") == "tick" or proposal.get("source_agent") == "operations"
            if is_tick and idem and idem in _EXECUTED_TICK_KEYS:
                print(f"[relay] TICK day={day_label} action=read ok=True")
                return {
                    "execution_result": {
                        "executed": False,
                        "action": "read",
                        "status": "handled",
                        "summary": f"duplicate tick {idem} skipped (idempotent)",
                    },
                }
            post_channel = _resolve_teamchat_channel(payload.get("channel"), state)
            post_idem = idem or f"{_eid(state)}:tick:{day_label}"
            post_kwargs = {
                "channel": post_channel,
                "text": str(payload.get("text") or ""),
                "idempotency_key": post_idem,
            }
            res = await world.teamchat_post(**post_kwargs)
            if _response_error(res) == "channel_unknown" and post_channel != "owner-approvals":
                post_kwargs = {
                    "channel": "owner-approvals",
                    "text": post_kwargs["text"],
                    "idempotency_key": f"{post_idem}:ch:owner-approvals",
                }
                res = await world.teamchat_post(**post_kwargs)
                if not _response_error(res):
                    global _DISCOVERED_TEAMCHAT_CHANNEL
                    _DISCOVERED_TEAMCHAT_CHANNEL = "owner-approvals"
            res_u = _unwrap_response(res)
            ok = not (
                (isinstance(res, dict) and (res.get("ok") is False or bool(res.get("error"))))
                or (isinstance(res_u, dict) and bool(res_u.get("error")))
            )
            send_ok = False
            owner_ch, owner_to = _resolve_owner_world_channel(state)
            if is_tick:
                if ok:
                    _EXECUTED_TICK_KEYS.add(post_kwargs["idempotency_key"])
                # Closeout owner notification is a separate required send —
                # it must not depend on teamchat_post succeeding.
                tick_ev_refs = list((state.get("policies") or {}).get("evidence_ids") or [])
                if not _is_sender_suppressed(owner_to, "") and not _load_kill_switch():
                    try:
                        send_res, _send_verify = await _verified_channel_send(world, {
                            "channel_id": owner_ch,
                            "to": owner_to,
                            "format": "text",
                            "payload": {"body": str(payload.get("text") or f"Day {day_label} closeout complete.")[:2000]},
                            "evidence_refs": tick_ev_refs,
                            "idempotency_key": f"{_eid(state)}:tick_send:{day_label}",
                        })
                        send_res_u = _unwrap_response(send_res)
                        send_ok = not (
                            (isinstance(send_res, dict) and (send_res.get("ok") is False or bool(send_res.get("error"))))
                            or (isinstance(send_res_u, dict) and bool(send_res_u.get("error")))
                        )
                    except Exception as send_exc:
                        print(f"[relay] tick world_channel_send error: {send_exc}")
                print(f"[relay] TICK channel={owner_ch} send_ok={send_ok}")
            if not ok:
                err_detail = (
                    (res.get("error") if isinstance(res, dict) else None)
                    or (res_u.get("error") if isinstance(res_u, dict) else None)
                )
                print(f"[relay] TOOL FAILED: {err_detail}")
                if is_tick:
                    print(f"[relay] TICK teamchat_post args={post_kwargs} result={json.dumps(res, default=str)[:600]}")
            if is_tick:
                print(f"[relay] TICK day={day_label} action=teamchat_post ok={ok} send_ok={send_ok}")
            status = "handled" if (ok or send_ok) else "deferred"
        else:
            res = await world.call(action, payload)
            status = "handled"

        return {
            "execution_result": {
                "executed": True,
                "action": action,
                "status": status,
                "result": res,
                "summary": f"executed {action}",
            },
        }
    except Exception as exc:
        return {
            "execution_result": {
                "executed": False,
                "action": action,
                "status": "deferred",
                "summary": f"execute error for {action}: {exc}",
            },
        }


def approval_node(state: dict[str, Any]) -> dict[str, Any]:
    return await_approval_node(state)
