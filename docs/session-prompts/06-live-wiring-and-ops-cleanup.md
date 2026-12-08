# Session: 06 — Live Wiring, Discord Lab Verification & Ops Cleanup

**Date:** YYYY-MM-DD *(filled in by the session when work begins)*  
**Status:** `not-started`

## Original Prompt (DO NOT EDIT — preserved for auditability)

> Complete the final live VPS wiring for `opportunity-runner`, verify the full end-to-end round-trip in Discord `#lab-text`, and stop the `#ops-alerts` CI/deploy loop:
>
> 1. Read `AGENTS.md`, `docs/roadmap.md`, `docs/operations.md`, `05-first-execution-adapter-and-vps-runtime.md`, and `Automations/ops/LAB.md` (read-only).
> 2. **Wire `personal-context` auth (`401 Unauthorized` fix):**
>    - Provision (or locate) a dedicated `opportunity-runner` bearer token in `personal-context` (`automations-personal-context`, `100.72.222.48:8010`).
>    - Set `PERSONAL_CONTEXT_TOKEN` in `/opt/automations/opportunity-runner/.env` (never print secrets), restart `opportunity-runner`, and confirm `GET /projections/current_mission` succeeds with `200 OK`.
> 3. **Fix `discord-hub` `PUT /commands` timeout & callback reachability:**
>    - Diagnose why `PUT http://100.81.116.58:8100/commands` timed out after 10s (check `ufw`/firewall on `automations-opportunity-runner` for port `8780` over `tailscale0`, and check `discord-hub` logs + `DiscordHubClient` timeout).
>    - Confirm `opportunity-runner` registers `/opp-leaderboard`, `/opp-review`, and `/opp-approve` cleanly against `http://100.77.241.60:8780/discord/callback`.
> 4. **Bounded live Discord acceptance in `#lab-text` (`Automations/ops/LAB.md`):**
>    - Claim `#lab-text` via `ops/lab/lab.py` (preserving prior owner snapshot).
>    - Point `opportunity-runner` at `#lab-text` for the test, verify a live bounded review card is delivered from real `observer` + `personal-context` data, and verify live inbound `/opp-leaderboard`, `/opp-review` (accept/reject/snooze), and `/opp-approve` round-trips via `discord-hub` → `/discord/callback`.
>    - Release/restore `#lab-text` via `ops/lab/lab.py` when done, and point `opportunity-runner` at its permanent Discord channel (keep `OPPORTUNITY_RUNNER_AUTONOMOUS_EXECUTION=false` and `OPPORTUNITY_RUNNER_EXECUTION_ENABLED=false`).
> 5. **Stop `#ops-alerts` CI/deploy loop:**
>    - Inspect `Automations/ops` / CI deploy controller to see why `discord-hub`, `teaching-agent`, and `socratic-partner` are firing `CI/build/deploy infrastructure failed` after `automations-dev-agent` and `automations-voice-bridge` were shut down, and fix or pause the failing controller cleanly.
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
