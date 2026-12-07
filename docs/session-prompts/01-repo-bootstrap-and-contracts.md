# Session: 01 — Repo Bootstrap & Core Contracts

**Date:** 2026-12-07  
**Status:** `completed`

## Original Prompt (DO NOT EDIT — preserved for auditability)

> Bootstrap the `opportunity-runner` repository and define its opportunity-neutral core contracts:
>
> 1. Read `README.md`, `README-wrote-by-human.md`, `AGENTS.md`, and `docs/roadmap.md`.
> 2. Initialize a standalone git repository in `projects/opportunity-runner` (preserving the existing READMEs, `AGENTS.md`, and `docs/`).
> 3. Scaffold the Python project (`pyproject.toml`, `src/opportunity_runner/`, `tests/`, `.env.example`, `.gitignore`) wired to `automation-harness`. Keep internal module/package naming stable and easy to live with even if the display name changes later.
> 4. Define the core opportunity-neutral data models and SQLite persistence for:
>    - `Candidate` (linked to an `observer` observation ID, opportunity type hypothesis, status);
>    - `Evaluation` (reasons, uncertainty, missing information, personal-context provenance, ranking score, and optional "missing capability / build suggestion");
>    - `Feedback` (accept, reject, snooze, correction, outcome);
>    - `ActionRecord` (approval state machine, receipts, timestamps — no execution yet).
> 5. Add offline unit tests proving persistence, idempotent candidate creation, and state-transition invariants.
> 6. Update this session log and `docs/roadmap.md`.

---

## Session Log (Agent-Maintained)

### Status & What Changed
- Initialized standalone git repository on branch `main` in `projects/opportunity-runner` while preserving existing `README.md`, `README-wrote-by-human.md`, `AGENTS.md`, and `docs/`.
- Scaffolded the Python package (`pyproject.toml`, `.gitignore`, `.env.example`, `src/opportunity_runner/`, `tests/`) wired to `automation-harness`.
- Implemented VPS-portable environment configuration in `src/opportunity_runner/config.py`.
- Implemented opportunity-neutral core data models and explicit state-transition invariants in `src/opportunity_runner/models.py`:
  - `Candidate` + `CandidateStatus` + `CANDIDATE_TRANSITIONS`
  - `Evaluation` + `ContextProvenance` + `MissingCapability`
  - `Feedback` + `FeedbackKind` (`accept`, `reject`, `snooze`, `correction`, `outcome`)
  - `ActionRecord` + `ActionStatus` + `ActionReceipt` + `ACTION_TRANSITIONS` (approval state machine, no execution yet)
- Implemented SQLite persistence in `src/opportunity_runner/store.py` (`OpportunityStore`) with WAL mode, foreign keys, idempotent `create_or_get_candidate` keyed by `observation_id`, latest-evaluation leaderboard queries, and receipt-appending action transitions.
- Added offline unit tests in `tests/test_contracts_and_store.py` covering config, `automation-harness` wiring, on-disk SQLite persistence across reopen, idempotent candidate creation, leaderboard ranking/filtering, and candidate/action state-transition invariants.

- Updated references in `README.md` and `AGENTS.md` after `README-wrote-by-human.md` was moved and renamed to `docs/owner-notes.md`.

### Decisions & Why
- **Idempotency key on `candidates.observation_id` (`UNIQUE` + `INSERT OR IGNORE`):** Ensures repeated intake of the same `observer` observation never creates duplicate candidates or overwrites existing candidate state.
- **Free-form `opportunity_type: str` on `Candidate`:** Keeps the core contract opportunity-neutral (jobs, freelance, events, collaborations, etc.) rather than baking domain enums into intake.
- **Strict approval gate in `ACTION_TRANSITIONS`:** `DRAFT` cannot jump directly to `APPROVED` or `EXECUTING`, and `AWAITING_APPROVAL` cannot jump directly to `EXECUTING`. `APPROVED` records `approval_actor` and `approved_at` alongside an append-only `ActionReceipt`.
- **`UNKNOWN_OUTCOME` state on `ActionStatus`:** Preserves explicit reconciliation (`UNKNOWN_OUTCOME -> SUCCEEDED | FAILED | CANCELLED`) before any external execution adapter is introduced.

### Intentional Weirdness
- `create_action` automatically appends an initial `created` `ActionReceipt` if `action.receipts` is empty so every persisted `ActionRecord` has an unbroken audit trail from creation.

### Discoveries / Open Questions
- `automation-harness` is already installed as an editable package in the system Python 3.13 environment; `opportunity-runner` was installed editable alongside it (`pip install --no-deps -e .`).

### Verification
- `python -m pytest -v`: 7 passed in 0.24s.
- `python -m ruff check src tests`: All checks passed.
- `git diff --check`: clean.
