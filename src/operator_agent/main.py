"""Application entry. Loads config and validates the registry on startup.
If the registry is invalid, the process exits non-zero (fail-closed)."""
from __future__ import annotations
import sys

from operator_agent.config import load_settings
from operator_agent.registry_loader import RegistryError, load_registry


def main() -> int:
    settings = load_settings()
    try:
        reg = load_registry(settings.project_root)
    except RegistryError as exc:
        print(f"[startup] REGISTRY FAILURE: {exc}", file=sys.stderr)
        return 2
    print(
        f"[startup] OK — owner={reg.owner['owner_id']} "
        f"policy_version={reg.owner['policy_version']} "
        f"products={len(reg.products)} agents={len(reg.agents)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
