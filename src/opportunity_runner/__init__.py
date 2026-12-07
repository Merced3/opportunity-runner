"""Opportunity Runner: opportunity-neutral evaluation, ranking, and approval coordination."""

from opportunity_runner.config import Config
from opportunity_runner.intake import (
    DEFAULT_OBSERVER_CURSOR_KEY,
    IntakeResult,
    IntakeService,
    observation_to_candidate,
    wire_intake_job,
)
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
from opportunity_runner.observer_client import (
    ObservationPage,
    ObserverClient,
    ObserverObservation,
    ObserverUnavailableError,
)
from opportunity_runner.personal_context_client import (
    PersonalContextClient,
    PersonalContextProjection,
    PersonalContextRecord,
    PersonalContextSearchHit,
    PersonalContextSnapshot,
    PersonalContextUnavailableError,
)
from opportunity_runner.store import OpportunityStore, RecordNotFoundError

__all__ = [
    "ACTION_TRANSITIONS",
    "CANDIDATE_TRANSITIONS",
    "DEFAULT_OBSERVER_CURSOR_KEY",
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
    "IntakeResult",
    "IntakeService",
    "InvalidStateTransitionError",
    "MissingCapability",
    "ObservationPage",
    "ObserverClient",
    "ObserverObservation",
    "ObserverUnavailableError",
    "OpportunityStore",
    "PersonalContextClient",
    "PersonalContextProjection",
    "PersonalContextRecord",
    "PersonalContextSearchHit",
    "PersonalContextSnapshot",
    "PersonalContextUnavailableError",
    "RecordNotFoundError",
    "observation_to_candidate",
    "validate_action_transition",
    "validate_candidate_transition",
    "wire_intake_job",
]
