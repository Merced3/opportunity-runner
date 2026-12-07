# Session: 03 — Evaluation, Live Leaderboard & Discord Review Queue

**Date:** 2026-12-07
**Status:** `completed`

## Original Prompt (DO NOT EDIT — preserved for auditability)

> Build the evaluation layer, live leaderboard, and bounded human review queue via `discord-hub`:
>
> 1. Read `AGENTS.md`, `docs/roadmap.md`, prior session logs, and `projects/discord-hub/docs/integrating.md` (read-only).
> 2. Implement the evaluation pipeline that takes new `Candidate` items + current `personal-context` snapshot and produces an `Evaluation` with:
>    - hypothesized opportunity type (agnostic — jobs are the first experiment, not the only type);
>    - clear reasons, uncertainty, and missing information;
>    - a live ranked leaderboard position (updatable as new observations or feedback arrive);
>    - optional "missing capability" notes when an opportunity looks promising but `opportunity-runner` lacks the tool/adapter to act on it.
> 3. Implement a bounded, low-noise Discord review queue through `discord-hub` (no direct Discord library here) with rate/volume limits so it never becomes a firehose.
> 4. Capture human feedback from Discord (accept, reject, snooze, correction) into the `Feedback` store and build a small offline evaluation fixture set (positive + negative examples) to measure selection quality without overfitting.
> 5. Run offline tests + bounded live Discord acceptance following `Automations/ops/LAB.md` with the user.
> 6. Update this session log and `docs/roadmap.md`.

---

## Session Log (Agent-Maintained)

### Status & What Changed
- Extended `Config` (`src/opportunity_runner/config.py`) and `.env.example` with VPS-portable `discord-hub` settings (`DISCORD_HUB_URL`, `DISCORD_HUB_TOKEN`, `DISCORD_REVIEW_CHANNEL_ID`, `DISCORD_CALLBACK_URL`, `DISCORD_CALLBACK_HOST`, `DISCORD_CALLBACK_PORT`) and bounded review-queue policy limits (`OPPORTUNITY_RUNNER_REVIEW_MAX_PER_CYCLE`, `OPPORTUNITY_RUNNER_REVIEW_MAX_PER_DAY`, `OPPORTUNITY_RUNNER_REVIEW_MIN_SCORE`, `OPPORTUNITY_RUNNER_REVIEW_COOLDOWN_S`).
- Extended `OpportunityStore` (`src/opportunity_runner/store.py`) with `review_deliveries` tracking, candidate ID-prefix lookup (`get_candidate_by_id_prefix`), `update_candidate_opportunity_type`, `list_all_feedback`, and `check_same_thread=False` so the HTTP callback server thread can safely share the store.
- Implemented opportunity-agnostic evaluation pipeline and live ranked leaderboard in `src/opportunity_runner/evaluator.py`:
  - `hypothesize_opportunity_type` (agnostic across `grant`, `freelance`, `event`, `collaboration`, `experiment`, `job`, `unknown`).
  - `ContextAwareEvaluator` (zero hardcoded personal policy; driven by `PersonalContextSnapshot` records/projections, explicit `avoid`/`anti_goals` exclusions, bounded prior-feedback calibration, explicit uncertainty/missing-info notes, and optional `MissingCapability` suggestions when promising candidates lack a registered adapter).
  - `EvaluationPipeline` supporting `evaluate_candidate`, `evaluate_new_candidates`, `re_evaluate_active_candidates`, and 1-indexed `get_live_leaderboard`.
- Implemented `discord-hub` HTTP client and HMAC-SHA256 callback signature verification in `src/opportunity_runner/discord_hub.py` (no `discord` library or bot token).
- Implemented channel-agnostic `ReviewTransport`, `ReviewQueuePolicy`, `ReviewQueueService` (enforcing per-cycle, per-day, cooldown, and minimum-score bounds), slash commands (`/opp-review`, `/opp-leaderboard`), inbound reply/command feedback capture (`accept`, `reject`, `snooze`, `correction`), and `ReviewCallbackServer` (`GET /health`, `POST /discord/callback`) in `src/opportunity_runner/review_queue.py`.
- Added offline evaluation fixture set (`tests/fixtures/evaluation_examples.json`) and 6 new offline tests in `tests/test_evaluation_and_review.py`.

### Decisions & Why
- **Channel-agnostic `ReviewTransport` boundary:** Keeps `ReviewQueueService` decoupled from Discord so `discord-hub`, CLI, or future UIs can be swapped or used side-by-side.
- **More specific opportunity types ordered before `job` on tie-breaks:** Prevents generic words like "developer" (e.g., in "developer tools") from biasing grants, collaborations, or events toward `job`.
- **Bounded feedback calibration (`[-0.15, +0.15]`):** Lets human accept/reject feedback improve live leaderboard rankings without overfitting to a single example.

### Intentional Weirdness
- `OpportunityStore` opens SQLite with `check_same_thread=False` so `ReviewCallbackServer` (`ThreadingHTTPServer`) can record inbound Discord feedback on the same store instance used by the main process.

### Discoveries / Open Questions
- Offline tests and selection-quality fixture checks pass (20/20).
- **Bounded live Discord acceptance (`#lab-text`, channel `1554202925012877373`) — 2026-12-07:**
  - Provisioned dedicated `opportunity-runner` consumer token in `discord-hub` (`HUB_PROJECT_TOKENS_JSON`).
  - Claimed `#lab-text` via `ops/lab/lab.py` (safely snapshotted prior owner `Socrates`).
  - Verified live outbound path from an isolated temporary SQLite store: registered `#lab-text` as `Opportunity Runner (Lab)`, declared `/opp-review` and `/opp-leaderboard` slash commands, and delivered 1 bounded review card (`5100b036`, *Senior Python Distributed Systems Engineer*, score `0.95`, with reasons and `missing_capability: job_execution_adapter`) directly to `#lab-text`.
  - Inbound callback from VPS `discord-hub` to local Windows host was not directly reachable across NAT/container network; deferred full live inbound callback test to VPS deployment (Session 05) while offline `ReviewCallbackServer` tests cover inbound slash-command and reply handling.
  - **Follow-up completed:** Added `DISCORD_AVATAR_URL` support in `Config` and `.env.example` for Opportunity Runner's `discord-hub` webhook identity.

### Verification
- `python -m pytest -v`: 20 passed in 1.39s (7 contract/store + 7 intake/client + 6 evaluation/review tests).
- `python -m ruff check src tests`: All checks passed.
- `git diff --check`: clean.
- Live `#lab-text` outbound registration, slash-command declaration, and bounded review-card delivery verified in Discord.
