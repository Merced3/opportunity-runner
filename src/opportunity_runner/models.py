"""Opportunity-neutral core data models and state-transition invariants."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import uuid4


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def new_id() -> str:
    """Return a new opaque string identifier."""
    return uuid4().hex


class InvalidStateTransitionError(ValueError):
    """Raised when an entity attempts a disallowed state transition."""

    def __init__(self, entity: str, current: StrEnum, target: StrEnum) -> None:
        self.entity = entity
        self.current = current
        self.target = target
        super().__init__(f"Invalid {entity} transition: {current.value!r} -> {target.value!r}")


class CandidateStatus(StrEnum):
    """Lifecycle states for an opportunity candidate."""

    NEW = "new"
    EVALUATED = "evaluated"
    QUEUED = "queued"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    SNOOZED = "snoozed"
    ARCHIVED = "archived"


CANDIDATE_TRANSITIONS: dict[CandidateStatus, frozenset[CandidateStatus]] = {
    CandidateStatus.NEW: frozenset({
        CandidateStatus.EVALUATED,
        CandidateStatus.REJECTED,
        CandidateStatus.ARCHIVED,
    }),
    CandidateStatus.EVALUATED: frozenset({
        CandidateStatus.QUEUED,
        CandidateStatus.ACCEPTED,
        CandidateStatus.REJECTED,
        CandidateStatus.SNOOZED,
        CandidateStatus.ARCHIVED,
    }),
    CandidateStatus.QUEUED: frozenset({
        CandidateStatus.ACCEPTED,
        CandidateStatus.REJECTED,
        CandidateStatus.SNOOZED,
        CandidateStatus.ARCHIVED,
    }),
    CandidateStatus.SNOOZED: frozenset({
        CandidateStatus.EVALUATED,
        CandidateStatus.QUEUED,
        CandidateStatus.ACCEPTED,
        CandidateStatus.REJECTED,
        CandidateStatus.ARCHIVED,
    }),
    CandidateStatus.ACCEPTED: frozenset({
        CandidateStatus.ARCHIVED,
    }),
    CandidateStatus.REJECTED: frozenset({
        CandidateStatus.ARCHIVED,
    }),
    CandidateStatus.ARCHIVED: frozenset(),
}


def validate_candidate_transition(current: CandidateStatus, target: CandidateStatus) -> None:
    """Validate a candidate status transition or raise InvalidStateTransitionError."""
    allowed = CANDIDATE_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise InvalidStateTransitionError("Candidate", current, target)


@dataclass
class Candidate:
    """An opportunity-neutral candidate derived from an observer observation."""

    observation_id: str
    opportunity_type: str = "unknown"
    title: str = ""
    summary: str = ""
    source_id: str = ""
    status: CandidateStatus = CandidateStatus.NEW
    metadata: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class ContextProvenance:
    """Provenance record for a piece of personal context used in evaluation."""

    source: str
    claim_id: str
    summary: str
    observed_at: datetime | None = None
    confidence: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "claim_id": self.claim_id,
            "summary": self.summary,
            "observed_at": self.observed_at.isoformat() if self.observed_at else None,
            "confidence": self.confidence,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ContextProvenance:
        observed_raw = data.get("observed_at")
        return cls(
            source=data["source"],
            claim_id=data["claim_id"],
            summary=data["summary"],
            observed_at=datetime.fromisoformat(observed_raw) if observed_raw else None,
            confidence=data.get("confidence"),
        )


@dataclass(frozen=True)
class MissingCapability:
    """Suggestion for a missing tool, adapter, or capability surfaced during evaluation."""

    capability: str
    rationale: str
    priority: str = "medium"

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability": self.capability,
            "rationale": self.rationale,
            "priority": self.priority,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MissingCapability:
        return cls(
            capability=data["capability"],
            rationale=data["rationale"],
            priority=data.get("priority", "medium"),
        )


@dataclass
class Evaluation:
    """Structured evaluation of a candidate against personal context."""

    candidate_id: str
    ranking_score: float
    reasons: list[str] = field(default_factory=list)
    uncertainty: str = ""
    missing_information: list[str] = field(default_factory=list)
    context_provenance: list[ContextProvenance] = field(default_factory=list)
    recommended_route: str = "human_review"
    missing_capability: MissingCapability | None = None
    actionable_play: str = ""
    evaluator_version: str = "v0"
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=utc_now)


class FeedbackKind(StrEnum):
    """Supported human/system feedback kinds."""

    ACCEPT = "accept"
    REJECT = "reject"
    SNOOZE = "snooze"
    CORRECTION = "correction"
    OUTCOME = "outcome"


@dataclass
class Feedback:
    """Human feedback or outcome recorded against a candidate."""

    candidate_id: str
    kind: FeedbackKind
    note: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    actor: str = "human"
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=utc_now)


class ActionStatus(StrEnum):
    """Approval and execution lifecycle states for an external action.

    No external execution occurs until an action explicitly passes through
    AWAITING_APPROVAL -> APPROVED.
    """

    DRAFT = "draft"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXECUTING = "executing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNKNOWN_OUTCOME = "unknown_outcome"


ACTION_TRANSITIONS: dict[ActionStatus, frozenset[ActionStatus]] = {
    ActionStatus.DRAFT: frozenset({
        ActionStatus.AWAITING_APPROVAL,
        ActionStatus.CANCELLED,
    }),
    ActionStatus.AWAITING_APPROVAL: frozenset({
        ActionStatus.APPROVED,
        ActionStatus.REJECTED,
        ActionStatus.CANCELLED,
    }),
    ActionStatus.APPROVED: frozenset({
        ActionStatus.EXECUTING,
        ActionStatus.CANCELLED,
    }),
    ActionStatus.EXECUTING: frozenset({
        ActionStatus.SUCCEEDED,
        ActionStatus.FAILED,
        ActionStatus.UNKNOWN_OUTCOME,
    }),
    ActionStatus.FAILED: frozenset({
        ActionStatus.AWAITING_APPROVAL,
        ActionStatus.CANCELLED,
    }),
    ActionStatus.UNKNOWN_OUTCOME: frozenset({
        ActionStatus.SUCCEEDED,
        ActionStatus.FAILED,
        ActionStatus.CANCELLED,
    }),
    ActionStatus.REJECTED: frozenset(),
    ActionStatus.CANCELLED: frozenset(),
    ActionStatus.SUCCEEDED: frozenset(),
}


def validate_action_transition(current: ActionStatus, target: ActionStatus) -> None:
    """Validate an action status transition or raise InvalidStateTransitionError."""
    allowed = ACTION_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise InvalidStateTransitionError("ActionRecord", current, target)


@dataclass(frozen=True)
class ActionReceipt:
    """Durable, append-only audit entry for an ActionRecord."""

    event: str
    actor: str
    details: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.event,
            "actor": self.actor,
            "details": self.details,
            "timestamp": self.timestamp.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ActionReceipt:
        return cls(
            event=data["event"],
            actor=data["actor"],
            details=data.get("details", {}),
            timestamp=datetime.fromisoformat(data["timestamp"]),
        )


@dataclass
class ActionRecord:
    """Approval-gated action record with durable receipts (no execution in v0)."""

    candidate_id: str
    adapter_name: str
    action_type: str
    status: ActionStatus = ActionStatus.DRAFT
    approval_actor: str | None = None
    approved_at: datetime | None = None
    receipts: list[ActionReceipt] = field(default_factory=list)
    payload: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
