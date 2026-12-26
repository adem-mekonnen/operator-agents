"""Evidence reader — read-only access to manifest + evidence files."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class EvidenceReader:
    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root
        self._manifest_path = project_root / "evidence" / "manifest.json"

    def manifest(self) -> dict[str, Any]:
        return json.loads(self._manifest_path.read_text(encoding="utf-8"))

    def read_file(self, name: str) -> str:
        target = self.project_root / "evidence" / name
        return target.read_text(encoding="utf-8")

    def list_files(self) -> list[str]:
        return sorted(self.manifest().keys())
