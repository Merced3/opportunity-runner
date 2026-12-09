# Session: 07 — Signal Quality, Hard Constraints, LLM Evaluation & Polish

**Date:** 2026-12-09
**Status:** `in-progress`

## Original Prompt (DO NOT EDIT — preserved for auditability)

> Upgrade `opportunity-runner` from v1 keyword-overlap scoring (high noise) to a high-signal, personalized evaluation and material-prep system:
>
> 1. Read `AGENTS.md`, `docs/roadmap.md`, `06-live-wiring-and-ops-cleanup.md`, and `projects/observer/docs/session-prompts/05-rich-sources-location-and-descriptions.md` (read-only).
> 2. **Hard constraint filtering (location, radius, remote, realistic fit):**
>    - Add configurable/context-driven hard constraints (e.g., location + radius such as San Antonio, TX within 20 miles, or Remote-only, plus explicit exclusion rules) so out-of-area or clearly mismatched opportunities (e.g., Japan/China/exec/sales roles) are filtered out *before* hitting the leaderboard or Discord review queue.
> 3. **Semantic / LLM-assisted evaluation + feedback learning loop (opportunity-agnostic, not job-only):**
>    - Replace/augment the v1 deterministic keyword-overlap scorer with an LLM-assisted evaluator (behind a clean interface, keeping offline tests deterministic with fakes) that reads `personal-context` (`current_mission`, recent records, stated constraints, skill level / interview readiness, non-software preferences) AND recent human `reject`/`accept`/`correct` feedback from `OpportunityStore`.
>    - Evaluate opportunities across entrepreneurial / scarce-resource lenses (not just corporate jobs): real-world pain-point/demand fit, local/physical + tech leverage, network/relationship value, or high-$/hr low-drain cashflow bridges that protect time to build.
>    - **Actionability gate:** Every surfaced review card must include a concrete **"How to take advantage of this"** play (e.g., who to reach out to, what small tool/service to offer, what event to attend, or what asset to flip/upgrade). If an observation is just an interesting post/news item with no clear actionable play, filter it out as noise rather than sending it to Discord.
>    - Ensure rejecting a role/pattern (e.g., `reject not a sales role` or `reject out of area`) actively suppresses similar noise in subsequent evaluations.
> 4. **Actionable material preparation on `accept`:**
>    - When a candidate is accepted, generate genuinely useful, tailored preparation materials (e.g., tailored resume bullets, concise pitch/cover note, or form-answer drafts) using `personal-context` and post a clean summary in Discord for review, while keeping `OPPORTUNITY_RUNNER_AUTONOMOUS_EXECUTION=false` and `OPPORTUNITY_RUNNER_EXECUTION_ENABLED=false`.
> 5. **Architecture diagram, Discord avatar & permanent channel:**
>    - Add `docs/architecture.svg` showing how `observer`, `personal-context`, `discord-hub`, `opportunity-runner`, and `automation-harness` connect.
>    - Support configuring `DISCORD_AVATAR_URL` (for `opportunity-runner`'s Discord profile picture via `discord-hub` registration) and switch `opportunity-runner` to its permanent Discord channel (e.g. `#opportunities`).
> 6. Re-enable `observer` and `opportunity-runner` on `automations-opportunity-runner`, verify high-signal delivery with the user, and update this session log and `docs/roadmap.md`.

---

## Session Log (Agent-Maintained)

### Status & What Changed
- **Rich observer metadata (`observer_client.py`, `intake.py`):** Parsed `summary` and `location` from `observer`'s `GET /v1/observations` and mapped them onto `Candidate.summary` and `Candidate.metadata["location"]`.
- **Hard constraint filtering (`constraints.py`, `config.py`, `evaluator.py`):** Added configurable & `personal-context`-merged `HardConstraints` (home city/state/country, Haversine radius in miles, remote/remote-only, explicit keyword and country exclusions). Filtered candidates are routed to `filtered_hard_constraint` and transitioned to `REJECTED` before consuming LLM calls or hitting the leaderboard / Discord review queue.
- **Semantic LLM-assisted evaluator + actionability gate + feedback suppression (`llm_evaluator.py`, `evaluator.py`, `models.py`, `store.py`, `review_queue.py`):**
  - Added injectable `LLMClient` protocol + `OpenAICompatibleLLMClient` (httpx-based, zero new runtime deps).
  - Added `LLMAssistedEvaluator` evaluating across entrepreneurial / scarce-resource lenses using `personal-context` + recent human `accept`/`reject`/`correction` feedback.
  - Added **Actionability Gate** (`actionable_play` persisted on `Evaluation` with in-place SQLite `ALTER TABLE` migration): non-actionable news/posts are filtered as `filtered_not_actionable` (`REJECTED`), while surfaced review cards display `**How to take advantage of this:**`.
  - Enhanced `ContextAwareEvaluator` fallback so prior `REJECT` feedback notes actively suppress matching noise even offline.
- **Actionable material preparation on `accept` (`material_prep.py`, `review_queue.py`, `runtime.py`):**
  - Upgraded `MaterialPreparer` to optionally tailor highlights/pitch/plan via `LLMClient` while keeping the privacy leak gate intact, and added a concise preview in `format_draft_inspection_message()`.
  - Wired `on_accept` in `OpportunityRunnerRuntime` so accepting a candidate automatically generates tailored draft materials (`AWAITING_APPROVAL`), saves the Markdown artifact, and posts a clean summary in Discord (keeping `OPPORTUNITY_RUNNER_AUTONOMOUS_EXECUTION=false` and `OPPORTUNITY_RUNNER_EXECUTION_ENABLED=false`).
- **Architecture diagram & Discord avatar (`assets/architecture.svg`, `assets/avatar.svg`, `assets/avatar.png`, `README.md`):** Added `assets/` folder with the system architecture SVG (embedded in `README.md`) and a custom 512x512 Discord profile avatar (`avatar.svg` + `avatar.png`). (`DISCORD_AVATAR_URL` is already wired in `config.py`, `discord_hub.py`, and `runtime.py`.)

### Decisions & Why
- **Pre-LLM hard constraint gate:** Running `check_hard_constraints()` before `LLMClient.complete_json()` avoids wasting LLM tokens on out-of-area or explicitly excluded noise and guarantees deterministic enforcement.
- **In-place SQLite migration for `actionable_play`:** Preserves existing VPS `opportunity_runner.db` data without requiring a reset.
- **Stdlib/httpx `OpenAICompatibleLLMClient`:** Works with OpenAI, OpenRouter, or local OpenAI-compatible endpoints without adding heavy SDK dependencies.

### Intentional Weirdness
- Built-in `_CITY_COORDS` centroid map in `constraints.py` provides offline Haversine radius checks (e.g. San Antonio vs Schertz vs Austin) without needing an external geocoding API.

### Discoveries / Open Questions
- Pending live VPS deployment to `automations-opportunity-runner`, setting permanent `#opportunities` channel ID + `DISCORD_AVATAR_URL` + LLM API key/constraints in VPS `.env`, and user verification before committing.

### Verification
- `python -m pytest -q`: 39 passed (6 new tests in `tests/test_signal_quality_and_llm_eval.py`).
- `python -m ruff check src tests`: All checks passed.
- `git diff --check`: clean.
