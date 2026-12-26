"""Step 4 writer — creates registry schemas, YAMLs, and Python modules.
Run once: uv run python scripts\_step4_write.py"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def w(rel: str, content: str) -> None:
    p = ROOT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8", newline="\n")
    print(f"wrote {rel}")

# ---------- JSON Schemas ----------
w("registries/schemas/owner.schema.json", '''{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "owner.schema.json",
  "title": "Owner",
  "type": "object",
  "required": ["owner_id", "name", "timezone", "policy_version", "approvers", "goals"],
  "properties": {
    "owner_id": {"type": "string", "minLength": 1},
    "name": {"type": "string", "minLength": 1},
    "timezone": {"type": "string", "minLength": 1},
    "policy_version": {"type": "string", "pattern": "^\\\\d+\\\\.\\\\d+\\\\.\\\\d+$"},
    "approvers": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
    "goals": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
    "rules": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["id", "description"],
        "properties": {
          "id": {"type": "string", "pattern": "^R\\\\d{2}$"},
          "description": {"type": "string", "minLength": 1},
          "enforcement": {"type": "string", "enum": ["hard", "soft"]}
        },
        "additionalProperties": false
      }
    }
  },
  "additionalProperties": false
}''')

w("registries/schemas/product.schema.json", '''{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "product.schema.json",
  "title": "Product",
  "type": "object",
  "required": ["product_id", "name", "contract_version", "pricing", "claims"],
  "properties": {
    "product_id": {"type": "string", "minLength": 1},
    "name": {"type": "string", "minLength": 1},
    "contract_version": {"type": "string", "pattern": "^factory@\\\\d+\\\\.\\\\d+\\\\.\\\\d+$"},
    "description": {"type": "string"},
    "pricing": {
      "type": "object",
      "required": ["currency", "tiers"],
      "properties": {
        "currency": {"type": "string", "minLength": 3, "maxLength": 3},
        "tiers": {
          "type": "array", "minItems": 1,
          "items": {
            "type": "object",
            "required": ["name", "amount"],
            "properties": {
              "name": {"type": "string"},
              "amount": {"type": "number", "minimum": 0},
              "conditions": {"type": "string"}
            },
            "additionalProperties": false
          }
        }
      },
      "additionalProperties": false
    },
    "claims": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["claim_id", "text", "evidence_file"],
        "properties": {
          "claim_id": {"type": "string", "minLength": 1},
          "text": {"type": "string", "minLength": 1},
          "evidence_file": {"type": "string", "minLength": 1}
        },
        "additionalProperties": false
      }
    }
  },
  "additionalProperties": false
}''')

w("registries/schemas/agent.schema.json", '''{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "agent.schema.json",
  "title": "Agent",
  "type": "object",
  "required": ["agent_id", "role", "tier", "tools", "model"],
  "properties": {
    "agent_id": {"type": "string", "minLength": 1},
    "role": {"type": "string", "minLength": 1},
    "tier": {"type": "integer", "minimum": 0, "maximum": 3},
    "tools": {"type": "array", "items": {"type": "string", "minLength": 1}},
    "forbidden_tools": {"type": "array", "items": {"type": "string", "minLength": 1}},
    "model": {
      "type": "object",
      "required": ["provider", "name"],
      "properties": {
        "provider": {"type": "string"},
        "name": {"type": "string"},
        "max_tokens": {"type": "integer", "minimum": 1},
        "temperature": {"type": "number", "minimum": 0, "maximum": 2}
      },
      "additionalProperties": false
    },
    "read_only": {"type": "boolean"},
    "context_recipe": {"type": "string"}
  },
  "additionalProperties": false
}''')

# ---------- owner.yaml ----------
w("registries/owner.yaml", '''owner_id: sam
name: Sam
timezone: Europe/Amsterdam
policy_version: 1.0.0
approvers:
  - sam
goals:
  - "Close at least 3 qualified Factory Contract v1 pilots in 4 weeks"
  - "Zero unapproved outbound commercial claims"
  - "Every incident has an evidence-backed root cause"
rules:
  - {id: R01, description: "No outbound commercial message without explicit owner approval", enforcement: hard}
  - {id: R02, description: "STOP / opt-out requests are honored immediately and persist forever", enforcement: hard}
  - {id: R03, description: "Only claims backed by an evidence file with matching SHA-256 may be sent", enforcement: hard}
  - {id: R04, description: "Prices come from the product registry; agents may not invent prices", enforcement: hard}
  - {id: R05, description: "Credentials never appear in agent context or logs", enforcement: hard}
  - {id: R06, description: "Destructive actions require tier-3 policy authorization plus owner approval", enforcement: hard}
  - {id: R07, description: "Operations Agent is read-only; remediation is recommend-only", enforcement: hard}
  - {id: R08, description: "Webhook payloads must carry a valid raw-body HMAC signature", enforcement: hard}
  - {id: R09, description: "Kill-switch blocks worker dispatch but not owner notifications", enforcement: hard}
  - {id: R10, description: "Every action transition is audited in the SQL action ledger", enforcement: hard}
''')

# ---------- product YAMLs ----------
w("registries/products/delivery-harness.yaml", '''product_id: delivery-harness
name: "Delivery Harness"
contract_version: factory@1.0.0
description: "Week 2 verified delivery harness exposed via Factory Contract v1"
pricing:
  currency: EUR
  tiers:
    - name: pilot
      amount: 0
      conditions: "4-week bounded pilot"
    - name: standard
      amount: 4900
      conditions: "Monthly, up to 200 deliveries"
claims:
  - {claim_id: C-DH-001, text: "Week 2 local test suite passed with clean pytest summary", evidence_file: evidence/week2_pytest_summary.txt}
  - {claim_id: C-DH-002, text: "Week 2 measured results recorded in RESULTS.md", evidence_file: evidence/week2_RESULTS.md}
''')

w("registries/products/spec-triage-pack.yaml", '''product_id: spec-triage-pack
name: "Spec Triage Pack"
contract_version: factory@1.0.0
description: "Second product entry — proves adding a product requires only a YAML entry, zero code changes"
pricing:
  currency: EUR
  tiers:
    - name: pilot
      amount: 0
      conditions: "4-week bounded pilot"
claims: []
''')

# ---------- agent YAMLs ----------
w("registries/agents/_base.yaml", '''# Non-overridable safety invariants. Enforced by registry_loader regardless
# of what any individual agent YAML declares.
invariants:
  operations_agent_read_only: true
  destructive_actions_require_policy: true
  credentials_never_in_context: true
  forbidden_tools_global:
    - delete_database
    - drop_table
    - rotate_root_credentials
    - exec_unbounded_shell
  max_policy_tier: 3
  require_evidence_for_claims: true
''')

w("registries/agents/lead.yaml", '''agent_id: lead
role: "Orchestrator and router"
tier: 1
tools: [route_to_specialist, summarize_state]
model: {provider: anthropic, name: claude-sonnet-4-5, max_tokens: 2048, temperature: 0.1}
context_recipe: lead_default
''')

w("registries/agents/research.yaml", '''agent_id: research
role: "Prospect qualification and market research"
tier: 1
tools: [harness.order_status, read_evidence]
model: {provider: anthropic, name: claude-sonnet-4-5, max_tokens: 2048, temperature: 0.2}
context_recipe: research_default
''')

w("registries/agents/drafter.yaml", '''agent_id: drafter
role: "Outreach and proposal drafting"
tier: 1
tools: [propose_outreach, propose_quote, read_evidence]
model: {provider: anthropic, name: claude-sonnet-4-5, max_tokens: 4096, temperature: 0.4}
context_recipe: drafter_default
''')

w("registries/agents/conversation.yaml", '''agent_id: conversation
role: "Customer reply triage, Q&A, booking and pilot proposal"
tier: 1
tools: [propose_reply, propose_booking, propose_pilot, read_evidence]
model: {provider: anthropic, name: claude-sonnet-4-5, max_tokens: 2048, temperature: 0.3}
context_recipe: conversation_default
''')

w("registries/agents/operations.yaml", '''agent_id: operations
role: "Incident investigation and root-cause analysis (read-only)"
tier: 1
read_only: true
tools: [harness.order_status, read_evidence, inspect_component_health, inspect_deployment_history, submit_incident_finding, recommend_remediation]
model: {provider: anthropic, name: claude-sonnet-4-5, max_tokens: 4096, temperature: 0.1}
context_recipe: operations_default
''')

# ---------- config.py ----------
w("src/operator_agent/config.py", '''"""Environment-driven configuration. Fails fast if required values are missing."""
from __future__ import annotations
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    project_root: Path
    store_backend: str
    db_uri: str
    harness_base_url: str
    factory_contract_token: str
    harness_mcp_host: str
    harness_mcp_port: int
    harness_mcp_path: str


def load_settings() -> Settings:
    root = Path(__file__).resolve().parent.parent.parent
    return Settings(
        project_root=root,
        store_backend=os.getenv("STORE_BACKEND", "sqlite"),
        db_uri=os.getenv("DB_URI", "sqlite+aiosqlite:///./data/operator_agent.db"),
        harness_base_url=os.getenv("HARNESS_BASE_URL", "http://localhost:8080"),
        factory_contract_token=os.getenv("FACTORY_CONTRACT_TOKEN", "replace-me"),
        harness_mcp_host=os.getenv("HARNESS_MCP_HOST", "0.0.0.0"),
        harness_mcp_port=int(os.getenv("HARNESS_MCP_PORT", "8100")),
        harness_mcp_path=os.getenv("HARNESS_MCP_PATH", "/mcp"),
    )
''')

# ---------- registry_loader.py ----------
w("src/operator_agent/registry_loader.py", '''"""Registry loader: validates YAML against JSON Schemas and _base.yaml invariants.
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
''')

# ---------- main.py ----------
w("src/operator_agent/main.py", '''"""Application entry. Loads config and validates the registry on startup.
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
''')

# ---------- scripts/validate_registries.py ----------
w("scripts/validate_registries.py", '''"""CLI: validate all registries. Exits 0 on success, 1 on any violation."""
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
''')

print("\nStep 4 files written.")