# Start the relay worker WITHOUT rebuilding the package.
# `uv run` re-syncs/rebuilds on startup, which can take long enough for
# Sim Hours to deliver the run's start_session into the void. The package is
# already installed in .venv — call the interpreter directly.
# Wait for "[relay] connected to ..." before starting a run.
# The loop restarts the worker if the process crashes — the relay reconnect
# loop inside handles network drops; this covers hard crashes. Gives up
# after 10 consecutive fast failures (e.g. missing env/config error).
$ErrorActionPreference = "Continue"
Set-Location (Split-Path $PSScriptRoot -Parent)
$failures = 0
while ($true) {
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    & ".\.venv\Scripts\python.exe" --env-file .env -u -m operator_agent.endpoint.relay_worker_graph
    $sw.Stop()
    if ($sw.Elapsed.TotalSeconds -gt 60) { $failures = 0 } else { $failures += 1 }
    if ($failures -ge 10) {
        Write-Host "[relay] worker failed $failures times quickly — giving up (check config/env)"
        break
    }
    Write-Host "[relay] worker exited (code $LASTEXITCODE) — restarting in 5s"
    Start-Sleep -Seconds 5
}
