"""Offline tests for Session 07: hard constraints, LLM eval, actionability gate, and accept prep."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from opportunity_runner.config import Config
from opportunity_runner.constraints import HardConstraints, check_hard_constraints
from opportunity_runner.evaluator import (
    ContextAwareEvaluator,
    EvaluationPipeline,
    LeaderboardEntry,
)
from opportunity_runner.intake import observation_to_candidate
from opportunity_runner.llm_evaluator import LLMAssistedEvaluator
from opportunity_runner.material_prep import MaterialPreparer
from opportunity_runner.models import (
    ActionStatus,
    Candidate,
    CandidateStatus,
    Feedback,
    FeedbackKind,
)
from opportunity_runner.observer_client import ObserverObservation
from opportunity_runner.personal_context_client import (
    PersonalContextProjection,
    PersonalContextRecord,
    PersonalContextSnapshot,
)
from opportunity_runner.review_queue import ReviewQueueService, format_review_message
from opportunity_runner.store import OpportunityStore


class FakeLLMClient:
    """Deterministic fake LLMClient for offline tests."""

    def __init__(self, response: dict[str, Any]) -> None:
        self.response = response
        self.calls: list[tuple[str, str]] = []

    def complete_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        self.calls.append((system_prompt, user_prompt))
        return dict(self.response)


class FakeTransport:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send_review_item(self, text: str, *, reply_to_id: str | None = None) -> str:
        self.messages.append(text)
        return f"msg-{len(self.messages)}"


def _sample_context() -> PersonalContextSnapshot:
    now = datetime.now(UTC)
    return PersonalContextSnapshot(
        available=True,
        fetched_at=now,
        projections={
            "current_mission": PersonalContextProjection(
                name="current_mission",
                version=1,
                model="test-model",
                data={
                    "focus": "Local automation tools, physical+tech leverage, high-$/hr bridges",
                    "constraints": {
                        "home_city": "San Antonio",
                        "home_state": "TX",
                        "home_country": "US",
                        "radius_miles": 20,
                    },
                },
                generated_at=now,
            )
        },
        records=[
            PersonalContextRecord(
                id="rec-1",
                content="Built Python automation and local web tools for small businesses.",
                source_system="notes",
                source_channel_id="ch-1",
                source_name="projects",
                tags=["python", "automation", "public"],
                created_at=now,
            ),
            PersonalContextRecord(
                id="rec-private",
                content="Private journal: feeling tired this week.",
                source_system="journal",
                source_channel_id="ch-2",
                source_name="private_diary",
                tags=["private"],
                created_at=now,
            ),
        ],
    )


def test_observer_rich_metadata_flows_to_candidate() -> None:
    obs = ObserverObservation.from_dict(
        {
            "seq": 42,
            "id": "obs-42",
            "source_type": "rss",
            "source_id": "sanantonio_report",
            "external_id": "ext-42",
            "canonical_url": "https://example.com/42",
            "observed_at": "2026-12-09T12:00:00Z",
            "title": "Local small business grant open in San Antonio",
            "raw_content": "<p>Raw</p>",
            "content_hash": "abc",
            "summary": "Clean summary about local grant.",
            "location": {
                "city": "San Antonio",
                "state": "TX",
                "country": "US",
                "work_mode": "onsite",
            },
        }
    )
    cand = observation_to_candidate(obs)
    assert cand.summary == "Clean summary about local grant."
    assert cand.metadata["location"]["city"] == "San Antonio"


def test_hard_constraints_filter_location_radius_and_exclusions() -> None:
    constraints = HardConstraints(
        home_city="San Antonio",
        home_state="TX",
        home_country="US",
        radius_miles=20.0,
        allow_remote=True,
        exclude_keywords=("sales", "account executive"),
    )

    # Local San Antonio passes
    local = Candidate(
        observation_id="obs-sa",
        title="Local HVAC shop needs scheduling automation",
        metadata={"location": {"city": "San Antonio", "state": "TX", "country": "US"}},
    )
    assert check_hard_constraints(local, constraints).passed is True

    # Nearby Schertz (~16 mi) passes
    nearby = Candidate(
        observation_id="obs-schertz",
        title="Equipment auction in Schertz",
        metadata={"location": {"city": "Schertz", "state": "TX", "country": "US"}},
    )
    assert check_hard_constraints(nearby, constraints).passed is True

    # Austin (~80 mi > 20 mi) fails
    austin = Candidate(
        observation_id="obs-aus",
        title="Onsite technician in Austin",
        metadata={
            "location": {"city": "Austin", "state": "TX", "country": "US", "work_mode": "onsite"}
        },
    )
    res_aus = check_hard_constraints(austin, constraints)
    assert res_aus.passed is False
    assert any("Out of radius" in r for r in res_aus.reasons)

    # Japan fails
    japan = Candidate(
        observation_id="obs-jp",
        title="Software Engineer (Tokyo, Japan)",
    )
    res_jp = check_hard_constraints(japan, constraints)
    assert res_jp.passed is False
    assert any("Out of country" in r for r in res_jp.reasons)

    # Remote US passes
    remote_us = Candidate(
        observation_id="obs-rem",
        title="Remote Python Contract",
        metadata={"location": {"country": "US", "work_mode": "remote"}},
    )
    assert check_hard_constraints(remote_us, constraints).passed is True

    # Sales keyword excluded
    sales = Candidate(
        observation_id="obs-sales",
        title="Enterprise Account Executive - Remote",
        metadata={"location": {"country": "US", "work_mode": "remote"}},
    )
    res_sales = check_hard_constraints(sales, constraints)
    assert res_sales.passed is False
    assert any("Excluded by hard keyword" in r for r in res_sales.reasons)


def test_llm_evaluator_actionability_gate_and_hard_constraint_short_circuit() -> None:
    store = OpportunityStore(":memory:")
    ctx = _sample_context()

    # 1. Hard-constrained candidate never calls LLM and transitions to REJECTED
    fake_llm = FakeLLMClient(
        {
            "opportunity_type": "pain_point",
            "ranking_score": 0.85,
            "is_actionable": True,
            "actionable_play": "Reach out to the shop owner with a 1-page scheduling prototype.",
            "reasons": ["Direct local pain point"],
        }
    )
    evaluator = LLMAssistedEvaluator(
        llm_client=fake_llm,
        hard_constraints=HardConstraints(
            home_city="San Antonio",
            home_state="TX",
            home_country="US",
            radius_miles=20.0,
            exclude_keywords=("sales",),
        ),
    )
    pipeline = EvaluationPipeline(store, evaluator=evaluator)

    bad_cand, _ = store.create_or_get_candidate(
        Candidate(observation_id="obs-bad", title="Senior Sales Manager - Tokyo, Japan")
    )
    updated_bad, eval_bad = pipeline.evaluate_candidate(bad_cand, ctx)
    assert updated_bad.status == CandidateStatus.REJECTED
    assert eval_bad.recommended_route == "filtered_hard_constraint"
    assert len(fake_llm.calls) == 0  # LLM was NOT called

    # 2. Actionable candidate passes, persists actionable_play, and renders in review card
    good_cand, _ = store.create_or_get_candidate(
        Candidate(
            observation_id="obs-good",
            title="San Antonio bakery asking for simple order-tracking tool",
            summary="Local owner looking for help automating weekend order sheets.",
            metadata={"location": {"city": "San Antonio", "state": "TX", "country": "US"}},
        )
    )
    updated_good, eval_good = pipeline.evaluate_candidate(good_cand, ctx)
    assert updated_good.status == CandidateStatus.EVALUATED
    assert eval_good.recommended_route == "human_review"
    assert "scheduling prototype" in eval_good.actionable_play
    reloaded = store.get_latest_evaluation(good_cand.id)
    assert reloaded is not None
    assert reloaded.actionable_play == eval_good.actionable_play

    card = format_review_message(
        LeaderboardEntry(rank=1, candidate=updated_good, evaluation=eval_good)
    )
    assert "**How to take advantage of this:**" in card

    # 3. Non-actionable news article is filtered out as noise
    news_llm = FakeLLMClient(
        {
            "opportunity_type": "unknown",
            "ranking_score": 0.72,
            "is_actionable": False,
            "actionable_play": "",
            "reasons": ["Interesting industry news"],
        }
    )
    news_pipeline = EvaluationPipeline(store, evaluator=LLMAssistedEvaluator(llm_client=news_llm))
    news_cand, _ = store.create_or_get_candidate(
        Candidate(observation_id="obs-news", title="Tech giant announces new headquarters")
    )
    updated_news, eval_news = news_pipeline.evaluate_candidate(news_cand, ctx)
    assert updated_news.status == CandidateStatus.REJECTED
    assert eval_news.recommended_route == "filtered_not_actionable"
    assert eval_news.ranking_score <= 0.25


def test_rejection_note_suppresses_similar_noise_in_deterministic_fallback() -> None:
    evaluator = ContextAwareEvaluator()
    ctx = _sample_context()
    cand = Candidate(
        observation_id="obs-s1",
        title="Outbound Sales Development Representative",
        summary="Python automation SaaS sales team.",
    )
    base_res = evaluator.evaluate(cand, ctx)
    prior_fb = [
        Feedback(
            candidate_id="other-id",
            kind=FeedbackKind.REJECT,
            note="not a sales outbound role",
        )
    ]
    suppressed_res = evaluator.evaluate(cand, ctx, prior_feedback=prior_fb)
    assert suppressed_res.evaluation.ranking_score < base_res.evaluation.ranking_score
    assert any("Suppressed" in r for r in suppressed_res.evaluation.reasons)


def test_accept_triggers_llm_material_prep_and_posts_discord_summary(tmp_path: Path) -> None:
    store = OpportunityStore(":memory:")
    transport = FakeTransport()
    ctx = _sample_context()
    fake_llm = FakeLLMClient(
        {
            "sections": {
                "Tailored Highlights / Resume Bullets": "- Built Python automation tools.",
                "Concise Pitch / Outreach Draft": "Hi! I can build a lightweight order tracker.",
            },
            "checklist": ["Confirm timeline", "Send draft after approval"],
        }
    )
    preparer = MaterialPreparer(store, artifacts_dir=tmp_path, llm_client=fake_llm)

    cand, _ = store.create_or_get_candidate(
        Candidate(
            observation_id="obs-acc",
            opportunity_type="freelance",
            title="San Antonio bakery order-tracking automation",
            summary="Needs simple weekend order sheet automation.",
            status=CandidateStatus.QUEUED,
        )
    )

    def _on_accept(accepted_cand: Candidate) -> str:
        _, action = preparer.prepare_for_candidate(
            accepted_cand.id,
            ctx,
            submit_for_approval=True,
            transport=transport,
        )
        return action.id

    review_svc = ReviewQueueService(store, transport=transport, on_accept=_on_accept)
    updated, _ = review_svc.record_human_feedback(
        kind=FeedbackKind.ACCEPT,
        candidate_ref=cand.id[:8],
    )
    assert updated.status == CandidateStatus.ACCEPTED
    actions = store.list_actions(candidate_id=cand.id)
    assert len(actions) == 1
    assert actions[0].status == ActionStatus.AWAITING_APPROVAL
    assert len(transport.messages) == 1
    assert "Draft Ready" in transport.messages[0]
    assert "lightweight order tracker" in transport.messages[0]
    assert "Private journal" not in transport.messages[0]


def test_config_from_env_parses_constraints_llm_and_avatar() -> None:
    cfg = Config.from_env(
        {
            "OPPORTUNITY_RUNNER_HOME_CITY": "San Antonio",
            "OPPORTUNITY_RUNNER_HOME_STATE": "TX",
            "OPPORTUNITY_RUNNER_HOME_COUNTRY": "US",
            "OPPORTUNITY_RUNNER_RADIUS_MILES": "20",
            "OPPORTUNITY_RUNNER_EXCLUDE_KEYWORDS": "sales, account executive",
            "OPPORTUNITY_RUNNER_LLM_MODEL": "gpt-4o-mini",
            "DISCORD_AVATAR_URL": "https://example.com/avatar.png",
        }
    )
    assert cfg.hard_constraints.home_city == "San Antonio"
    assert cfg.hard_constraints.radius_miles == 20.0
    assert cfg.hard_constraints.exclude_keywords == ("sales", "account executive")
    assert cfg.llm_model == "gpt-4o-mini"
    assert cfg.discord_avatar_url == "https://example.com/avatar.png"
