"""Execution approval boundary, durable receipts, and unknown-outcome reconciliation.

Enforces the non-negotiable safety contract:
  draft -> awaiting_approval -> approved -> executing -> succeeded | failed | unknown_outcome

No external submission may execute without:
1. A passed privacy/data-sharing check.
2. Explicit human approval bound to the exact SHA-256 hash of the submission payload.
3. Durable append-only receipts of what was approved and what would be submitted.
4. Explicit human reconciliation for any unknown_outcome (never silent auto-retry).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from opportunity_runner.models import (
    ActionRecord,
    ActionStatus,
    InvalidStateTransitionError,
)
from opportunity_runner.store import OpportunityStore, RecordNotFoundError

NON_HUMAN_ACTORS: frozenset[str] = frozenset({
    "",
    "system",
    "auto",
    "bot",
    "scheduler",
    "executor",
    "opportunity-runner",
})

UNKNOWN_OUTCOME_RECONCILIATION_CHECKLIST: list[str] = [
    "Check the target external platform/inbox for a confirmation or duplicate submission.",
    "Verify whether any external side effect (application, email, RSVP, payment) occurred.",
    (
        "Record the external reference ID or evidence before resolving to "
        "succeeded, failed, or cancelled."
    ),
    "Do NOT automatically retry an unknown_outcome action before reconciliation.",
]


class ApprovalError(RuntimeError):
    """Base error for approval-boundary violations."""


class PrivacyGateError(ApprovalError):
    """Raised when an action fails privacy/data-sharing checks."""


class PayloadTamperedError(ApprovalError):
    """Raised when an action's submission payload diverges from its approved hash."""


class ReconciliationError(ApprovalError):
    """Raised when unknown-outcome reconciliation rules are violated."""


def compute_payload_hash(submission_payload: dict[str, Any]) -> str:
    """Return a deterministic SHA-256 hex digest of a submission payload."""
    canonical = json.dumps(
        submission_payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _require_human_actor(actor: str, *, operation: str) -> str:
    cleaned = actor.strip()
    if cleaned.lower() in NON_HUMAN_ACTORS:
        raise ApprovalError(
            f"{operation} requires an explicit human actor, got {actor!r}"
        )
    return cleaned


def _extract_submission_payload(action: ActionRecord) -> dict[str, Any]:
    submission = action.payload.get("submission_payload")
    if isinstance(submission, dict):
        return submission
    return action.payload


def _assert_privacy_passed(action: ActionRecord) -> None:
    privacy = action.payload.get("privacy_check")
    if not isinstance(privacy, dict) or not privacy.get("passed", False):
        raise PrivacyGateError(
            f"Action {action.id!r} cannot proceed: privacy_check did not pass"
        )


def _find_approved_payload_hash(action: ActionRecord) -> str | None:
    for receipt in reversed(action.receipts):
        if receipt.event == "human_approved":
            digest = receipt.details.get("approved_payload_hash")
            if isinstance(digest, str) and digest:
                return digest
    return None


class ExecutionApprovalBoundary:
    """Enforces approval gating, payload integrity, and reconciliation on ActionRecords."""

    def __init__(self, store: OpportunityStore) -> None:
        self.store = store

    def _get_action_or_raise(self, action_id: str) -> ActionRecord:
        action = self.store.get_action(action_id)
        if action is None:
            raise RecordNotFoundError(f"ActionRecord not found: {action_id!r}")
        return action

    def submit_for_approval(
        self,
        action_id: str,
        *,
        actor: str = "system",
    ) -> ActionRecord:
        """Move a drafted (or failed) action to AWAITING_APPROVAL with a payload digest receipt."""
        action = self._get_action_or_raise(action_id)
        _assert_privacy_passed(action)
        submission_payload = _extract_submission_payload(action)
        payload_hash = compute_payload_hash(submission_payload)

        return self.store.transition_action_status(
            action_id,
            ActionStatus.AWAITING_APPROVAL,
            actor=actor,
            event="submitted_for_approval",
            details={
                "payload_hash": payload_hash,
                "would_submit_summary": action.payload.get("would_submit_summary", ""),
                "artifact_path": action.payload.get("artifact_path"),
                "adapter_name": action.adapter_name,
                "action_type": action.action_type,
            },
        )

    def approve(
        self,
        action_id: str,
        *,
        actor: str,
        note: str = "",
        expected_payload_hash: str | None = None,
    ) -> ActionRecord:
        """Record explicit human approval bound to the exact submission payload hash."""
        human_actor = _require_human_actor(actor, operation="Action approval")
        action = self._get_action_or_raise(action_id)
        _assert_privacy_passed(action)

        submission_payload = _extract_submission_payload(action)
        current_hash = compute_payload_hash(submission_payload)
        if expected_payload_hash is not None and expected_payload_hash != current_hash:
            raise PayloadTamperedError(
                f"Expected payload hash {expected_payload_hash!r} does not match "
                f"current payload hash {current_hash!r}"
            )

        return self.store.transition_action_status(
            action_id,
            ActionStatus.APPROVED,
            actor=human_actor,
            event="human_approved",
            details={
                "approved_payload_hash": current_hash,
                "would_submit_summary": action.payload.get("would_submit_summary", ""),
                "artifact_path": action.payload.get("artifact_path"),
                "note": note,
            },
        )

    def reject(
        self,
        action_id: str,
        *,
        actor: str,
        reason: str = "",
    ) -> ActionRecord:
        """Reject an action awaiting approval."""
        human_actor = _require_human_actor(actor, operation="Action rejection")
        return self.store.transition_action_status(
            action_id,
            ActionStatus.REJECTED,
            actor=human_actor,
            event="human_rejected",
            details={"reason": reason},
        )

    def cancel(
        self,
        action_id: str,
        *,
        actor: str,
        reason: str = "",
    ) -> ActionRecord:
        """Cancel an action that has not yet succeeded."""
        return self.store.transition_action_status(
            action_id,
            ActionStatus.CANCELLED,
            actor=actor,
            event="cancelled",
            details={"reason": reason},
        )

    def begin_execution(
        self,
        action_id: str,
        *,
        actor: str = "executor",
    ) -> ActionRecord:
        """Gate execution behind explicit human approval and payload-hash verification."""
        action = self._get_action_or_raise(action_id)
        if action.status != ActionStatus.APPROVED:
            raise InvalidStateTransitionError("ActionRecord", action.status, ActionStatus.EXECUTING)
        if not action.approval_actor or action.approved_at is None:
            raise ApprovalError(
                f"Action {action.id!r} is missing durable approval_actor / approved_at metadata"
            )
        _assert_privacy_passed(action)

        approved_hash = _find_approved_payload_hash(action)
        if approved_hash is None:
            raise ApprovalError(
                f"Action {action.id!r} is missing a human_approved payload hash receipt"
            )

        current_hash = compute_payload_hash(_extract_submission_payload(action))
        if current_hash != approved_hash:
            raise PayloadTamperedError(
                f"Action {action.id!r} payload hash {current_hash!r} does not match "
                f"approved hash {approved_hash!r}"
            )

        return self.store.transition_action_status(
            action_id,
            ActionStatus.EXECUTING,
            actor=actor,
            event="execution_started",
            details={
                "verified_payload_hash": current_hash,
                "approved_by": action.approval_actor,
                "approved_at": action.approved_at.isoformat(),
            },
        )

    def record_execution_outcome(
        self,
        action_id: str,
        outcome: ActionStatus,
        *,
        actor: str = "executor",
        external_ref: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> ActionRecord:
        """Record terminal or unknown_outcome result for an executing action."""
        if outcome not in {
            ActionStatus.SUCCEEDED,
            ActionStatus.FAILED,
            ActionStatus.UNKNOWN_OUTCOME,
        }:
            raise ApprovalError(
                "Execution outcome must be succeeded, failed, or unknown_outcome; "
                f"got {outcome.value!r}"
            )

        receipt_details: dict[str, Any] = dict(details or {})
        if external_ref is not None:
            receipt_details["external_ref"] = external_ref
        if outcome == ActionStatus.UNKNOWN_OUTCOME:
            receipt_details["reconciliation_required"] = True
            receipt_details["reconciliation_checklist"] = list(
                UNKNOWN_OUTCOME_RECONCILIATION_CHECKLIST
            )

        return self.store.transition_action_status(
            action_id,
            outcome,
            actor=actor,
            event=f"execution_{outcome.value}",
            details=receipt_details,
        )

    def reconcile_unknown_outcome(
        self,
        action_id: str,
        resolved_status: ActionStatus,
        *,
        actor: str,
        evidence: str,
        external_ref: str | None = None,
    ) -> ActionRecord:
        """Resolve an UNKNOWN_OUTCOME action after human verification of external state."""
        human_actor = _require_human_actor(actor, operation="Unknown-outcome reconciliation")
        if not evidence.strip():
            raise ReconciliationError(
                "Reconciling unknown_outcome requires non-empty verification evidence"
            )
        action = self._get_action_or_raise(action_id)
        if action.status != ActionStatus.UNKNOWN_OUTCOME:
            raise ReconciliationError(
                f"Action {action.id!r} is in status {action.status.value!r}, not 'unknown_outcome'"
            )
        if resolved_status not in {
            ActionStatus.SUCCEEDED,
            ActionStatus.FAILED,
            ActionStatus.CANCELLED,
        }:
            raise ReconciliationError(
                f"unknown_outcome can only reconcile to succeeded, failed, or cancelled; "
                f"got {resolved_status.value!r}"
            )

        return self.store.transition_action_status(
            action_id,
            resolved_status,
            actor=human_actor,
            event="unknown_outcome_reconciled",
            details={
                "evidence": evidence.strip(),
                "external_ref": external_ref,
                "resolved_status": resolved_status.value,
            },
        )
