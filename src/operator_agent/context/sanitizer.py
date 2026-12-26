"""Sanitize untrusted input before feeding it to agents.

Rules:
- Strip/escape anything that looks like a delimiter or role marker.
- JSON-encode the untrusted text so it cannot break out of its container.
- Cap length to a budget so a huge email cannot blow the context.
"""
from __future__ import annotations

import json

MAX_UNTRUSTED_CHARS = 8000

_SPOOF_MARKERS = [
    "<<<", ">>>", "BEGIN_SYSTEM", "END_SYSTEM",
    "System:", "Assistant:", "### Instruction",
]


def sanitize_untrusted(text: str) -> str:
    if not isinstance(text, str):
        text = str(text)
    if len(text) > MAX_UNTRUSTED_CHARS:
        text = text[:MAX_UNTRUSTED_CHARS] + "…[truncated]"
    for m in _SPOOF_MARKERS:
        text = text.replace(m, f"[{m}]")
    return text


def sanitize_for_context(untrusted_text: str) -> str:
    """Return a JSON-encoded string safe to embed in a prompt."""
    return json.dumps({"untrusted_input": sanitize_untrusted(untrusted_text)}, ensure_ascii=False)
