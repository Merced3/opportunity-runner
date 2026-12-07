# Session: 04 — Material Preparation & Approval Boundary

**Date:** 2026-12-07
**Status:** `completed`

## Original Prompt (DO NOT EDIT — preserved for auditability)

> Add draft material preparation for approved opportunities and lock down the execution approval boundary (still no external submissions):
>
> 1. Read `AGENTS.md`, `docs/roadmap.md`, and prior session logs.
> 2. For human-approved candidates, implement a preparation step that generates tailored materials or an action plan (e.g., draft resume/cover letter notes, inquiry draft, or step-by-step action checklist) grounded in `personal-context` with explicit provenance — without sending or submitting anything externally.
> 3. Define and implement the execution approval state machine:
>    - explicit states (`drafted` -> `awaiting_approval` -> `approved` -> `executing` -> `succeeded` | `failed` | `unknown_outcome`);
>    - durable receipts of what was approved and what would be submitted;
>    - unknown-outcome reconciliation rules and privacy/data-sharing checks;
>    - record an ADR in `docs/decisions/` for the approval & safety contract.
> 4. Surface prepared drafts for human inspection via `discord-hub` (or local artifact path) and verify no private reflection leaks into external drafts without explicit approval.
> 5. Add offline tests covering state transitions, approval gating, and privacy boundaries.
> 6. Update this session log and `docs/roadmap.md`.

---

## Session Log (Agent-Maintained)

### Status & What Changed
- Implemented privacy & data-sharing checks in `src/opportunity_runner/privacy.py` (`PrivacyClassification`, `classify_context_record`, `filter_context_for_external_draft`, `verify_draft_has_no_private_leaks`) to block `private_reflection` records by default (requiring exact `record.id` allowlisting for explicit approval) and unconditionally block `restricted` secrets/PII.
- Implemented the execution approval boundary in `src/opportunity_runner/approval.py` (`ExecutionApprovalBoundary`, `compute_payload_hash`, `ApprovalError`, `PrivacyGateError`, `PayloadTamperedError`, `ReconciliationError`):
  - enforces `draft -> awaiting_approval -> approved -> executing -> succeeded | failed | unknown_outcome`;
  - binds human approval to the deterministic SHA-256 hash of `submission_payload` and verifies it before execution to prevent post-approval payload tampering;
  - records durable append-only receipts (`submitted_for_approval`, `human_approved`, `execution_started`, `execution_<outcome>`, `unknown_outcome_reconciled`);
  - enforces unknown-outcome reconciliation rules requiring an explicit human actor and non-empty verification evidence, forbidding silent auto-retry from `unknown_outcome`.
- Implemented opportunity-type-aware draft material preparation in `src/opportunity_runner/material_prep.py` (`PreparedMaterial`, `MaterialPreparer`, `format_draft_inspection_message`):
  - requires `CandidateStatus.ACCEPTED` before preparing materials;
  - generates tailored notes/proposals/checklists grounded in public-safe `personal-context` with explicit `ContextProvenance`;
  - writes local Markdown draft artifacts (`<artifacts_dir>/<action_id>.md`) and optionally surfaces inspection cards via `ReviewTransport` (`discord-hub`) without submitting anything externally.
- Recorded ADR `docs/decisions/0001-approval-and-safety-contract.md` documenting the approval state machine, payload-hash binding, privacy gate, and unknown-outcome reconciliation contract.
- Added 8 offline tests in `tests/test_material_prep_and_approval.py` covering candidate approval gating, privacy boundaries, leak detection, payload-hash verification, tampering detection, and unknown-outcome reconciliation.

### Decisions & Why
- **SHA-256 payload-hash binding between approval and execution:** Prevents bait-and-switch or silent drift between what a human inspected/approved and what a Session 05 execution adapter would submit.
- **Default-deny for `private_reflection`, unconditional deny for `restricted`:** Protects `socratic-partner`, journal, and tagged reflection records from leaking into external drafts while still allowing intentional per-record human opt-in for reflections (and never for secrets/PII).
- **Human-only reconciliation for `unknown_outcome`:** Prevents duplicate external submissions after network timeouts or crashes by requiring evidence-backed resolution before any retry.

### Intentional Weirdness
- `ActionStatus.DRAFT` keeps its `"draft"` string value from Session 01 for backward compatibility with existing SQLite rows and tests, representing the `drafted` state in the approval lifecycle.

### Discoveries / Open Questions
- Session 05 execution adapters can now plug directly into `ExecutionApprovalBoundary.begin_execution()` and `record_execution_outcome()` without re-implementing approval, privacy, or receipt logic.

### Verification
- `pytest -v`: 28 passed (7 contract/store + 7 intake/client + 6 evaluation/review + 8 material-prep/approval tests).
- `ruff check src tests`: All checks passed.
- `git diff --check`: clean.
