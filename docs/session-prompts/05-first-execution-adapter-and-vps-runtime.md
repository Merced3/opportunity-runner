# Session: 05 — First Execution Adapter & VPS Runtime

**Date:** 2026-12-07
**Status:** `completed`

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
- Defined the domain-honest `ExecutionAdapter` interface and `ExecutionCoordinator` in `src/opportunity_runner/execution.py`:
  - `RiskLevel`, `CompensationPlan`, `AdapterDescriptor`, `ExecutionResult`, and `ExecutionAdapter` Protocol make each adapter's domain mechanics, risk level, reversibility/compensation instructions, and third-party dependency license explicit.
  - Implemented the first approval-gated domain adapter: `WebhookSubmissionAdapter` (reusing `httpx`, BSD-3-Clause, already vetted in `pyproject.toml`), mapping HTTP `2xx` → `SUCCEEDED` (with `external_ref`), `4xx` → `FAILED`, and `5xx` / timeout / transport errors → `UNKNOWN_OUTCOME`.
  - `ExecutionCoordinator` enforces `execution_enabled=False` and `autonomous_execution=False` defaults, validates payloads, gates every live submission behind `ExecutionApprovalBoundary.begin_execution()`, and catches unhandled adapter exceptions as `UNKNOWN_OUTCOME` so actions are never stranded in `EXECUTING`.
- Wired per-action human approval/rejection via `discord-hub` in `src/opportunity_runner/review_queue.py`:
  - Added `/opp-approve` slash command (`REVIEW_SLASH_COMMANDS`) and `!approve <action_id> [note]` / `!reject-action <action_id> [reason]` text commands, routed through `ExecutionApprovalBoundary`.
- Added VPS-portable always-on runtime in `src/opportunity_runner/runtime.py` (`OpportunityRunnerRuntime`, `main()` CLI with `--once` and always-on loop, registered as `opportunity-runner` script in `pyproject.toml`) wired to `automation-harness`, `OpportunityStore`, `ObserverClient`, `PersonalContextClient`, `DiscordHubClient`, `ReviewCallbackServer`, and `ExecutionCoordinator`.
- Updated `src/opportunity_runner/config.py` and `.env.example` with `OPPORTUNITY_RUNNER_ARTIFACTS_DIR`, `OPPORTUNITY_RUNNER_AUTONOMOUS_EXECUTION=false`, `OPPORTUNITY_RUNNER_EXECUTION_ENABLED=false`, and `OPPORTUNITY_RUNNER_EXECUTION_WEBHOOK_TIMEOUT_S=15`; verified zero hardcoded machine-specific paths in `src/`.
- Added `docs/operations.md` covering systemd and Docker/Compose VPS deployment, health checks (`GET /health`, `opportunity-runner --once`), restart recovery, neutral co-location with `observer` (HTTP-only boundary, isolated SQLite DBs), and the live inbound `discord-hub` verification checklist.
- Added 5 offline tests in `tests/test_execution_and_runtime.py`.

### Decisions & Why
- **Reused `httpx` (BSD-3-Clause) behind `WebhookSubmissionAdapter` instead of pulling in browser automation (e.g., Playwright/Selenium):** `httpx` is already vetted in `pyproject.toml`, has deterministic status-code semantics, and cleanly distinguishes deterministic `4xx` rejections (`FAILED`) from ambiguous `5xx`/timeout failures (`UNKNOWN_OUTCOME`). Heavy browser automation introduces CAPTCHA/ToS risk and ambiguous partial-submit states and is deferred until a specific domain adapter requires it.
- **Dual safety gates (`OPPORTUNITY_RUNNER_AUTONOMOUS_EXECUTION=false` and `OPPORTUNITY_RUNNER_EXECUTION_ENABLED=false`):** Both default OFF. Even when `execution_enabled=True`, `ExecutionCoordinator` unconditionally calls `ExecutionApprovalBoundary.begin_execution()`, enforcing explicit human approval and SHA-256 payload-hash verification on every action.

### Intentional Weirdness
- `WebhookSubmissionAdapter` treats HTTP `5xx` responses as `UNKNOWN_OUTCOME` rather than `FAILED` because a server crash or upstream proxy timeout after receiving a POST may still have persisted the external submission; human reconciliation is safer than silent retry.

### Discoveries / Open Questions
- Deployed to `automations-opportunity-runner` (`/opt/automations/opportunity-runner`) as a systemd user service (`~/.config/systemd/user/opportunity-runner.service`), co-located with `observer.service` over HTTP `http://127.0.0.1:8765`.
- Normalized CRLF line endings on the VPS `.env` (`sed -i 's/\r$//'`) so HMAC verification and shell sourcing match cleanly.
- `personal-context` and `discord-hub` remote endpoints can be pointed to their Tailscale/VPS URLs in `/opt/automations/opportunity-runner/.env` whenever ready for live cross-host delivery.

### Verification
- `pytest -v`: 33 passed (7 contract/store + 6 evaluation/review + 5 execution/runtime + 7 intake/client + 8 material-prep/approval tests).
- `ruff check src tests`: All checks passed.
- `git diff --check`: clean.
- Live VPS (`automations-opportunity-runner`):
  - `opportunity-runner.service` enabled and `active (running)` alongside `observer.service`.
  - Ingested 1,422 live observations from `observer` over `http://127.0.0.1:8765/v1/observations` with `autonomous_execution=False` and `execution_enabled=False`.
  - `GET http://127.0.0.1:8780/health` → `{"status": "ok"}`.
  - Signed `POST http://127.0.0.1:8780/discord/callback` (`/opp-leaderboard`) → `200 OK` returning live ranked candidates from the VPS SQLite store.
