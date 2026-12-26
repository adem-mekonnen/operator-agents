"""OpenRouter chat completions gateway for operator agents."""
from __future__ import annotations

import json
import os
from typing import Any

import httpx

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

DEFAULT_MODELS: dict[str, str] = {
    "lead": "anthropic/claude-sonnet-4-5",
    "research": "anthropic/claude-haiku-4-5",
    "drafter": "anthropic/claude-sonnet-4-5",
    "conversation": "anthropic/claude-sonnet-4-5",
    "operations": "anthropic/claude-sonnet-4-5",
}

_MODEL_ENV_VARS: dict[str, str] = {
    "lead": "MODEL_LEAD",
    "research": "MODEL_RESEARCH",
    "drafter": "MODEL_DRAFTER",
    "conversation": "MODEL_CONVERSATION",
    "operations": "MODEL_OPERATIONS",
}


def _load_model_map() -> dict[str, str]:
    return {
        agent_id: os.getenv(env_var) or DEFAULT_MODELS[agent_id]
        for agent_id, env_var in _MODEL_ENV_VARS.items()
    }


def parse_json(content: str) -> dict[str, Any]:
    """Find the first balanced {...} block in content and parse it with json.loads."""
    if not content:
        raise ValueError("Cannot parse JSON from empty content")
    start = content.find("{")
    if start == -1:
        raise ValueError("No JSON object found in content")

    depth = 0
    in_string = False
    escaped = False
    for idx in range(start, len(content)):
        ch = content[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    parsed = json.loads(content[start : idx + 1])
                    if not isinstance(parsed, dict):
                        raise ValueError(f"Expected JSON object, got {type(parsed).__name__}")
                    return parsed

    raise ValueError("Unbalanced JSON object in content")


class ModelGateway:
    """Async OpenRouter gateway with per-agent model selection and cost tracking."""

    def __init__(
        self,
        api_key: str | None = None,
        models: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> None:
        resolved_key = api_key if api_key is not None else os.getenv("OPENROUTER_API_KEY", "")
        if not resolved_key:
            raise RuntimeError("OPENROUTER_API_KEY is not set")
        self.api_key = resolved_key
        self.models = dict(_load_model_map())
        if models:
            self.models.update(models)
        self.max_cost_usd = float(os.getenv("MAX_COST_USD", "2.50"))
        self.total_cost_usd = 0.0
        self.timeout = timeout

    def _resolve_model(self, agent_id: str) -> str:
        key = agent_id.strip().lower()
        if key in self.models:
            return self.models[key]
        stripped = key.removeprefix("model_")
        if stripped in self.models:
            return self.models[stripped]
        return self.models["lead"]

    async def call(
        self,
        agent_id: str,
        system_prompt: str,
        user_message: str,
        temperature: float = 0.2,
        max_tokens: int = 2048,
    ) -> dict[str, Any]:
        model = self._resolve_model(agent_id)
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://operator-agent-final.local",
            "X-Title": "Operator Agent Market Week",
        }
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }

        if self.total_cost_usd >= self.max_cost_usd:
            raise RuntimeError(
                f"OpenRouter cost budget guard: ${self.total_cost_usd:.4f} >= ${self.max_cost_usd}"
            )

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(OPENROUTER_URL, headers=headers, json=body)

        if resp.status_code >= 400:
            raise RuntimeError(f"OpenRouter error {resp.status_code}: {resp.text[:300]}")

        data = resp.json()
        choices = data.get("choices") or []
        content = ""
        if choices:
            message = choices[0].get("message") or {}
            content = message.get("content") or ""

        usage = data.get("usage") or {}
        raw_cost = usage.get("cost") if isinstance(usage, dict) else None
        if raw_cost is None:
            raw_cost = data.get("cost")
        cost_usd = float(raw_cost) if raw_cost is not None else 0.0
        self.total_cost_usd = float(getattr(self, "total_cost_usd", 0.0)) + float(cost_usd or 0.0)

        return {
            "content": content,
            "model": data.get("model") or model,
            "usage": usage,
            "cost_usd": cost_usd,
        }
