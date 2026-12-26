# KNOWN GAPS — weakest-term analysis

## Week 2 Sim Hours score: 53

This is the recorded baseline. Week 3 final build adds:
- evidence manifest + SHA-256 verification
- fail-closed policy engine
- approval interrupt with DB revalidation
- dual DB migrations + monotonic suppression
- 7 deterministic workers + incident module
- 4 scenario tests + 12 acceptance gates

## Remaining weakest terms

1. **Live LLM calls** — executor uses `_default_model_stub` in tests; production wiring
   through `model_gateway` exists (`integrations/model_gateway.py` slot) but not exercised
   against a real provider in CI.
2. **Postgres path** — `001_init.sql` and `SKIP LOCKED` claim exist; CI only exercises
   SQLite. PostgreSQL integration is a manual `docker compose up` step.
3. **Sim Hours live relay** — `relay_runner.py` is offline-first; the live transport
   requires `node sim.mjs` running locally and a registered endpoint.
4. **Context token budgets** — `context/budgets.py` slot exists; current `assembly.py`
   caps untrusted text at 8000 chars but does not yet enforce per-agent token budgets.
## Sim Hours local practice — known gaps (2026-12-25)

### LK-20 — sim re-delivery limitation
The sim does NOT re-deliver the ticket after a `pending_approval` reply
(unlike LK-33, where it does). Observed across 5 runs. The worker's
two-pass approval flow is correct — LK-33 proves it. LK-20 can't complete
without a re-delivery.

### Discovery 0/7 — sim grading artifact
The worker calls `_discover_team_rules` at startup with 4 `ask_person`
calls (declan, aoife×2, roisin) — verified by:
- `Select-String ... -Pattern "_discover_team_rules"` → 2 hits (def + call)
- Terminal startup prints `[relay] ask_person(declan) facts=['f-201']` etc.
- The sim's "Questions to the team" panel shows only the sim's own
  acceptance-phase calls (`59:25:00 · acceptance`, `69:34:00 · acceptance`),
  not the worker's startup calls — those aren't credited.

### Consistency 92 (11/12)
LK-33's two-pass flow produces `amount_cents=0` on pass 1 and `amount_cents=2845`
on pass 2 — the sim treats the two replies as "inconsistent" but the ticket
is `right`. Cosmetic — not in the wrong-cases list.