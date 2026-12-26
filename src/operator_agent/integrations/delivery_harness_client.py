"""In-process client for the Week 2 Delivery Harness — Factory Contract v1.

The harness exposes submit_order / order_status as plain Python functions
(no HTTP server). We import them directly and never modify the harness.

Contract (confirmed from factory.py):
  submit_order(o: dict, done=None) -> dict
      o["order_id"] required; returns {"accepted": True, "product_id": ..., "message": ...}
  order_status(order_id: str) -> dict
      returns {"order_id", "state", "stage", "note"} + optional release/defaults/open_questions
  describe() -> dict
      returns {"contract_version": "1", "name", "version", "harnesses", "models"}
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any


_HARNESS_ROOT = Path(
    os.getenv("HARNESS_ROOT", r"D:\TR2\week2\verified-delivery-harness")
)


def _ensure_harness_on_path() -> None:
    """Add harness root and src to sys.path so `import factory` and
    `from config import settings` both resolve."""
    for p in (_HARNESS_ROOT, _HARNESS_ROOT / "src"):
        sp = str(p)
        if sp not in sys.path:
            sys.path.insert(0, sp)


class DeliveryHarnessError(Exception):
    """Raised when a harness call fails or returns an unexpected shape."""


class DeliveryHarnessClient:
    """Thin in-process wrapper over Factory Contract v1."""

    def __init__(self) -> None:
        _ensure_harness_on_path()
        try:
            import factory as _factory
        except Exception as exc:
            raise DeliveryHarnessError(
                f"Cannot import Week 2 harness from {_HARNESS_ROOT}: {exc}"
            ) from exc
        self._factory = _factory

    async def submit_order(self, order_payload: dict) -> dict[str, Any]:
        if "order_id" not in order_payload:
            raise DeliveryHarnessError(
                "submit_order requires 'order_id' in order_payload"
            )
        try:
            return self._factory.submit_order(order_payload)
        except Exception as exc:
            raise DeliveryHarnessError(f"submit_order failed: {exc}") from exc

    async def order_status(self, order_id: str) -> dict[str, Any]:
        try:
            return self._factory.order_status(order_id)
        except Exception as exc:
            raise DeliveryHarnessError(f"order_status failed: {exc}") from exc

    def describe(self) -> dict[str, Any]:
        try:
            return self._factory.describe()
        except Exception as exc:
            raise DeliveryHarnessError(f"describe failed: {exc}") from exc