"""Read-only incident investigator. Never executes side effects."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from operator_agent.incident.evidence_reader import EvidenceReader


class Investigator:
    def __init__(self, project_root: Path) -> None:
        self.reader = EvidenceReader(project_root)

    def investigate(self, *, symptom: str) -> dict[str, Any]:
        """Return an evidence-backed finding. Read-only."""
        files = self.reader.list_files()
        return {
            "symptom": symptom,
            "evidence_inspected": files,
            "hypothesis": f"Investigation for: {symptom}",
            "confidence": 0.5,
            "read_only": True,
        }
