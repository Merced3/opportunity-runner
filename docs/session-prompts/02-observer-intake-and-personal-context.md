# Session: 02 — Observer Intake & Personal Context Integration

**Date:** YYYY-MM-DD *(filled in by the session when work begins)*  
**Status:** `not-started`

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
- 

### Decisions & Why
- 

### Intentional Weirdness
- 

### Discoveries / Open Questions
- 

### Verification
- 
