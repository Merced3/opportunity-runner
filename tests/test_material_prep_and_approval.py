"""Offline tests for material preparation, privacy boundaries, and approval gating."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from opportunity_runner.approval import (
    ApprovalError,
    ExecutionApprovalBoundary,
    PayloadTamperedError,
    PrivacyGateError,
    ReconciliationError,
    compute_payload_hash,
)
from opportunity_runner.material_prep import MaterialPreparer
from opportunity_runner.models import (
    ActionStatus,
    Candidate,
    CandidateStatus,
    InvalidStateTransitionError,
)
from opportunity_runner.personal_context_client import (
    PersonalContextRecord,
    PersonalContextSnapshot,
)
from opportunity_runner.privacy import (
    PrivacyClassification,
    classify_context_record,
    verify_draft_has_no_private_leaks,
)
from opportunity_runner.store import OpportunityStore


class FakeTransport:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send_review_item(self, text: str, *, reply_to_id: str | None = None) -> str:
        self.messages.append(text)
        return f"msg-{len(self.messages)}"


def _make_snapshot() -> PersonalContextSnapshot:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    return PersonalContextSnapshot(
        available=True,
        records=[
            PersonalContextRecord(
                id="rec-public-1",
                source_system="discord",
                source_channel_id="ch-projects",
                source_name="projects-log",
                content="Built distributed Python automation services with SQLite and httpx.",
                created_at=now,
                tags=["skills", "projects"],
            ),
            PersonalContextRecord(
                id="rec-private-1",
                source_system="discord",
                source_channel_id="ch-socratic",
                source_name="socratic-partner",
                content="Private reflection: feeling burned out about chasing conventional status.",
                created_at=now,
                tags=["reflection"],
            ),
            PersonalContextRecord(
                id="rec-secret-1",
                source_system="notes",
                source_channel_id="ch-notes",
                source_name="scratchpad",
                content="Temporary token sk-1234567890abcdef1234567890abcdef do not share.",
                created_at=now,
                tags=["notes"],
            ),
        ],
        projections={},
        fetched_at=now,
    )


def _create_accepted_candidate(store: OpportunityStore, *, opp_type: str = "job") -> Candidate:
    cand, _ = store.create_or_get_candidate(
        Candidate(
            observation_id=f"obs-{opp_type}-1",
            opportunity_type=opp_type,
            title="Senior Python Automation Engineer",
            summary="Build reliable distributed automation pipelines in Python.",
            source_id="rss-jobs",
            metadata={"canonical_url": "https://example.com/jobs/123"},
        )
    )
    store.transition_candidate_status(cand.id, CandidateStatus.EVALUATED)
    return store.transition_candidate_status(cand.id, CandidateStatus.ACCEPTED)


def test_material_prep_requires_human_approved_candidate(tmp_path: Path) -> None:
    store = OpportunityStore(tmp_path / "test.db")
    cand, _ = store.create_or_get_candidate(
        Candidate(
            observation_id="obs-unapproved",
            opportunity_type="job",
            title="Unapproved Role",
        )
    )
    preparer = MaterialPreparer(store, artifacts_dir=tmp_path / "drafts")

    with pytest.raises(ValueError, match="must be in status 'accepted'"):
        preparer.prepare_for_candidate(cand.id, _make_snapshot())


def test_material_prep_excludes_private_reflection_and_surfaces_draft(tmp_path: Path) -> None:
    store = OpportunityStore(tmp_path / "test.db")
    cand = _create_accepted_candidate(store, opp_type="job")
    transport = FakeTransport()
    preparer = MaterialPreparer(store, artifacts_dir=tmp_path / "drafts")

    material, action = preparer.prepare_for_candidate(
        cand.id,
        _make_snapshot(),
        transport=transport,
    )

    assert action.status == ActionStatus.AWAITING_APPROVAL
    assert material.privacy_check.passed is True
    assert "rec-public-1" in material.privacy_check.allowed_record_ids
    assert "rec-private-1" in material.privacy_check.blocked_record_ids
    assert "rec-secret-1" in material.privacy_check.blocked_record_ids

    # Verify private reflection and secret did not leak into rendered artifact
    assert material.artifact_path is not None
    artifact_text = Path(material.artifact_path).read_text(encoding="utf-8")
    assert "Built distributed Python automation services" in artifact_text
    assert "feeling burned out" not in artifact_text
    assert "sk-1234567890abcdef" not in artifact_text
    assert material.payload_hash in artifact_text

    # Verify provenance is recorded
    assert len(material.provenance) == 1
    assert material.provenance[0].claim_id == "rec-public-1"

    # Verify inspection card surfaced via transport
    assert len(transport.messages) == 1
    assert "Draft Ready" in transport.messages[0]
    assert "nothing has been submitted externally" in transport.messages[0]


def test_explicit_approval_allows_private_reflection_but_never_restricted(tmp_path: Path) -> None:
    store = OpportunityStore(tmp_path / "test.db")
    cand = _create_accepted_candidate(store, opp_type="freelance")
    preparer = MaterialPreparer(store)

    material, _ = preparer.prepare_for_candidate(
        cand.id,
        _make_snapshot(),
        explicitly_approved_record_ids={"rec-private-1", "rec-secret-1"},
    )

    assert "rec-private-1" in material.privacy_check.explicitly_approved_record_ids
    assert "rec-private-1" in material.privacy_check.allowed_record_ids
    assert "rec-secret-1" in material.privacy_check.blocked_record_ids
    assert any("RESTRICTED" in w for w in material.privacy_check.warnings)


def test_privacy_leak_detector_catches_verbatim_leak_and_secrets() -> None:
    snapshot = _make_snapshot()
    private_rec = snapshot.records[1]
    assert classify_context_record(private_rec)[0] == PrivacyClassification.PRIVATE_REFLECTION

    from opportunity_runner.privacy import PrivacyCheckResult

    base = PrivacyCheckResult(passed=True, blocked_record_ids=[private_rec.id])
    leaked = verify_draft_has_no_private_leaks(
        "Hello, Private reflection: feeling burned out about chasing conventional status.",
        [private_rec],
        base,
    )
    assert leaked.passed is False
    assert any(f.disposition == "leak_detected" for f in leaked.findings)


def test_approval_state_machine_and_payload_hash_gating(tmp_path: Path) -> None:
    store = OpportunityStore(tmp_path / "test.db")
    cand = _create_accepted_candidate(store, opp_type="event")
    preparer = MaterialPreparer(store)
    boundary = ExecutionApprovalBoundary(store)

    material, action = preparer.prepare_for_candidate(
        cand.id,
        _make_snapshot(),
        submit_for_approval=False,
    )
    assert action.status == ActionStatus.DRAFT

    # Cannot execute directly from DRAFT
    with pytest.raises(InvalidStateTransitionError):
        boundary.begin_execution(action.id)

    action = boundary.submit_for_approval(action.id)
    assert action.status == ActionStatus.AWAITING_APPROVAL

    # Non-human actor cannot approve
    with pytest.raises(ApprovalError, match="explicit human actor"):
        boundary.approve(action.id, actor="system")

    # Wrong expected_payload_hash is rejected
    with pytest.raises(PayloadTamperedError):
        boundary.approve(action.id, actor="cedgo", expected_payload_hash="deadbeef")

    # Valid human approval
    action = boundary.approve(
        action.id,
        actor="cedgo",
        note="Looks good",
        expected_payload_hash=material.payload_hash,
    )
    assert action.status == ActionStatus.APPROVED
    assert action.approval_actor == "cedgo"
    assert action.approved_at is not None

    # Begin execution verifies payload hash and transitions to EXECUTING
    action = boundary.begin_execution(action.id, actor="event_adapter")
    assert action.status == ActionStatus.EXECUTING

    # Record success
    action = boundary.record_execution_outcome(
        action.id,
        ActionStatus.SUCCEEDED,
        actor="event_adapter",
        external_ref="rsvp-999",
    )
    assert action.status == ActionStatus.SUCCEEDED
    events = [r.event for r in action.receipts]
    assert events == [
        "created",
        "submitted_for_approval",
        "human_approved",
        "execution_started",
        "execution_succeeded",
    ]


def test_tampered_payload_blocks_execution(tmp_path: Path) -> None:
    store = OpportunityStore(tmp_path / "test.db")
    cand = _create_accepted_candidate(store, opp_type="job")
    preparer = MaterialPreparer(store)
    boundary = ExecutionApprovalBoundary(store)

    _, action = preparer.prepare_for_candidate(cand.id, _make_snapshot())
    action = boundary.approve(action.id, actor="cedgo")

    # Simulate post-approval payload tampering in SQLite
    tampered_payload = dict(action.payload)
    tampered_sub = dict(tampered_payload["submission_payload"])
    tampered_sub["title"] = "Tampered External Target"
    tampered_payload["submission_payload"] = tampered_sub
    assert compute_payload_hash(tampered_sub) != action.payload["payload_hash"]

    store._conn.execute(
        "UPDATE action_records SET payload_json = ? WHERE id = ?",
        (json.dumps(tampered_payload), action.id),
    )
    store._conn.commit()

    with pytest.raises(PayloadTamperedError):
        boundary.begin_execution(action.id)


def test_privacy_gate_blocks_submission_for_approval(tmp_path: Path) -> None:
    store = OpportunityStore(tmp_path / "test.db")
    cand = _create_accepted_candidate(store, opp_type="job")
    preparer = MaterialPreparer(store)
    boundary = ExecutionApprovalBoundary(store)

    _, action = preparer.prepare_for_candidate(
        cand.id,
        _make_snapshot(),
        submit_for_approval=False,
    )
    bad_payload = dict(action.payload)
    bad_payload["privacy_check"] = {"passed": False}
    store._conn.execute(
        "UPDATE action_records SET payload_json = ? WHERE id = ?",
        (json.dumps(bad_payload), action.id),
    )
    store._conn.commit()

    with pytest.raises(PrivacyGateError):
        boundary.submit_for_approval(action.id)


def test_unknown_outcome_reconciliation_rules(tmp_path: Path) -> None:
    store = OpportunityStore(tmp_path / "test.db")
    cand = _create_accepted_candidate(store, opp_type="job")
    preparer = MaterialPreparer(store)
    boundary = ExecutionApprovalBoundary(store)

    _, action = preparer.prepare_for_candidate(cand.id, _make_snapshot())
    boundary.approve(action.id, actor="cedgo")
    boundary.begin_execution(action.id, actor="job_adapter")
    action = boundary.record_execution_outcome(
        action.id,
        ActionStatus.UNKNOWN_OUTCOME,
        actor="job_adapter",
        details={"error": "HTTP 504 timeout after POST"},
    )
    assert action.status == ActionStatus.UNKNOWN_OUTCOME
    assert action.receipts[-1].details["reconciliation_required"] is True

    # Cannot automatically re-execute from unknown_outcome
    with pytest.raises(InvalidStateTransitionError):
        boundary.begin_execution(action.id)

    # Reconciliation requires human actor and non-empty evidence
    with pytest.raises(ApprovalError, match="explicit human actor"):
        boundary.reconcile_unknown_outcome(
            action.id,
            ActionStatus.SUCCEEDED,
            actor="system",
            evidence="auto",
        )

    with pytest.raises(ReconciliationError, match="non-empty verification evidence"):
        boundary.reconcile_unknown_outcome(
            action.id,
            ActionStatus.SUCCEEDED,
            actor="cedgo",
            evidence="   ",
        )

    # Valid human reconciliation
    resolved = boundary.reconcile_unknown_outcome(
        action.id,
        ActionStatus.SUCCEEDED,
        actor="cedgo",
        evidence="Confirmed confirmation email received from employer ATS.",
        external_ref="ats-app-42",
    )
    assert resolved.status == ActionStatus.SUCCEEDED
    assert resolved.receipts[-1].event == "unknown_outcome_reconciled"
    assert resolved.receipts[-1].details["external_ref"] == "ats-app-42"
