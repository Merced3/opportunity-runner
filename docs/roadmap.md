# Opportunity Runner Roadmap

This roadmap tracks the milestones to take **opportunity-runner** from
design-only to a personalized, low-noise opportunity evaluation and
approval-gated execution system running always-on on its dedicated VPS
(co-located with `observer` as a shared, neutral service).

Each milestone maps to a dedicated session prompt in `docs/session-prompts/`.
Update this file as capabilities ship and link the completed session logs.

**Dependency note:** Session 02 onward consumes observations from `observer`
(see `projects/observer/docs/roadmap.md`, Session 03) and reads context from
`projects/personal-context`.

## Phase 1: Foundation & Intake

- [x] **Session 01 — Repo Bootstrap & Core Contracts**
  ([`01-repo-bootstrap-and-contracts.md`](session-prompts/01-repo-bootstrap-and-contracts.md))
  - Initialize standalone git repo and scaffold Python package wired to `automation-harness`.
  - Define opportunity-neutral candidate, evaluation, leaderboard, feedback, and action-state contracts + SQLite store.

- [x] **Session 02 — Observer Intake & Personal Context Integration**
  ([`02-observer-intake-and-personal-context.md`](session-prompts/02-observer-intake-and-personal-context.md))
  - Wire cursor-based intake from `observer`'s consumption boundary.
  - Wire read-only integration with `personal-context` preserving provenance, timestamps, and uncertainty.

## Phase 2: Evaluation, Ranking & Human Review

- [x] **Session 03 — Evaluation, Live Leaderboard & Discord Review Queue**
  ([`03-evaluation-ranking-and-discord-review.md`](session-prompts/03-evaluation-ranking-and-discord-review.md))
  - Evaluate observations against `personal-context` with explicit reasons, uncertainty, and "missing capability" recommendations.
  - Maintain a live ranked leaderboard and deliver a bounded, low-noise review queue via `discord-hub`.
  - Capture human feedback (accept, reject, snooze, correction) for iterative improvement.

- [x] **Session 04 — Material Preparation & Approval Boundary**
  ([`04-material-prep-and-approval-boundary.md`](session-prompts/04-material-prep-and-approval-boundary.md))
  - For approved opportunities, prepare tailored materials or an action plan without submitting anything externally.
  - Define and test the explicit execution approval state machine, durable receipts, and unknown-outcome reconciliation.

## Phase 3: Approval-Gated Execution & Always-On Operation

- [x] **Session 05 — First Execution Adapter & VPS Runtime**
  ([`05-first-execution-adapter-and-vps-runtime.md`](session-prompts/05-first-execution-adapter-and-vps-runtime.md))
  - Implement the first approval-gated domain execution adapter (selectively reusing vetted open-source tools behind our boundary).
  - Deploy always-on VPS operation via `automation-harness` (co-located with `observer`) and verify live inbound `discord-hub` callback round-trip.

- [x] **Session 06 — Live Wiring, Discord Lab Verification & Ops Cleanup**
  ([`06-live-wiring-and-ops-cleanup.md`](session-prompts/06-live-wiring-and-ops-cleanup.md))
  - Provision `PERSONAL_CONTEXT_TOKEN`, resolve `discord-hub` `PUT /commands` timeout / `tailscale0` port `8780` reachability.
  - Run bounded live Discord acceptance in `#lab-text` (`Automations/ops/LAB.md`), then switch to the permanent review channel.
  - Fix/stop the `#ops-alerts` CI/deploy loop after decommissioning `automations-dev-agent` and `automations-voice-bridge`.

## Future / Deferred

- Additional opportunity adapters (freelance, events, collaborations, volunteering, non-job experiments).
- Extracting the evaluation/routing layer into its own project once a second real consumer needs it.
- Response/follow-up tracking (email/messages) with human-intervention alerts via `discord-hub`.
- **Decoupled user-communication boundary:** Keep review queues, clarification prompts, and approval requests behind a channel-agnostic communication interface so `discord-hub`, native project UI/CLI, or future channels can be swapped or used side-by-side without coupling core logic to Discord.
