"""Shared version state — read/write from anywhere without circular imports.

Both `relay_worker_graph` (which bumps the version on submit_order release)
and `relay_adapter` (which reads it for the deliver reply's served_by_version)
import this module. Because it's a single module object in `sys.modules`,
the bump on one side is immediately visible on the other.
"""
from __future__ import annotations

# Initial version — the sim has seen 1.0.x from earlier sessions, so start at 2.0.0
_CURRENT_VERSION = "2.0.0"
_RELEASE_COUNTER = 0


def bump_version() -> str:
    """Bump from 2.0.0 → 2.0.1, 2.0.2, 2.0.3, ...

    Returns the new version string.
    """
    global _CURRENT_VERSION, _RELEASE_COUNTER
    _RELEASE_COUNTER += 1
    parts = _CURRENT_VERSION.split(".")
    major = parts[0] if len(parts) > 0 else "2"
    minor = parts[1] if len(parts) > 1 else "0"
    _CURRENT_VERSION = f"{major}.{minor}.{_RELEASE_COUNTER}"
    return _CURRENT_VERSION


def current_version() -> str:
    """Read the current version — live, reflects any bump_version() calls."""
    return _CURRENT_VERSION