"""Offline tests for evaluation pipeline, live leaderboard, discord-hub, and review queue."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from opportunity_runner.config import Config
from opportunity_runner.discord_hub import (
    DiscordHubClient,
    DiscordHubReviewTransport,
    compute_hub_signature,
    verify_hub_signature,
)
from opportunity_runner.evaluator import (
    ContextAwareEvaluator,
    EvaluationPipeline,
)
from opportunity_runner.models import (
    Candidate,
    CandidateStatus,
    FeedbackKind,
)
from opportunity_runner.personal_context_client import (
    PersonalContextProjection,
    PersonalContextRecord,
    PersonalContextSnapshot,
)
from opportunity_runner.review_queue import (
    REVIEW_SLASH_COMMANDS,
    ReviewCallbackServer,
    ReviewQueuePolicy,
    ReviewQueueService,
)
from opportunity_runner.store import OpportunityStore

FIXTURES_PATH = Path(__file__).parent / "fixtures" / "evaluation_examples.json"


def _load_fixture_snapshot(fixture_data: dict) -> PersonalContextSnapshot:
    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    ctx_data = fixture_data["context_snapshot"]
    proj = PersonalContextProjection(
        name="current_mission",
        version="1",
        generated_at=now,
        model="fixture",
        data=ctx_data["projection_current_mission"],
        source_record_ids=[r["id"] for r in ctx_data["records"]],
    )
    records = [
        PersonalContextRecord(
            id=r["id"],
            source_system=r["source_system"],
            source_channel_id="ch-1",
            source_name=r["source_name"],
            content=r["content"],
            created_at=now,
            tags=r.get("tags", []),
        )
        for r in ctx_data["records"]
    ]
    return PersonalContextSnapshot(
        fetched_at=now,
        available=True,
        records=records,
        projections={"current_mission": proj},
        provenance=proj.to_provenance() + [r.to_provenance() for r in records],
    )


def test_config_from_env_includes_discord_hub_and_review_limits() -> None:
    cfg = Config.from_env({
        "DISCORD_HUB_URL": "http://127.0.0.1:8100/",
        "DISCORD_HUB_TOKEN": "proj-secret",
        "DISCORD_REVIEW_CHANNEL_ID": "123456789",
        "DISCORD_AVATAR_URL": "https://example.com/avatar.png",
        "DISCORD_CALLBACK_URL": "http://127.0.0.1:8780/discord/callback",
        "OPPORTUNITY_RUNNER_REVIEW_MAX_PER_CYCLE": "2",
        "OPPORTUNITY_RUNNER_REVIEW_MAX_PER_DAY": "6",
        "OPPORTUNITY_RUNNER_REVIEW_MIN_SCORE": "0.6",
        "OPPORTUNITY_RUNNER_REVIEW_COOLDOWN_S": "1800",
    })
    assert cfg.discord_hub_url == "http://127.0.0.1:8100"
    assert cfg.discord_hub_token == "proj-secret"
    assert cfg.discord_review_channel_id == "123456789"
    assert cfg.discord_avatar_url == "https://example.com/avatar.png"
    assert cfg.discord_callback_url == "http://127.0.0.1:8780/discord/callback"
    assert cfg.review_max_per_cycle == 2
    assert cfg.review_max_per_day == 6
    assert cfg.review_min_score == 0.6
    assert cfg.review_cooldown_s == 1800.0


def test_offline_evaluation_fixture_set_selection_quality() -> None:
    fixture_data = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))
    snapshot = _load_fixture_snapshot(fixture_data)

    with OpportunityStore(":memory:") as store:
        pipeline = EvaluationPipeline(store, ContextAwareEvaluator(), available_adapters=("job",))
        positive_scores: list[float] = []
        negative_scores: list[float] = []
        true_positives = 0
        false_positives = 0

        for item in fixture_data["examples"]:
            cand, _ = store.create_or_get_candidate(
                Candidate(
                    observation_id=item["id"],
                    title=item["title"],
                    summary=item["summary"],
                    source_id=item["source_id"],
                    metadata={"canonical_url": item["canonical_url"]}
                    if item["canonical_url"]
                    else {},
                )
            )
            updated, evaluation = pipeline.evaluate_candidate(cand, snapshot)
            assert updated.status == CandidateStatus.EVALUATED
            assert updated.opportunity_type == item["expected_type"]
            assert evaluation.reasons

            if item["expected_label"] == "positive":
                positive_scores.append(evaluation.ranking_score)
                if evaluation.recommended_route == "human_review":
                    true_positives += 1
                # Non-job positives should surface a missing_capability note
                if updated.opportunity_type != "job":
                    assert evaluation.missing_capability is not None
                    assert updated.opportunity_type in evaluation.missing_capability.capability
                else:
                    assert evaluation.missing_capability is None
            else:
                negative_scores.append(evaluation.ranking_score)
                if evaluation.recommended_route == "human_review":
                    false_positives += 1

        # All positive examples should outrank all negative examples
        assert min(positive_scores) > max(negative_scores)
        precision = true_positives / max(1, true_positives + false_positives)
        recall = true_positives / len(positive_scores)
        assert precision == 1.0
        assert recall == 1.0

        leaderboard = pipeline.get_live_leaderboard(limit=10)
        assert len(leaderboard) == len(fixture_data["examples"])
        assert leaderboard[0].rank == 1
        top_ids = {e.candidate.observation_id for e in leaderboard[: len(positive_scores)]}
        assert all(obs_id.startswith("pos-") for obs_id in top_ids)


def test_evaluator_records_uncertainty_when_context_unavailable_and_updates_on_feedback() -> None:
    unavailable = PersonalContextSnapshot(
        fetched_at=datetime(2026, 12, 7, 12, 0, tzinfo=UTC),
        available=False,
        error="connection refused",
    )
    with OpportunityStore(":memory:") as store:
        pipeline = EvaluationPipeline(store)
        c1, _ = store.create_or_get_candidate(
            Candidate(
                observation_id="obs-1",
                title="Python Systems Engineer",
                summary="",
                source_id="src-a",
            )
        )
        c2, _ = store.create_or_get_candidate(
            Candidate(
                observation_id="obs-2",
                title="Python Automation Engineer",
                summary="Build automation tools.",
                source_id="src-a",
                metadata={"canonical_url": "https://example.com/2"},
            )
        )
        _, ev1 = pipeline.evaluate_candidate(c1, unavailable)
        assert "unavailable" in ev1.uncertainty.lower()
        assert ev1.missing_information

        _, ev2_before = pipeline.evaluate_candidate(c2, unavailable)

        # Record a human accept on c1 from the same source & type, then re-evaluate active items
        review = ReviewQueueService(store)
        review.record_human_feedback(
            kind=FeedbackKind.ACCEPT,
            candidate_ref=c1.id[:8],
            note="Strong fit",
            actor="owner",
        )
        pipeline.re_evaluate_active_candidates(unavailable)
        ev2_after = store.get_latest_evaluation(c2.id)
        assert ev2_after is not None
        assert ev2_after.ranking_score > ev2_before.ranking_score


def test_bounded_review_queue_enforces_cycle_daily_cooldown_and_score_limits() -> None:
    sent_messages: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") == "Bearer test-hub-token"
        if request.method == "POST" and request.url.path == "/messages":
            body = json.loads(request.content.decode("utf-8"))
            msg_id = f"msg-{len(sent_messages) + 1}"
            sent_messages.append({"id": msg_id, **body})
            return httpx.Response(200, json={"id": msg_id})
        return httpx.Response(404)

    fixture_data = json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))
    snapshot = _load_fixture_snapshot(fixture_data)

    with (
        OpportunityStore(":memory:") as store,
        httpx.Client(transport=httpx.MockTransport(handler), base_url="http://hub.local") as http,
        DiscordHubClient(
            base_url="http://hub.local", token="test-hub-token", http_client=http
        ) as hub,
    ):
        pipeline = EvaluationPipeline(store)
        for item in fixture_data["examples"]:
            store.create_or_get_candidate(
                Candidate(
                    observation_id=item["id"],
                    title=item["title"],
                    summary=item["summary"],
                    source_id=item["source_id"],
                    metadata={"canonical_url": item["canonical_url"]}
                    if item["canonical_url"]
                    else {},
                )
            )
        pipeline.evaluate_new_candidates(snapshot)

        transport = DiscordHubReviewTransport(hub, channel_id="chan-lab")
        service = ReviewQueueService(
            store,
            transport,
            policy=ReviewQueuePolicy(
                max_per_cycle=2,
                max_per_day=3,
                min_score=0.55,
                cooldown_s=3600.0,
            ),
        )

        t0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
        r1 = service.deliver_batch(channel_id="chan-lab", now=t0)
        assert len(r1.delivered_candidate_ids) == 2
        assert r1.remaining_daily_budget == 1
        assert len(sent_messages) == 2

        # Immediate second call blocked by cooldown
        r2 = service.deliver_batch(channel_id="chan-lab", now=t0 + timedelta(minutes=10))
        assert r2.delivered_candidate_ids == []
        assert r2.skipped_reason == "cooldown_active"

        # After cooldown, only 1 more allowed by max_per_day=3
        r3 = service.deliver_batch(channel_id="chan-lab", now=t0 + timedelta(hours=2))
        assert len(r3.delivered_candidate_ids) == 1
        assert r3.remaining_daily_budget == 0

        # Next call blocked by daily limit
        r4 = service.deliver_batch(channel_id="chan-lab", now=t0 + timedelta(hours=4))
        assert r4.delivered_candidate_ids == []
        assert r4.skipped_reason == "daily_limit_reached"
        assert len(sent_messages) == 3


def test_discord_hub_client_registration_commands_and_signature_verification() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        assert request.headers.get("Authorization") == "Bearer tok-123"
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/registrations":
            return httpx.Response(200, json={"channel_id": "chan-1"})
        if request.url.path == "/commands":
            return httpx.Response(200, json={"registered": len(REVIEW_SLASH_COMMANDS)})
        if request.url.path == "/registrations/chan-1" and request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(404)

    with (
        httpx.Client(transport=httpx.MockTransport(handler), base_url="http://hub.local") as http,
        DiscordHubClient(base_url="http://hub.local", token="tok-123", http_client=http) as hub,
    ):
        assert hub.health()["status"] == "ok"
        hub.register_channel("chan-1", "http://127.0.0.1:8780/discord/callback")
        hub.declare_commands("http://127.0.0.1:8780/discord/callback", REVIEW_SLASH_COMMANDS)
        hub.unregister_channel("chan-1")

    assert calls == [
        ("GET", "/health"),
        ("POST", "/registrations"),
        ("PUT", "/commands"),
        ("DELETE", "/registrations/chan-1"),
    ]

    now = 1_700_000_000.0
    ts = str(int(now))
    body = b'{"type":"command","command":"opp-leaderboard"}'
    sig = compute_hub_signature("tok-123", ts, body)
    assert verify_hub_signature(
        token="tok-123", timestamp=ts, signature=sig, raw_body=body, now=now
    )
    assert verify_hub_signature(
        token="tok-123", timestamp=ts, signature=f"v1={sig}", raw_body=body, now=now
    )
    assert verify_hub_signature(
        token="tok-123", timestamp=ts, signature=f"sha256={sig}", raw_body=body, now=now
    )
    assert not verify_hub_signature(
        token="tok-123", timestamp=ts, signature=sig, raw_body=body + b" ", now=now
    )
    assert not verify_hub_signature(
        token="tok-123",
        timestamp=str(int(now - 600)),
        signature=compute_hub_signature("tok-123", str(int(now - 600)), body),
        raw_body=body,
        now=now,
    )


def test_review_callback_server_captures_slash_and_reply_feedback() -> None:
    with OpportunityStore(":memory:") as store:
        pipeline = EvaluationPipeline(store)
        c1, _ = store.create_or_get_candidate(
            Candidate(
                observation_id="obs-cb-1",
                title="Python Automation Role",
                summary="Build Python tools.",
                source_id="src-1",
            )
        )
        c2, _ = store.create_or_get_candidate(
            Candidate(
                observation_id="obs-cb-2",
                title="Open-Source Research Grant",
                summary="Funding for developer tools.",
                source_id="src-2",
            )
        )
        pipeline.evaluate_new_candidates(None)
        store.record_review_delivery(
            candidate_id=c1.id,
            channel_id="chan-lab",
            message_id="msg-review-1",
        )
        store.transition_candidate_status(c1.id, CandidateStatus.QUEUED)

        service = ReviewQueueService(store)
        token = "callback-secret"
        server = ReviewCallbackServer(service, hub_token=token, host="127.0.0.1", port=0)
        host, port = server.start()
        base = f"http://{host}:{port}"

        try:
            with httpx.Client(base_url=base, timeout=5.0) as client:
                # 1. Health check
                health = client.get("/health")
                assert health.status_code == 200
                assert health.json()["status"] == "ok"

                # 2. Unsigned request rejected
                bad = client.post("/discord/callback", content=b"{}")
                assert bad.status_code == 401

                def post_signed(payload: dict) -> httpx.Response:
                    raw = json.dumps(payload).encode("utf-8")
                    ts = str(int(time.time()))
                    sig = compute_hub_signature(token, ts, raw)
                    return client.post(
                        "/discord/callback",
                        content=raw,
                        headers={
                            "Content-Type": "application/json",
                            "X-Discord-Hub-Timestamp": ts,
                            "X-Discord-Hub-Signature": sig,
                        },
                    )

                # 3. Reply to review message -> accept
                r_reply = post_signed({
                    "type": "message",
                    "text": "accept looks great",
                    "reply_to_message_id": "msg-review-1",
                    "author": {"id": "u-1", "name": "owner"},
                })
                assert r_reply.status_code == 200
                assert r_reply.json()["status"] == "recorded"
                assert store.get_candidate(c1.id).status == CandidateStatus.ACCEPTED
                fb_c1 = store.list_feedback(c1.id)
                assert len(fb_c1) == 1
                assert fb_c1[0].kind == FeedbackKind.ACCEPT
                assert fb_c1[0].note == "looks great"

                # 4. Slash command /opp-review correction
                r_corr = post_signed({
                    "type": "command",
                    "command": "opp-review",
                    "options": {
                        "action": "correction",
                        "candidate_id": c2.id[:8],
                        "opportunity_type": "fellowship",
                        "note": "Actually a fellowship",
                    },
                    "user": {"id": "u-1"},
                })
                assert r_corr.status_code == 200
                assert "Recorded `correction`" in r_corr.json()["text"]
                assert store.get_candidate(c2.id).opportunity_type == "fellowship"

                # 5. Slash command /opp-leaderboard
                r_lb = post_signed({
                    "type": "command",
                    "command": "opp-leaderboard",
                    "options": {"limit": 5},
                    "user": {"id": "u-1"},
                })
                assert r_lb.status_code == 200
                assert "Live Leaderboard" in r_lb.json()["text"]
        finally:
            server.stop()
