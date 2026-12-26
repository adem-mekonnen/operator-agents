 node sim.mjs
 uv run --env-file .env python -m operator_agent.endpoint.relay_runner
 uv run python -m operator_agent.integrations.mcp.harness_server
 uv run --env-file .env python -m operator_agent.endpoint.relay_worker_graph