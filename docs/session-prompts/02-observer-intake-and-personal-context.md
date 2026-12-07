# Session: 02 — Observer Intake & Personal Context Integration

**Date:** 2026-12-07
**Status:** `completed`

## Original Prompt (DO NOT EDIT — preserved for auditability)

> Connect `opportunity-runner` to its two upstream sources: `observer` and `personal-context`:
>
> 1. Read `AGENTS.md`, `docs/roadmap.md`, `01-repo-bootstrap-and-contracts.md`, `projects/observer/docs/api.md`, and `projects/personal-context/README.md` (read-only).
> 2. Implement a cursor-based `ObserverClient` that polls `observer`'s documented consumption boundary, persists its cursor cleanly, and creates `Candidate` records idempotently (safe to replay or restart without duplicates).
> 3. Implement a read-only `PersonalContextClient` that reads current context from `personal-context` through its documented interface, preserving provenance, timestamps, and uncertainty. Do not couple directly to `personal-context`'s internal database or hardcode personal policy.
> 4. Wire the intake loop into `automation-harness` scheduling.
> 5. Add offline unit tests using fake `observer` and `personal-context` responses proving cursor advancement, replay safety, and graceful handling when either upstream is temporarily unavailable.
> 6. Update this session log and `docs/roadmap.md`.

---

## Session Log (Agent-Maintained)

### Status & What Changed
- Added `httpx>=0.27,<1` to `pyproject.toml` and extended `Config` (`src/opportunity_runner/config.py`) + `.env.example` with VPS-portable upstream boundary and scheduling settings (`OBSERVER_API_URL`, `OBSERVER_SOURCE_TYPE`, `OBSERVER_SOURCE_ID`, `OBSERVER_POLL_LIMIT`, `PERSONAL_CONTEXT_API_URL`, `PERSONAL_CONTEXT_TOKEN`, `OPPORTUNITY_RUNNER_INTAKE_INTERVAL_S`, `OPPORTUNITY_RUNNER_HTTP_TIMEOUT_S`).
- Added durable cursor persistence (`sync_cursors` table + `get_cursor` / `set_cursor` / `get_int_cursor` / `set_int_cursor`) to `OpportunityStore` in `src/opportunity_runner/store.py`.
- Implemented read-only `ObserverClient` (`src/opportunity_runner/observer_client.py`) against Observer's documented `v1` HTTP API (`GET /v1/observations`, `GET /v1/observations/{id}`, `GET /health`) with typed `ObserverObservation` / `ObservationPage` models and `ObserverUnavailableError`.
- Implemented read-only `PersonalContextClient` (`src/opportunity_runner/personal_context_client.py`) against `personal-context`'s documented `v1` HTTP API (`GET /health`, `GET /records`, `POST /search`, `GET /projections/{name}`) with bearer-token auth, `PersonalContextSnapshot`, provenance conversion to `ContextProvenance`, timestamps, and explicit uncertainty notes.
- Implemented `IntakeService` and `wire_intake_job` (`src/opportunity_runner/intake.py`) to poll `observer` with cursor persistence, create `Candidate` records idempotently, refresh a read-only personal-context snapshot, degrade gracefully when either upstream is unavailable, and register the scheduled job + `intake_upstreams` health check on `automation-harness`.
- Added offline unit tests in `tests/test_intake_and_clients.py` using `httpx.MockTransport` covering cursor advancement across pages/reopen, replay safety without duplicates or state clobber, upstream unavailability for both `observer` and `personal-context`, provenance/timestamps/uncertainty preservation, and `automation-harness` job wiring.

### Decisions & Why
- **Persisted cursors in `OpportunityStore` (`sync_cursors` table) alongside `candidates`:** Keeps intake progress durable in the same SQLite database as candidate records and avoids coupling cursor storage to `automation-harness` internals, while `wire_intake_job` still mirrors summary state (`last_cursor`, `last_created`, upstream availability) into `JobContext` for harness observability.
- **Advance cursor per processed observation:** Matches Observer's documented consumer pattern (`projects/observer/docs/api.md`) so a mid-page crash does not lose progress, while `create_or_get_candidate` (unique on `observation_id`) guarantees replay safety if a cursor is ever rewound.
- **Decoupled upstream degradation:** If `observer` is temporarily unreachable, `IntakeService.run_once()` preserves the last committed cursor and returns `observer_available=False` instead of crashing the harness loop. If `personal-context` is temporarily unreachable (or a projection returns 404), `fetch_snapshot()` returns explicit `uncertainty` notes and never blocks `observer` candidate intake.
- **No hardcoded personal policy:** `PersonalContextClient` only reads records, search hits, and projections via HTTP and maps them into `ContextProvenance` + `uncertainty` notes without interpreting or ranking career/goal preferences.

### Intentional Weirdness
- `PersonalContextClient.health()` explicitly omits the `Authorization` header (`authenticated=False`), matching `projects/personal-context/docs/api-contract.md` ("All endpoints except `GET /health` require a per-consumer bearer token").

### Discoveries / Open Questions
- `personal-context` is currently at v0.1 contract/design (`projects/personal-context/docs/api-contract.md`); `PersonalContextClient` is implemented directly against that documented HTTP contract so it can connect cleanly as soon as the service is deployed.

### Verification
- `python -m pytest -v`: 14 passed in 0.49s (7 existing contract/store tests + 7 new intake/client tests).
- `python -m ruff check src tests`: All checks passed.
- `git diff --check`: clean.
