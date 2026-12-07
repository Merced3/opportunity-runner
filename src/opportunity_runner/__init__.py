"""Opportunity Runner: opportunity-neutral evaluation, ranking, and approval coordination."""

from opportunity_runner.config import Config
from opportunity_runner.models import (
    ACTION_TRANSITIONS,
    CANDIDATE_TRANSITIONS,
    ActionReceipt,
    ActionRecord,
    ActionStatus,
    Candidate,
    CandidateStatus,
    ContextProvenance,
    Evaluation,
    Feedback,
    FeedbackKind,
    InvalidStateTransitionError,
    MissingCapability,
    validate_action_transition,
    validate_candidate_transition,
)
from opportunity_runner.store import OpportunityStore, RecordNotFoundError

__all__ = [
    "ACTION_TRANSITIONS",
    "CANDIDATE_TRANSITIONS",
    "ActionReceipt",
    "ActionRecord",
    "ActionStatus",
    "Candidate",
    "CandidateStatus",
    "Config",
    "ContextProvenance",
    "Evaluation",
    "Feedback",
    "FeedbackKind",
    "InvalidStateTransitionError",
    "MissingCapability",
    "OpportunityStore",
    "RecordNotFoundError",
    "validate_action_transition",
    "validate_candidate_transition",
]
