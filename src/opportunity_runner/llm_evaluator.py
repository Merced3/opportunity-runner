"""LLM-assisted semantic evaluator with hard constraints, actionability gate, and feedback loop.

Keeps offline tests 100% deterministic via the injectable `LLMClient` protocol.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any, Protocol

import httpx

from opportunity_runner.constraints import HardConstraints, check_hard_constraints
from opportunity_runner.evaluator import (
    ContextAwareEvaluator,
    EvaluationResult,
    hypothesize_opportunity_type,
)
from opportunity_runner.models import (
    Candidate,
    ContextProvenance,
    Evaluation,
    Feedback,
    MissingCapability,
)
from opportunity_runner.personal_context_client import PersonalContextSnapshot

logger = logging.getLogger(__name__)


class LLMClientError(RuntimeError):
    """Raised when an LLM completion request fails or returns unparseable JSON."""


class LLMClient(Protocol):
    """Minimal injectable interface for structured JSON LLM completions."""

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> dict[str, Any]:
        """Return a parsed JSON object from the LLM."""
        ...


class OpenAICompatibleLLMClient:
    """Thin httpx client for OpenAI-compatible /chat/completions JSON endpoints."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        timeout_s: float = 30.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._owns_client = http_client is None
        self._client = (
            http_client
            if http_client is not None
            else httpx.Client(base_url=self.base_url, timeout=timeout_s)
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
    ) -> dict[str, Any]:
        url = "/chat/completions" if self._client.base_url else f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            response = self._client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise LLMClientError(f"LLM request failed: {exc}") from exc

        if response.status_code >= 400:
            raise LLMClientError(
                f"LLM API returned HTTP {response.status_code}: {response.text[:250]}"
            )

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
            return _parse_json_object(content)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise LLMClientError(f"Invalid LLM JSON response: {exc}") from exc


def _parse_json_object(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Expected JSON object from LLM")
    return parsed


_SYSTEM_PROMPT = """\
You are an opportunity evaluator for a personalized, low-noise opportunity-runner system.
You are strictly opportunity-type agnostic (NOT corporate-job-only). Evaluate candidates across
entrepreneurial and scarce-resource lenses:
1. Real-world pain-point & demand fit (people/businesses asking for help, automation, or solutions).
2. Local/physical + tech leverage (local assets, flips, equipment, local services + software).
3. Network & relationship value (builder groups, meetups, collaborations, grants, events).
4. High-$/hr low-drain cashflow bridges that protect time to build (realistic for the user's
   current skill level and constraints from personal-context).

CRITICAL RULES:
- Respect the user's personal-context (mission, constraints, skill level, non-software preferences).
- Respect recent human feedback (especially REJECT notes): actively suppress patterns the user
  has rejected (e.g., sales roles, out-of-area roles, executive roles, generic news).
- ACTIONABILITY GATE: Every surfaced opportunity MUST have a concrete, specific "actionable_play"
  explaining "How to take advantage of this" (e.g., who to reach out to, what small tool/service
  to offer, what event to attend, or what asset to flip/upgrade). If the item is just an
  interesting article, news story, or discussion with NO clear actionable play, set
  "is_actionable": false and "ranking_score" <= 0.25.

Respond with a single JSON object matching this schema:
{
  "opportunity_type": "job|freelance|grant|event|collaboration|experiment|local_deal|pain_point",
  "ranking_score": 0.0 to 1.0,
  "is_actionable": true or false,
  "actionable_play": "Concrete 1-2 sentence play for how to take advantage of this, or empty",
  "reasons": ["Short reason 1", "Short reason 2"],
  "uncertainty": "Short uncertainty note or empty string",
  "missing_information": ["Optional missing info item"]
}
"""


def _build_user_prompt(
    candidate: Candidate,
    context_snapshot: PersonalContextSnapshot | None,
    prior_feedback: Sequence[Feedback],
    feedback_candidates: dict[str, Candidate] | None,
) -> str:
    loc = candidate.metadata.get("location")
    url = candidate.metadata.get("canonical_url") or ""
    source_type = candidate.metadata.get("source_type") or ""

    parts: list[str] = [
        "=== CANDIDATE ===",
        f"Title: {candidate.title}",
        f"Source: {candidate.source_id} ({source_type})",
        f"URL: {url}",
        f"Location: {json.dumps(loc) if loc else 'unspecified'}",
        f"Summary: {candidate.summary[:1500] if candidate.summary else '(none)'}",
        "",
        "=== PERSONAL CONTEXT ===",
    ]

    if context_snapshot is None or not context_snapshot.available:
        parts.append("(personal-context unavailable)")
    else:
        for name, proj in context_snapshot.projections.items():
            parts.append(f"Projection [{name}]: {json.dumps(proj.data)[:1500]}")
        active_records = [r for r in context_snapshot.records if not r.deleted][:15]
        if active_records:
            parts.append("Recent records:")
            for rec in active_records:
                tags = f" [{', '.join(rec.tags)}]" if rec.tags else ""
                parts.append(f"- {rec.content[:300]}{tags}")

    parts.append("")
    parts.append("=== RECENT HUMAN FEEDBACK ===")
    if not prior_feedback:
        parts.append("(none)")
    else:
        for fb in prior_feedback[:20]:
            ref = (feedback_candidates or {}).get(fb.candidate_id)
            ref_title = ref.title if ref else fb.candidate_id[:8]
            ref_type = ref.opportunity_type if ref else "unknown"
            note = f" — note: {fb.note}" if fb.note else ""
            parts.append(f"- {fb.kind.value.upper()} [{ref_type}] '{ref_title}'{note}")

    return "\n".join(parts)


class LLMAssistedEvaluator:
    """Semantic LLM evaluator with pre-LLM hard constraint filtering & deterministic fallback."""

    def __init__(
        self,
        llm_client: LLMClient | None = None,
        *,
        hard_constraints: HardConstraints | None = None,
        fallback_evaluator: ContextAwareEvaluator | None = None,
        evaluator_version: str = "llm-assisted-v2",
        human_review_threshold: float = 0.55,
        watch_threshold: float = 0.35,
        missing_capability_threshold: float = 0.60,
    ) -> None:
        self.llm_client = llm_client
        self.hard_constraints = hard_constraints or HardConstraints()
        self.fallback_evaluator = fallback_evaluator or ContextAwareEvaluator(
            hard_constraints=self.hard_constraints,
            human_review_threshold=human_review_threshold,
            watch_threshold=watch_threshold,
            missing_capability_threshold=missing_capability_threshold,
        )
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
        # 1. Hard constraints gate FIRST (before spending an LLM call)
        effective_constraints = self.hard_constraints.merged_with_context(context_snapshot)
        constraint_check = check_hard_constraints(candidate, effective_constraints)
        if not constraint_check.passed:
            opp_type = hypothesize_opportunity_type(candidate)
            evaluation = Evaluation(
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
            )
            return EvaluationResult(opportunity_type=opp_type, evaluation=evaluation)

        # 2. If no LLM client is configured, use deterministic fallback
        if self.llm_client is None:
            return self.fallback_evaluator.evaluate(
                candidate,
                context_snapshot,
                prior_feedback=prior_feedback,
                feedback_candidates=feedback_candidates,
                available_adapters=available_adapters,
            )

        # 3. Semantic LLM evaluation
        user_prompt = _build_user_prompt(
            candidate,
            context_snapshot,
            prior_feedback,
            feedback_candidates,
        )
        try:
            raw = self.llm_client.complete_json(
                system_prompt=_SYSTEM_PROMPT,
                user_prompt=user_prompt,
            )
        except LLMClientError as exc:
            logger.warning("LLM evaluation failed for %s; falling back: %s", candidate.id, exc)
            fallback = self.fallback_evaluator.evaluate(
                candidate,
                context_snapshot,
                prior_feedback=prior_feedback,
                feedback_candidates=feedback_candidates,
                available_adapters=available_adapters,
            )
            note = f"LLM evaluator unavailable ({exc}); used deterministic fallback."
            fallback.evaluation.uncertainty = (
                f"{fallback.evaluation.uncertainty} {note}".strip()
            )
            return fallback

        opp_type = str(raw.get("opportunity_type") or "").strip().lower()
        if not opp_type:
            opp_type = hypothesize_opportunity_type(candidate)

        try:
            score = float(raw.get("ranking_score", 0.0))
        except (TypeError, ValueError):
            score = 0.0
        ranking_score = round(max(0.0, min(1.0, score)), 4)

        is_actionable = bool(raw.get("is_actionable", False))
        actionable_play = str(raw.get("actionable_play") or "").strip()

        reasons = [str(r).strip() for r in (raw.get("reasons") or []) if str(r).strip()]
        uncertainty = str(raw.get("uncertainty") or "").strip()
        missing_info = [
            str(m).strip() for m in (raw.get("missing_information") or []) if str(m).strip()
        ]

        # 4. Actionability gate: non-actionable news/posts are filtered as noise
        if not is_actionable or not actionable_play:
            ranking_score = min(ranking_score, 0.25)
            recommended_route = "filtered_not_actionable"
            if not any("actionable" in r.lower() for r in reasons):
                reasons.append("Filtered by actionability gate: no clear actionable play.")
        elif ranking_score >= self.human_review_threshold:
            recommended_route = "human_review"
        elif ranking_score >= self.watch_threshold:
            recommended_route = "watch"
        else:
            recommended_route = "archive_low_signal"

        # Collect provenance from context_snapshot
        provenance: list[ContextProvenance] = []
        if context_snapshot is not None and context_snapshot.available:
            for proj in context_snapshot.projections.values():
                provenance.extend(proj.to_provenance())

        # Optional missing capability
        adapter_set = {a.lower() for a in available_adapters}
        missing_capability: MissingCapability | None = None
        if (
            recommended_route == "human_review"
            and ranking_score >= self.missing_capability_threshold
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

        evaluation = Evaluation(
            candidate_id=candidate.id,
            ranking_score=ranking_score,
            reasons=reasons,
            uncertainty=uncertainty,
            missing_information=missing_info,
            context_provenance=provenance,
            recommended_route=recommended_route,
            missing_capability=missing_capability,
            actionable_play=actionable_play,
            evaluator_version=self.evaluator_version,
        )
        return EvaluationResult(opportunity_type=opp_type, evaluation=evaluation)
