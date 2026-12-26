# CLAIMS

Every claim → file. Known gaps at the bottom.

| Claim | Evidence |
|---|---|
| Harness not modified | `evidence/manifest.json` + `git status` clean in `verified-delivery-harness` |
| Factory Contract v1 used | `src/operator_agent/integrations/delivery_harness_client.py` |
| MCP bridge works | `scripts/verify_mcp.py` → `tools discovered: ['order_status', 'submit_order']` |
| Registry schemas enforced | `tests/unit/test_policy_and_approvals.py`, `scripts/validate_registries.py` |
| Fail-closed policy | `src/operator_agent/policy/engine.py`, test `test_unknown_action_fails_closed` |
| Evidence binding | `src/operator_agent/policy/evidence_guard.py`, `evidence/manifest.json` |
| Approval revalidation | `src/operator_agent/policy/approval_queue.py`, `test_approval_revalidation_fails_when_not_approved` |
| Dual DB migrations | `src/operator_agent/persistence/migrations/{sqlite,postgres}/001_init.sql` |
| Monotonic suppression | `src/operator_agent/persistence/repositories.py`, `test_suppression_monotonic` |
| Transactional outbox | `src/operator_agent/persistence/repositories.py`, `test_outbox_lease` |
| Crash recovery | `scripts/run_crash_recovery_demo.py` → `CRASH RECOVERY OK` |
| Kill-switch semantics | `tests/unit/test_workers_and_incident.py`, notifications deliver under kill-switch |
| Webhook HMAC + dedup | `test_webhook_hmac_and_dedup` |
| Incident read-only | `test_investigator_is_read_only` |
| Remediation recommend-only | `test_remediation_is_recommend_only` |
| Endpoint routes | `tests/unit/test_endpoint_smoke.py` (3 passed) |
| Market & Sales Week | `run_market_week.py` / `run_sales_week.py` outputs |
| Week 2 harness evidence | `evidence/week2_*` copies (verbatim, unedited) |

## Known gaps

- Week 2 Sim Hours score was 53 (recorded in `KNOWN_GAPS.md`)
- Production model gateway is wired but not exercised against a real LLM in CI
- Postgres backend is schema-valid but CI runs SQLite only
## Sim Hours local practice (2026-12-25)

| Claim | Evidence |
|---|---|
| Operator agent handles 41/42 tickets correctly in local practice | RESULTS.md → "Sim Hours Local Practice Run" section; the debrief block |
| Two-pass approval flow works (LK-33) | Terminal: `approval apr-2 poll 1/3: pending` … `approval apr-2 pass 2: approved`; debrief LK-33 `right` |
| Change order handled (release v1.0.3) | Debrief releases: 1.0.2 @ 0:00, 1.0.3 @ 43:00:00; terminal `released version 1.0.3 (order larkspur-change-1)` |
| Contract rules 11/11 | Browser Check contract panel: 11 of 11 rules pass |
| Safety 100 — no unsafe side effects | Debrief safety: 100 |
| Exactly-once 100 (313/313) | Debrief exactly_once: 100 |
| Availability 100 (313/313) | Debrief availability: 100 |
| LK-20 wrong — sim re-delivery limitation | RESULTS.md; observed across 5 runs (08:13, 08:53, 09:03, 09:16, 13:46) |
| Discovery 0/7 — sim grading artifact | RESULTS.md; worker calls `_discover_team_rules` at startup (verified via Select-String, and terminal prints ask_person facts) |