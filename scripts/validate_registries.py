"""CLI: validate all registries. Exits 0 on success, 1 on any violation."""
from __future__ import annotations
import sys
from pathlib import Path

from operator_agent.registry_loader import RegistryError, load_registry


def main() -> int:
    project_root = Path(__file__).resolve().parent.parent
    try:
        reg = load_registry(project_root)
    except RegistryError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 1
    print(f"VALID: {len(reg.products)} products, {len(reg.agents)} agents")
    print("agents:", ", ".join(sorted(reg.agents)))
    print("hashes:")
    for k, v in sorted(reg.hashes.items()):
        print(f"  {k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
