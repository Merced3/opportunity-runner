# ADR 0001: Execution Approval Boundary, Privacy Gate & Unknown-Outcome Reconciliation

- **Status:** Accepted
- **Date:** 2026-12-07
- **Session:** [`04-material-prep-and-approval-boundary.md`](../session-prompts/04-material-prep-and-approval-boundary.md)

## Context

`opportunity-runner` turns neutral observations from `observer` into personalized
candidates using `personal-context`, surfaces low-noise review cards via
`discord-hub`, and prepares tailored materials for human-approved opportunities.

Before any domain execution adapter (Session 05+) is allowed to perform an
external action (submitting a job application, sending a freelance inquiry,
registering for an event, etc.), we need a hard, deterministic safety boundary
that prevents:

1. Silent or unapproved external submissions.
2. Bait-and-switch / post-approval payload mutation between human approval and
   adapter execution.
3. Private reflection or sensitive data from `personal-context` leaking into
   external drafts without explicit human consent.
4. Duplicate external submissions when an adapter encounters a network timeout
   or crash mid-flight (`unknown_outcome`).

## Decision

### 1. Explicit Approval State Machine

Every external action is represented by an `ActionRecord` with explicit,
validated state transitions:

```
draft -> awaiting_approval -> approved -> executing -> succeeded | failed | unknown_outcome
```

Additional legal transitions:
- `draft | awaiting_approval | approved | failed | unknown_outcome -> cancelled`
- `awaiting_approval -> rejected`
- `failed -> awaiting_approval` (re-approval required before retry)
- `unknown_outcome -> succeeded | failed | cancelled` (human reconciliation only)

No transition may skip `awaiting_approval -> approved` to reach `executing`.

### 2. Cryptographic Payload Binding & Durable Receipts

- Every prepared `ActionRecord` stores a canonical `submission_payload` and its
  deterministic SHA-256 digest (`payload_hash`).
- Every state transition appends an immutable `ActionReceipt` to the durable
  SQLite `action_records.receipts_json` audit log.
- `ExecutionApprovalBoundary.approve()` requires an explicit human actor
  (rejecting `"system"`, `"auto"`, `"bot"`, etc.) and records
  `approved_payload_hash` and `would_submit_summary` in the `human_approved`
  receipt.
- `ExecutionApprovalBoundary.begin_execution()` recomputes the SHA-256 digest
  of `submission_payload` and verifies it matches `approved_payload_hash` before
  entering `executing`. Any divergence raises `PayloadTamperedError`.

### 3. Privacy & Data-Sharing Gate

- Before generating external drafts, `personal-context` records are classified
  into `public_safe`, `private_reflection`, or `restricted`:
  - `restricted` (secrets/API keys/SSN-like PII): **always blocked**, cannot be
    override-approved.
  - `private_reflection` (private/reflection/journal/socratic tags or sources):
    **blocked by default**; only included if the exact `record.id` is passed in
    `explicitly_approved_record_ids`.
  - `public_safe`: eligible for grounding external drafts with explicit
    `ContextProvenance`.
- Defense-in-depth verification (`verify_draft_has_no_private_leaks`) scans the
  generated draft text to confirm neither restricted patterns nor blocked
  private reflection text leaked into the output.
- Both `submit_for_approval()` and `begin_execution()` enforce that
  `privacy_check.passed` is `True`.

### 4. Unknown-Outcome Reconciliation Rules

- When an execution adapter cannot confirm whether an external side effect
  occurred (e.g., timeout after HTTP POST), it must transition the action to
  `unknown_outcome`, which records a `reconciliation_checklist` in the receipt.
- Automatic retry from `unknown_outcome` is forbidden (`unknown_outcome ->
  executing` and `unknown_outcome -> awaiting_approval` are disallowed).
- Resolution requires `ExecutionApprovalBoundary.reconcile_unknown_outcome()`
  with an explicit human actor and non-empty verification `evidence` (and
  optional `external_ref`), transitioning only to `succeeded`, `failed`, or
  `cancelled`.

## Consequences

- Domain execution adapters implemented in Session 05+ cannot bypass human
  approval, privacy checks, or payload-hash verification.
- Human reviewers can inspect local Markdown artifacts and `discord-hub`
  inspection cards knowing the exact SHA-256 hash of what would be submitted.
- Slightly more ceremony is required for retries after `failed` or
  `unknown_outcome`, which is an intentional safety trade-off to eliminate
  duplicate or unintended external actions.
