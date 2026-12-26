"""Registry loader: validates YAML against JSON Schemas and _base.yaml invariants.
Fails closed: any violation raises RegistryError and aborts startup."""
from __future__ import annotations
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jsonschema
import yaml


class RegistryError(Exception):
    """Raised when a registry file is invalid. Startup must abort."""


@dataclass(frozen=True)
class LoadedRegistry:
    owner: dict[str, Any]
    products: dict[str, dict[str, Any]]
    agents: dict[str, dict[str, Any]]
    base_invariants: dict[str, Any]
    hashes: dict[str, str]


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise RegistryError(f"Missing registry file: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise RegistryError(f"YAML parse error in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RegistryError(f"Registry file {path} must be a mapping")
    return data


def _validate(data: dict[str, Any], schema_path: Path, source: Path) -> None:
    if not schema_path.is_file():
        raise RegistryError(f"Missing schema: {schema_path}")
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    try:
        jsonschema.validate(instance=data, schema=schema)
    except jsonschema.ValidationError as exc:
        raise RegistryError(
            f"Schema violation in {source}: {exc.message} (path={list(exc.absolute_path)})"
        ) from exc


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _enforce_invariants(agent_id: str, agent: dict[str, Any], base: dict[str, Any]) -> None:
    inv = base.get("invariants", {})
    if inv.get("operations_agent_read_only") and agent_id == "operations":
        if not agent.get("read_only", False):
            raise RegistryError(
                "Invariant violation: operations agent must declare read_only: true"
            )
    forbidden = set(inv.get("forbidden_tools_global", []))
    overlap = forbidden.intersection(agent.get("tools", []))
    if overlap:
        raise RegistryError(
            f"Invariant violation: agent '{agent_id}' declares forbidden tools: {sorted(overlap)}"
        )
    max_tier = inv.get("max_policy_tier", 3)
    if agent.get("tier", 0) > max_tier:
        raise RegistryError(
            f"Invariant violation: agent '{agent_id}' tier {agent['tier']} exceeds max {max_tier}"
        )


def load_registry(project_root: Path) -> LoadedRegistry:
    reg_root = project_root / "registries"
    schema_root = reg_root / "schemas"

    base_path = reg_root / "agents" / "_base.yaml"
    base = _load_yaml(base_path)
    if "invariants" not in base:
        raise RegistryError("_base.yaml must contain an 'invariants' mapping")

    owner_path = reg_root / "owner.yaml"
    owner = _load_yaml(owner_path)
    _validate(owner, schema_root / "owner.schema.json", owner_path)

    products: dict[str, dict[str, Any]] = {}
    for p in sorted((reg_root / "products").glob("*.yaml")):
        data = _load_yaml(p)
        _validate(data, schema_root / "product.schema.json", p)
        pid = data["product_id"]
        if pid in products:
            raise RegistryError(f"Duplicate product_id: {pid}")
        products[pid] = data

    if not products:
        raise RegistryError("No products found in registries/products")

    agents: dict[str, dict[str, Any]] = {}
    for p in sorted((reg_root / "agents").glob("*.yaml")):
        if p.name == "_base.yaml":
            continue
        data = _load_yaml(p)
        _validate(data, schema_root / "agent.schema.json", p)
        aid = data["agent_id"]
        if aid in agents:
            raise RegistryError(f"Duplicate agent_id: {aid}")
        _enforce_invariants(aid, data, base)
        agents[aid] = data

    required_agents = {"lead", "research", "drafter", "conversation", "operations"}
    missing = required_agents - set(agents)
    if missing:
        raise RegistryError(f"Missing required agents: {sorted(missing)}")

    hashes: dict[str, str] = {}
    for p in [base_path, owner_path,
              *sorted((reg_root / "products").glob("*.yaml")),
              *sorted((reg_root / "agents").glob("*.yaml"))]:
        hashes[str(p.relative_to(project_root))] = _sha256(p)

    return LoadedRegistry(
        owner=owner,
        products=products,
        agents=agents,
        base_invariants=base["invariants"],
        hashes=hashes,
    )
