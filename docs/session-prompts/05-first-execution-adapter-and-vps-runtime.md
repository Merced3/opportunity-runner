# Session: 05 — First Execution Adapter & VPS Runtime

**Date:** YYYY-MM-DD *(filled in by the session when work begins)*  
**Status:** `not-started`

## Original Prompt (DO NOT EDIT — preserved for auditability)

> Implement the first approval-gated domain execution adapter and deploy `opportunity-runner` for always-on operation on its dedicated VPS (co-located with `observer` as a shared neutral service):
>
> 1. Read `AGENTS.md`, `docs/roadmap.md`, and prior session logs.
> 2. Define the `ExecutionAdapter` interface (honest about domain-specific mechanics, risk level, and undo/compensation options) and implement the first approval-gated adapter. Evaluate whether vetted open-source components should be reused behind our adapter boundary (checking license, security, and failure behavior first).
> 3. Verify that autonomous execution defaults OFF and requires explicit per-action human approval via `discord-hub` before any external submission.
> 4. Verify all paths, endpoints (`observer`, `personal-context`, `discord-hub`), and storage locations are driven by environment variables (`.env.example` complete) with zero hardcoded machine-specific paths.
> 5. Add `docs/operations.md` covering VPS deployment (systemd/Docker startup, health checks, restart recovery, and co-location with `observer` without coupling `observer` exclusively to `opportunity-runner`).
> 6. Run offline tests + bounded live verification on the VPS (including live inbound `discord-hub` → `/discord/callback` feedback/approval round-trip) with the user, then update this session log and `docs/roadmap.md`.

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
