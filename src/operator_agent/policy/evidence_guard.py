"""Evidence guard: every commercial claim must bind to a verified evidence file.

Uses evidence/manifest.json (SHA-256 per file) written in Step 3.
Claims are looked up by claim_id in product registry; evidence_file must:
  - exist inside evidence/
  - have the exact SHA-256 recorded in manifest.json
  - not be modified since Step 3
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


class EvidenceGuardError(Exception):
    """Raised when a claim cannot be verified."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(project_root: Path) -> dict[str, dict[str, Any]]:
    manifest_path = project_root / "evidence" / "manifest.json"
    if not manifest_path.is_file():
        raise EvidenceGuardError(
            f"Evidence manifest missing: {manifest_path} — run build_evidence_manifest.py"
        )
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def verify_claim(
    claim_id: str,
    evidence_file: str,
    project_root: Path,
    registry_products: dict[str, dict[str, Any]],
) -> None:
    """Raise EvidenceGuardError if claim cannot be verified."""
    if not claim_id:
        raise EvidenceGuardError("Missing claim_id")

    # Find the claim in any product registry entry.
    found = None
    for product in registry_products.values():
        for c in product.get("claims", []):
            if c.get("claim_id") == claim_id:
                found = c
                break
        if found:
            break
    if not found:
        raise EvidenceGuardError(f"Unknown claim_id '{claim_id}' — not in any product registry")

    # evidence_file must match what is recorded for this claim
    if found["evidence_file"] != evidence_file:
        raise EvidenceGuardError(
            f"Claim '{claim_id}' declares evidence_file '{found['evidence_file']}' "
            f"but '{evidence_file}' was supplied"
        )

    # File must live under evidence/ (path traversal protection)
    ev_root = (project_root / "evidence").resolve()
    target = (project_root / evidence_file).resolve()
    try:
        target.relative_to(ev_root)
    except ValueError:
        raise EvidenceGuardError(
            f"evidence_file '{evidence_file}' escapes evidence/ directory"
        )

    if not target.is_file():
        raise EvidenceGuardError(f"Evidence file not found: {target}")

    # SHA-256 must match manifest
    manifest = load_manifest(project_root)
    fname = Path(evidence_file).name
    if fname not in manifest:
        raise EvidenceGuardError(
            f"Evidence file '{fname}' not in manifest.json — tampering suspected"
        )
    expected = manifest[fname]["sha256"]
    actual = _sha256(target)
    if actual != expected:
        raise EvidenceGuardError(
            f"Evidence file '{fname}' SHA-256 mismatch: "
            f"expected {expected[:12]}…, got {actual[:12]}…"
        )


def verify_proposal_claims(
    proposal: dict[str, Any],
    project_root: Path,
    registry_products: dict[str, dict[str, Any]],
) -> None:
    """A proposal carries a list of {claim_id, evidence_file} — verify all."""
    for claim in proposal.get("claims", []):
        verify_claim(
            claim_id=claim.get("claim_id", ""),
            evidence_file=claim.get("evidence_file", ""),
            project_root=project_root,
            registry_products=registry_products,
        )
