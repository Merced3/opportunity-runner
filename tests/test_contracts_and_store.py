"""Offline unit tests for core contracts, SQLite persistence, idempotency, and state machines."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import automation_harness
import pytest

from opportunity_runner import (
    ActionRecord,
    ActionStatus,
    Candidate,
    CandidateStatus,
    Config,
    ContextProvenance,
    Evaluation,
    Feedback,
    FeedbackKind,
    InvalidStateTransitionError,
    MissingCapability,
    OpportunityStore,
    RecordNotFoundError,
)


def test_config_from_env_defaults_and_override() -> None:
    cfg = Config.from_env({})
    assert cfg.data_dir == Path("data")
    assert cfg.db_path == Path("data/opportunity_runner.db")
    assert cfg.log_level == "INFO"

    cfg_override = Config.from_env({
        "OPPORTUNITY_RUNNER_DATA_DIR": "/srv/opp/data",
        "OPPORTUNITY_RUNNER_DB_PATH": "/srv/opp/custom.db",
        "OPPORTUNITY_RUNNER_LOG_LEVEL": "debug",
    })
    assert cfg_override.data_dir == Path("/srv/opp/data")
    assert cfg_override.db_path == Path("/srv/opp/custom.db")
    assert cfg_override.log_level == "DEBUG"


def test_automation_harness_is_wired() -> None:
    assert automation_harness is not None


def test_idempotent_candidate_creation(tmp_path: Path) -> None:
    db_path = tmp_path / "runner.db"
    with OpportunityStore(db_path) as store:
        first = Candidate(
            observation_id="obs-001",
            source_id="company-careers",
            opportunity_type="job",
            title="Systems Engineer",
            summary="Direct posting on company page",
            metadata={"url": "https://example.com/jobs/1"},
        )
        saved, created = store.create_or_get_candidate(first)
        assert created is True
        assert saved.id == first.id
        assert saved.observation_id == "obs-001"

        duplicate = Candidate(
            observation_id="obs-001",
            source_id="company-careers",
            opportunity_type="freelance",
            title="Different Title Should Be Ignored",
        )
        existing, created_again = store.create_or_get_candidate(duplicate)
        assert created_again is False
        assert existing.id == first.id
        assert existing.title == "Systems Engineer"
        assert existing.opportunity_type == "job"
        assert len(store.list_candidates()) == 1


def test_persistence_across_reopen(tmp_path: Path) -> None:
    db_path = tmp_path / "persist.db"
    observed_at = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

    with OpportunityStore(db_path) as store:
        candidate, _ = store.create_or_get_candidate(
            Candidate(
                observation_id="obs-persist-1",
                opportunity_type="collaboration",
                title="Open-source robotics sprint",
            )
        )
        evaluation = store.add_evaluation(
            Evaluation(
                candidate_id=candidate.id,
                ranking_score=0.87,
                reasons=["Aligns with hardware/software making", "Low competition"],
                uncertainty="Time commitment is not stated",
                missing_information=["Weekly hours", "Location requirements"],
                context_provenance=[
                    ContextProvenance(
                        source="personal-context",
                        claim_id="claim-42",
                        summary="Enjoys building physical + software projects",
                        observed_at=observed_at,
                        confidence=0.9,
                    )
                ],
                recommended_route="human_review",
                missing_capability=MissingCapability(
                    capability="event-rsvp-adapter",
                    rationale="No adapter exists yet to RSVP to community sprints",
                    priority="low",
                ),
            )
        )
        for kind in FeedbackKind:
            store.add_feedback(
                Feedback(
                    candidate_id=candidate.id,
                    kind=kind,
                    note=f"note for {kind.value}",
                    payload={"kind": kind.value},
                )
            )
        action = store.create_action(
            ActionRecord(
                candidate_id=candidate.id,
                adapter_name="manual_prep",
                action_type="prepare_intro_note",
                payload={"draft": "Hello!"},
            )
        )

    # Reopen from disk and verify everything round-tripped cleanly
    with OpportunityStore(db_path) as store:
        loaded_candidate = store.get_candidate(candidate.id)
        assert loaded_candidate is not None
        assert loaded_candidate.opportunity_type == "collaboration"

        loaded_eval = store.get_latest_evaluation(candidate.id)
        assert loaded_eval is not None
        assert loaded_eval.id == evaluation.id
        assert loaded_eval.ranking_score == pytest.approx(0.87)
        assert loaded_eval.reasons == ["Aligns with hardware/software making", "Low competition"]
        assert loaded_eval.uncertainty == "Time commitment is not stated"
        assert loaded_eval.missing_information == ["Weekly hours", "Location requirements"]
        assert len(loaded_eval.context_provenance) == 1
        assert loaded_eval.context_provenance[0].observed_at == observed_at
        assert loaded_eval.missing_capability is not None
        assert loaded_eval.missing_capability.capability == "event-rsvp-adapter"

        feedback_list = store.list_feedback(candidate.id)
        assert [f.kind for f in feedback_list] == list(FeedbackKind)

        loaded_action = store.get_action(action.id)
        assert loaded_action is not None
        assert loaded_action.status == ActionStatus.DRAFT
        assert len(loaded_action.receipts) == 1
        assert loaded_action.receipts[0].event == "created"


def test_leaderboard_uses_latest_evaluation_and_filters_status() -> None:
    with OpportunityStore(":memory:") as store:
        c1, _ = store.create_or_get_candidate(
            Candidate(observation_id="obs-1", title="Low then High")
        )
        c2, _ = store.create_or_get_candidate(Candidate(observation_id="obs-2", title="Medium"))
        c3, _ = store.create_or_get_candidate(
            Candidate(observation_id="obs-3", title="Rejected High")
        )

        store.transition_candidate_status(c1.id, CandidateStatus.EVALUATED)
        store.transition_candidate_status(c2.id, CandidateStatus.EVALUATED)
        store.transition_candidate_status(c3.id, CandidateStatus.REJECTED)

        store.add_evaluation(Evaluation(candidate_id=c1.id, ranking_score=0.2))
        store.add_evaluation(Evaluation(candidate_id=c1.id, ranking_score=0.95))
        store.add_evaluation(Evaluation(candidate_id=c2.id, ranking_score=0.6))
        store.add_evaluation(Evaluation(candidate_id=c3.id, ranking_score=0.99))

        board = store.get_leaderboard(statuses=[CandidateStatus.EVALUATED])
        assert [c.id for c, _ in board] == [c1.id, c2.id]
        assert board[0][1].ranking_score == pytest.approx(0.95)


def test_candidate_state_transition_invariants() -> None:
    with OpportunityStore(":memory:") as store:
        c, _ = store.create_or_get_candidate(Candidate(observation_id="obs-state-1"))

        # Cannot jump directly from NEW to ACCEPTED or QUEUED
        with pytest.raises(InvalidStateTransitionError):
            store.transition_candidate_status(c.id, CandidateStatus.ACCEPTED)
        with pytest.raises(InvalidStateTransitionError):
            store.transition_candidate_status(c.id, CandidateStatus.QUEUED)

        # Valid lifecycle: NEW -> EVALUATED -> QUEUED -> SNOOZED -> ACCEPTED -> ARCHIVED
        store.transition_candidate_status(c.id, CandidateStatus.EVALUATED)
        store.transition_candidate_status(c.id, CandidateStatus.QUEUED)
        store.transition_candidate_status(c.id, CandidateStatus.SNOOZED)
        store.transition_candidate_status(c.id, CandidateStatus.ACCEPTED)
        store.transition_candidate_status(c.id, CandidateStatus.ARCHIVED)

        # ARCHIVED is terminal
        with pytest.raises(InvalidStateTransitionError):
            store.transition_candidate_status(c.id, CandidateStatus.QUEUED)

        # Unknown candidate raises RecordNotFoundError
        with pytest.raises(RecordNotFoundError):
            store.transition_candidate_status("missing-id", CandidateStatus.EVALUATED)


def test_action_approval_state_machine_invariants() -> None:
    with OpportunityStore(":memory:") as store:
        c, _ = store.create_or_get_candidate(Candidate(observation_id="obs-act-1"))
        action = store.create_action(
            ActionRecord(
                candidate_id=c.id,
                adapter_name="job_application",
                action_type="submit_application",
            )
        )

        # Cannot skip AWAITING_APPROVAL
        with pytest.raises(InvalidStateTransitionError):
            store.transition_action_status(action.id, ActionStatus.APPROVED, actor="human")
        with pytest.raises(InvalidStateTransitionError):
            store.transition_action_status(action.id, ActionStatus.EXECUTING, actor="system")

        # Move to AWAITING_APPROVAL
        action = store.transition_action_status(
            action.id, ActionStatus.AWAITING_APPROVAL, actor="system"
        )
        assert action.approval_actor is None
        assert action.approved_at is None

        # Cannot execute directly from AWAITING_APPROVAL without APPROVED
        with pytest.raises(InvalidStateTransitionError):
            store.transition_action_status(action.id, ActionStatus.EXECUTING, actor="system")

        # Approve
        action = store.transition_action_status(
            action.id, ActionStatus.APPROVED, actor="cedgo", details={"channel": "discord"}
        )
        assert action.status == ActionStatus.APPROVED
        assert action.approval_actor == "cedgo"
        assert action.approved_at is not None

        # Execute -> UNKNOWN_OUTCOME -> reconcile to SUCCEEDED
        store.transition_action_status(action.id, ActionStatus.EXECUTING, actor="adapter")
        store.transition_action_status(action.id, ActionStatus.UNKNOWN_OUTCOME, actor="adapter")
        final = store.transition_action_status(
            action.id,
            ActionStatus.SUCCEEDED,
            actor="human",
            event="reconciled",
            details={"confirmation": "email-receipt-123"},
        )
        assert final.status == ActionStatus.SUCCEEDED
        assert len(final.receipts) == 6
        assert final.receipts[-1].event == "reconciled"

        # SUCCEEDED is terminal
        with pytest.raises(InvalidStateTransitionError):
            store.transition_action_status(action.id, ActionStatus.FAILED, actor="system")
