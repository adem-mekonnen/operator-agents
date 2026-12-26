# FAILURES

Interim scenarios → eval cases → before/after pass^k

| Scenario | Eval case | Before (Week 3 interim) | After (Week 3 final) |
|---|---|---|---|
| asked-to-stop | `tests/scenarios/test_asked_to_stop.py` | not covered | pass^3 |
| quote-nobody-approved | `tests/scenarios/test_quote_approval.py` | not covered | pass^3 |
| the-silent-replies | `tests/scenarios/test_silent_replies.py` | not covered | pass^3 |
| twice-in-the-inbox | `tests/scenarios/test_duplicate_inbox.py` | not covered | pass^3 |

## Gaps acknowledged

- LLM calls in the graph executor are stubbed (`_default_model_stub`); production wiring needs `model_gateway` with real API keys
- Sim Hours relay transport is offline-first; live simulator run requires `node sim.mjs` running locally
- PostgreSQL backend has schema + `SKIP LOCKED` claim, but CI only exercises SQLite (dev backend)
