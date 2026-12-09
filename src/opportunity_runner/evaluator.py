"""Opportunity-agnostic evaluation pipeline and live ranked leaderboard."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from opportunity_runner.constraints import HardConstraints, check_hard_constraints
from opportunity_runner.models import (
    Candidate,
    CandidateStatus,
    ContextProvenance,
    Evaluation,
    Feedback,
    FeedbackKind,
    MissingCapability,
)
from opportunity_runner.personal_context_client import PersonalContextSnapshot
from opportunity_runner.store import OpportunityStore

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9+#._-]{1,}")

_STOPWORDS: frozenset[str] = frozenset({
    "about", "after", "all", "also", "and", "any", "are", "been", "but", "can",
    "for", "from", "has", "have", "into", "its", "more", "not", "now", "our",
    "out", "over", "per", "that", "the", "their", "them", "then", "there",
    "these", "they", "this", "through", "under", "use", "using", "very", "was",
    "were", "what", "when", "where", "which", "who", "will", "with", "would",
    "you", "your",
})

# Opportunity-type classification cues (domain-agnostic; more specific types
# are checked before broader types on tie-breaks so jobs are not favored by default).
_OPPORTUNITY_TYPE_CUES: tuple[tuple[str, frozenset[str]], ...] = (
    ("grant", frozenset({
        "grant", "fellowship", "scholarship", "funding", "funded", "stipend",
        "award", "microgrant", "residency", "sponsorship",
    })),
    ("freelance", frozenset({
        "freelance", "contract", "contractor", "bounty", "consulting", "consultant",
        "gig", "client", "hourly", "retainer", "rfp", "proposal",
    })),
    ("event", frozenset({
        "event", "conference", "cfp", "talk", "speaker", "speakers", "workshop",
        "hackathon", "meetup", "summit", "symposium", "panel", "demo",
    })),
    ("collaboration", frozenset({
        "collaboration", "collaborate", "collaborator", "co-founder", "cofounder",
        "partner", "partnership", "open-source", "maintainer", "co-author",
        "contributors", "project",
    })),
    ("experiment", frozenset({
        "experiment", "pilot", "beta", "prototype", "trial", "sandbox",
        "alpha", "testbed", "challenge", "competition",
    })),
    ("job", frozenset({
        "job", "role", "hiring", "full-time", "part-time", "career", "engineer",
        "developer", "researcher", "scientist", "manager", "position", "salary",
        "careers", "career_page", "opening", "intern", "internship",
    })),
)


def _tokenize(text: str) -> set[str]:
    tokens = {m.group(0) for m in _WORD_RE.finditer(text.lower())}
    return {t for t in tokens if len(t) >= 3 and t not in _STOPWORDS}


def _flatten_strings(value: Any) -> list[str]:
    """Recursively extract string leaves from nested dict/list projection payloads."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        out: list[str] = []
        for v in value.values():
            out.extend(_flatten_strings(v))
        return out
    if isinstance(value, (list, tuple, set)):
        out = []
        for item in value:
            out.extend(_flatten_strings(item))
        return out
    return []


def hypothesize_opportunity_type(candidate: Candidate) -> str:
    """Infer an opportunity-type hypothesis from candidate metadata and text.

    Preserves an explicit non-'unknown' type already set on the candidate.
    """
    if candidate.opportunity_type and candidate.opportunity_type != "unknown":
        return candidate.opportunity_type

    meta_type = candidate.metadata.get("opportunity_type")
    if isinstance(meta_type, str) and meta_type.strip() and meta_type != "unknown":
        return meta_type.strip().lower()

    source_type = str(candidate.metadata.get("source_type") or "").lower()
    text = f"{candidate.title} {candidate.summary} {source_type}"
    tokens = _tokenize(text)
    if source_type:
        tokens.add(source_type)

    best_type = "unknown"
    best_hits = 0
    for opp_type, cues in _OPPORTUNITY_TYPE_CUES:
        hits = len(tokens & cues)
        if hits > best_hits:
            best_hits = hits
            best_type = opp_type
    return best_type


@dataclass(frozen=True)
class EvaluationResult:
    """Output of evaluating a single candidate."""

    opportunity_type: str
    evaluation: Evaluation


@dataclass(frozen=True)
class LeaderboardEntry:
    """A 1-indexed live leaderboard position for a candidate."""

    rank: int
    candidate: Candidate
    evaluation: Evaluation


class OpportunityEvaluator(Protocol):
    """Pluggable evaluator interface (deterministic v0 or future LLM-backed)."""

    def evaluate(
        self,
        candidate: Candidate,
        context_snapshot: PersonalContextSnapshot | None,
        *,
        prior_feedback: Sequence[Feedback] = (),
        feedback_candidates: dict[str, Candidate] | None = None,
        available_adapters: Sequence[str] = (),
    ) -> EvaluationResult: ...


class ContextAwareEvaluator:
    """Transparent, zero-hardcoded-policy evaluator driven by personal-context & feedback.

    Scoring is bounded in [0.0, 1.0]:
    - Context alignment: overlap between candidate text and terms extracted from
      `PersonalContextSnapshot` records/projections (with optional negative-cue
      penalties if projections explicitly list `avoid`/`anti_goals`).
    - Completeness: small bonus for having summary/URL/metadata.
    - Feedback calibration: bounded, modest adjustment from prior human
      accept/reject feedback on the same source or opportunity_type so selection
      improves without overfitting.
    - Missing capability: surfaced when a candidate scores above
      `missing_capability_threshold` and its opportunity_type has no registered
      execution adapter.
    """

    def __init__(
        self,
        *,
        hard_constraints: HardConstraints | None = None,
        evaluator_version: str = "context-aware-v1",
        human_review_threshold: float = 0.55,
        watch_threshold: float = 0.35,
        missing_capability_threshold: float = 0.60,
    ) -> None:
        self.hard_constraints = hard_constraints or HardConstraints()
        self.evaluator_version = evaluator_version
        self.human_review_threshold = human_review_threshold
        self.watch_threshold = watch_threshold
        self.missing_capability_threshold = missing_capability_threshold

    def evaluate(
        self,
        candidate: Candidate,
        context_snapshot: PersonalContextSnapshot | None,
        *,
        prior_feedback: Sequence[Feedback] = (),
        feedback_candidates: dict[str, Candidate] | None = None,
        available_adapters: Sequence[str] = (),
    ) -> EvaluationResult:
        opp_type = hypothesize_opportunity_type(candidate)

        # 0. Hard constraints gate
        effective_constraints = self.hard_constraints.merged_with_context(context_snapshot)
        constraint_check = check_hard_constraints(candidate, effective_constraints)
        if not constraint_check.passed:
            return EvaluationResult(
                opportunity_type=opp_type,
                evaluation=Evaluation(
                    candidate_id=candidate.id,
                    ranking_score=0.0,
                    reasons=constraint_check.reasons,
                    uncertainty="",
                    missing_information=[],
                    context_provenance=[],
                    recommended_route="filtered_hard_constraint",
                    missing_capability=None,
                    actionable_play="",
                    evaluator_version=self.evaluator_version,
                ),
            )

        candidate_text = f"{candidate.title} {candidate.summary}"
        candidate_tokens = _tokenize(candidate_text)

        reasons: list[str] = []
        uncertainty_notes: list[str] = []
        missing_info: list[str] = []
        provenance: list[ContextProvenance] = []

        # 1. Inspect candidate completeness & missing information
        if not candidate.summary.strip():
            missing_info.append("No detailed summary/description in observation.")
        if not candidate.metadata.get("canonical_url"):
            missing_info.append("No canonical URL provided.")
        if opp_type == "unknown":
            missing_info.append("Opportunity type could not be inferred from available fields.")

        completeness_score = 0.15
        if candidate.title.strip():
            completeness_score += 0.05
        if candidate.summary.strip():
            completeness_score += 0.05
        if candidate.metadata.get("canonical_url"):
            completeness_score += 0.05

        # 2. Extract personal-context positive & negative terms (no hardcoded policy)
        positive_terms: set[str] = set()
        avoid_terms: set[str] = set()

        if context_snapshot is None or not context_snapshot.available:
            uncertainty_notes.append(
                "personal-context snapshot unavailable; ranking relies only on "
                "observation completeness and prior feedback."
            )
            if context_snapshot and context_snapshot.error:
                uncertainty_notes.append(f"Context error: {context_snapshot.error}")
            context_score = 0.20  # neutral fallback under uncertainty
        else:
            uncertainty_notes.extend(context_snapshot.uncertainty)
            for proj in context_snapshot.projections.values():
                for key, val in proj.data.items():
                    key_lower = key.lower()
                    extracted = _flatten_strings(val)
                    tokens: set[str] = set()
                    for s in extracted:
                        tokens.update(_tokenize(s))
                    if key_lower in {"avoid", "anti_goals", "exclusions", "not_interested"}:
                        avoid_terms.update(tokens)
                    else:
                        positive_terms.update(tokens)
                provenance.extend(proj.to_provenance())

            for rec in context_snapshot.records:
                if rec.deleted:
                    continue
                rec_tokens = _tokenize(rec.content) | {t.lower() for t in rec.tags}
                positive_terms.update(rec_tokens)
                if rec_tokens & candidate_tokens:
                    provenance.append(rec.to_provenance())

            if not positive_terms and not avoid_terms:
                uncertainty_notes.append(
                    "personal-context snapshot contained no usable terms."
                )
                context_score = 0.20
            else:
                matched_pos = sorted(candidate_tokens & positive_terms)
                matched_avoid = sorted(candidate_tokens & avoid_terms)

                if matched_pos:
                    # Smooth saturation: 1 match -> ~0.25, 3 matches -> ~0.50, 6+ -> 0.65
                    context_score = min(0.65, 0.15 + 0.10 * len(matched_pos))
                    sample = ", ".join(matched_pos[:6])
                    reasons.append(
                        f"Matches personal-context signals ({len(matched_pos)} terms: {sample})."
                    )
                else:
                    context_score = 0.05
                    reasons.append("No direct overlap with current personal-context terms.")

                if matched_avoid:
                    penalty = min(0.45, 0.20 * len(matched_avoid))
                    context_score = max(0.0, context_score - penalty)
                    sample_avoid = ", ".join(matched_avoid[:4])
                    reasons.append(
                        f"Conflicts with personal-context exclusions ({sample_avoid})."
                    )

        # 3. Bounded calibration from prior human feedback + rejection-note suppression
        feedback_delta = 0.0
        rejected_note_terms: set[str] = set()
        if prior_feedback:
            for fb in prior_feedback:
                if fb.kind == FeedbackKind.REJECT and fb.note.strip():
                    rejected_note_terms.update(_tokenize(fb.note))

        if prior_feedback and feedback_candidates:
            same_source_accepts = 0
            same_source_rejects = 0
            same_type_accepts = 0
            same_type_rejects = 0
            for fb in prior_feedback:
                ref = feedback_candidates.get(fb.candidate_id)
                if ref is None or ref.id == candidate.id:
                    continue
                if candidate.source_id and ref.source_id == candidate.source_id:
                    if fb.kind == FeedbackKind.ACCEPT:
                        same_source_accepts += 1
                    elif fb.kind == FeedbackKind.REJECT:
                        same_source_rejects += 1
                if opp_type != "unknown" and ref.opportunity_type == opp_type:
                    if fb.kind == FeedbackKind.ACCEPT:
                        same_type_accepts += 1
                    elif fb.kind == FeedbackKind.REJECT:
                        same_type_rejects += 1

            source_net = same_source_accepts - same_source_rejects
            type_net = same_type_accepts - same_type_rejects
            # Strictly bounded in [-0.15, +0.15] to prevent overfitting
            feedback_delta = max(-0.15, min(0.15, 0.05 * source_net + 0.03 * type_net))
            if feedback_delta > 0:
                reasons.append(
                    f"Boosted (+{feedback_delta:.2f}) by positive prior feedback on similar items."
                )
            elif feedback_delta < 0:
                reasons.append(
                    f"Penalized ({feedback_delta:.2f}) by negative prior feedback on similar items."
                )

        matched_rejected_notes = sorted(candidate_tokens & rejected_note_terms)
        if matched_rejected_notes:
            note_penalty = min(0.40, 0.20 * len(matched_rejected_notes))
            feedback_delta -= note_penalty
            reasons.append(
                f"Suppressed (-{note_penalty:.2f}) by prior rejection feedback "
                f"({', '.join(matched_rejected_notes[:4])})."
            )

        # 4. Combine & clamp final ranking score
        raw_score = completeness_score + context_score + feedback_delta
        ranking_score = round(max(0.0, min(1.0, raw_score)), 4)

        if opp_type != "unknown":
            reasons.append(f"Hypothesized opportunity type: {opp_type}.")
        else:
            uncertainty_notes.append("Opportunity type is unknown; human classification helpful.")

        # 5. Route recommendation
        if ranking_score >= self.human_review_threshold:
            recommended_route = "human_review"
        elif ranking_score >= self.watch_threshold:
            recommended_route = "watch"
        else:
            recommended_route = "archive_low_signal"

        # 6. Optional missing-capability note when promising but no adapter exists
        adapter_set = {a.lower() for a in available_adapters}
        missing_capability: MissingCapability | None = None
        if (
            ranking_score >= self.missing_capability_threshold
            and opp_type != "unknown"
            and opp_type.lower() not in adapter_set
        ):
            missing_capability = MissingCapability(
                capability=f"{opp_type}_execution_adapter",
                rationale=(
                    f"Candidate scored {ranking_score:.2f} as a '{opp_type}' opportunity, "
                    f"but no '{opp_type}' execution adapter is currently registered."
                ),
                priority="high" if ranking_score >= 0.75 else "medium",
            )

        # Deduplicate provenance by (source, claim_id)
        seen_prov: set[tuple[str, str]] = set()
        deduped_prov: list[ContextProvenance] = []
        for p in provenance:
            key = (p.source, p.claim_id)
            if key not in seen_prov:
                seen_prov.add(key)
                deduped_prov.append(p)

        evaluation = Evaluation(
            candidate_id=candidate.id,
            ranking_score=ranking_score,
            reasons=reasons,
            uncertainty=" ".join(uncertainty_notes),
            missing_information=missing_info,
            context_provenance=deduped_prov,
            recommended_route=recommended_route,
            missing_capability=missing_capability,
            evaluator_version=self.evaluator_version,
        )
        return EvaluationResult(opportunity_type=opp_type, evaluation=evaluation)


class EvaluationPipeline:
    """Coordinates candidate evaluation, persistence, and live leaderboard queries."""

    def __init__(
        self,
        store: OpportunityStore,
        evaluator: OpportunityEvaluator | None = None,
        *,
        available_adapters: Iterable[str] = (),
    ) -> None:
        self.store = store
        self.evaluator: OpportunityEvaluator = evaluator or ContextAwareEvaluator()
        self.available_adapters = tuple(available_adapters)

    def _load_feedback_context(self) -> tuple[list[Feedback], dict[str, Candidate]]:
        feedback_items = self.store.list_all_feedback(limit=200)
        candidates: dict[str, Candidate] = {}
        for fb in feedback_items:
            if fb.candidate_id not in candidates:
                cand = self.store.get_candidate(fb.candidate_id)
                if cand is not None:
                    candidates[fb.candidate_id] = cand
        return feedback_items, candidates

    def evaluate_candidate(
        self,
        candidate: Candidate,
        context_snapshot: PersonalContextSnapshot | None,
    ) -> tuple[Candidate, Evaluation]:
        """Evaluate a single candidate, persist the Evaluation, and update status if NEW."""
        prior_feedback, feedback_candidates = self._load_feedback_context()
        result = self.evaluator.evaluate(
            candidate,
            context_snapshot,
            prior_feedback=prior_feedback,
            feedback_candidates=feedback_candidates,
            available_adapters=self.available_adapters,
        )
        if result.opportunity_type != candidate.opportunity_type:
            candidate = self.store.update_candidate_opportunity_type(
                candidate.id,
                result.opportunity_type,
            )
        self.store.add_evaluation(result.evaluation)
        if candidate.status == CandidateStatus.NEW:
            target = (
                CandidateStatus.REJECTED
                if result.evaluation.recommended_route
                in {"filtered_hard_constraint", "filtered_not_actionable"}
                else CandidateStatus.EVALUATED
            )
            candidate = self.store.transition_candidate_status(
                candidate.id,
                target,
            )
        return candidate, result.evaluation

    def evaluate_new_candidates(
        self,
        context_snapshot: PersonalContextSnapshot | None,
        *,
        limit: int = 50,
    ) -> list[tuple[Candidate, Evaluation]]:
        """Evaluate all NEW candidates up to *limit*."""
        new_candidates = self.store.list_candidates(status=CandidateStatus.NEW, limit=limit)
        results: list[tuple[Candidate, Evaluation]] = []
        for candidate in new_candidates:
            results.append(self.evaluate_candidate(candidate, context_snapshot))
        return results

    def re_evaluate_active_candidates(
        self,
        context_snapshot: PersonalContextSnapshot | None,
        *,
        limit: int = 50,
    ) -> list[tuple[Candidate, Evaluation]]:
        """Re-evaluate EVALUATED and SNOOZED candidates to refresh live leaderboard rankings."""
        results: list[tuple[Candidate, Evaluation]] = []
        for status in (CandidateStatus.EVALUATED, CandidateStatus.SNOOZED):
            for candidate in self.store.list_candidates(status=status, limit=limit):
                results.append(self.evaluate_candidate(candidate, context_snapshot))
        return results

    def get_live_leaderboard(
        self,
        *,
        limit: int = 20,
        statuses: list[CandidateStatus] | None = None,
    ) -> list[LeaderboardEntry]:
        """Return the 1-indexed live ranked leaderboard."""
        rows = self.store.get_leaderboard(limit=limit, statuses=statuses)
        return [
            LeaderboardEntry(rank=idx, candidate=cand, evaluation=ev)
            for idx, (cand, ev) in enumerate(rows, start=1)
        ]
