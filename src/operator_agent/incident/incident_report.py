"""Incident report rendering."""
from __future__ import annotations

from typing import Any


def render(investigation: dict[str, Any], remediation: dict[str, Any] | None = None) -> str:
    lines = [
        f"# Incident report",
        f"",
        f"**Symptom:** {investigation.get('symptom', '')}",
        f"**Confidence:** {investigation.get('confidence', 0)}",
        f"**Read-only:** {investigation.get('read_only', True)}",
        f"",
        f"## Evidence inspected",
    ]
    for f in investigation.get("evidence_inspected", []):
        lines.append(f"- {f}")
    if remediation:
        lines.append("")
        lines.append("## Recommended remediation (recommend-only)")
        lines.append(f"- action: {remediation.get('recommended_action')}")
        lines.append(f"- tier: {remediation.get('tier')}")
        lines.append(f"- requires_approval: {remediation.get('requires_approval')}")
    return "\n".join(lines)
