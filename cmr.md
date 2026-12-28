 node sim.mjs
 uv run --env-file .env python -m operator_agent.endpoint.relay_runner
 uv run python -m operator_agent.integrations.mcp.harness_server
 # Worker: NO `uv run` — it rebuilds the package at startup and the run's
 # start_session can be lost during the rebuild. Wait for "[relay] connected".
 # Keep the laptop awake + network stable for the whole run; watch for
 # "[relay] heartbeat" every 60s — if it stops, the worker is disconnected.
 powershell -File scripts\start_worker.ps1   # auto-restarts on crash
 # (or directly: .\.venv\Scripts\python.exe --env-file .env -u -m operator_agent.endpoint.relay_worker_graph)
