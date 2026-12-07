"""Offline unit tests for ObserverClient, PersonalContextClient, and IntakeService."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from automation_harness import Harness, HarnessConfig

from opportunity_runner import (
    DEFAULT_OBSERVER_CURSOR_KEY,
    CandidateStatus,
    Config,
    IntakeService,
    ObserverClient,
    OpportunityStore,
    PersonalContextClient,
    wire_intake_job,
)


def _sample_observation(seq: int, obs_id: str, title: str) -> dict[str, Any]:
    return {
        "seq": seq,
        "id": obs_id,
        "source_type": "career_page",
        "source_id": "acme",
        "external_id": str(100 + seq),
        "canonical_url": f"https://example.test/acme/{seq}",
        "observed_at": "2026-12-07T10:00:00+00:00",
        "published_at": "2026-12-06T18:30:00+00:00",
        "title": title,
        "raw_content": json.dumps({"title": title}),
        "content_hash": f"hash_{seq}",
        "provenance": {"adapter": "greenhouse", "board_token": "acme"},
    }


def _make_fake_observer(
    observations: list[dict[str, Any]],
    *,
    fail_with: Exception | int | None = None,
) -> ObserverClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(fail_with, Exception):
            raise fail_with
        if isinstance(fail_with, int):
            return httpx.Response(fail_with, text="upstream error")

        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "healthy": True})

        if request.url.path == "/v1/observations":
            after_seq = int(request.url.params.get("after_seq", "0"))
            limit = int(request.url.params.get("limit", "50"))
            matching = [o for o in observations if o["seq"] > after_seq]
            page_items = matching[:limit]
            has_more = len(matching) > limit
            next_cursor = page_items[-1]["seq"] if page_items else after_seq
            return httpx.Response(
                200,
                json={
                    "items": page_items,
                    "next_cursor": next_cursor,
                    "has_more": has_more,
                },
            )

        if request.url.path.startswith("/v1/observations/"):
            obs_id = request.url.path.rsplit("/", 1)[-1]
            for obs in observations:
                if obs["id"] == obs_id:
                    return httpx.Response(200, json=obs)
            return httpx.Response(404, json={"detail": "not found"})

        return httpx.Response(404)

    http_client = httpx.Client(
        base_url="http://observer.test",
        transport=httpx.MockTransport(handler),
    )
    return ObserverClient(base_url="http://observer.test", http_client=http_client)


def _make_fake_personal_context(
    *,
    records: list[dict[str, Any]] | None = None,
    projections: dict[str, dict[str, Any]] | None = None,
    expected_token: str | None = "secret-token",
    fail_with: Exception | int | None = None,
) -> tuple[PersonalContextClient, list[httpx.Request]]:
    seen_requests: list[httpx.Request] = []
    records_list = records if records is not None else []
    projections_map = projections if projections is not None else {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if isinstance(fail_with, Exception):
            raise fail_with
        if isinstance(fail_with, int):
            return httpx.Response(fail_with, text="context unavailable")

        if request.url.path == "/health":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "last_sync_at": "2026-12-07T10:00:00Z",
                    "record_count": len(records_list),
                },
            )

        if expected_token is not None:
            auth = request.headers.get("Authorization")
            if auth != f"Bearer {expected_token}":
                return httpx.Response(401, json={"detail": "unauthorized"})

        if request.url.path == "/records":
            return httpx.Response(200, json={"items": records_list, "next_cursor": None})

        if request.url.path == "/search":
            hits = [{"score": 0.91, "record": r} for r in records_list]
            return httpx.Response(200, json={"hits": hits})

        if request.url.path.startswith("/projections/"):
            name = request.url.path.rsplit("/", 1)[-1]
            if name in projections_map:
                return httpx.Response(200, json=projections_map[name])
            return httpx.Response(404, json={"detail": "projection not found"})

        return httpx.Response(404)

    http_client = httpx.Client(
        base_url="http://personal-context.test",
        transport=httpx.MockTransport(handler),
    )
    client = PersonalContextClient(
        base_url="http://personal-context.test",
        token=expected_token,
        http_client=http_client,
    )
    return client, seen_requests


def test_config_from_env_includes_upstream_settings() -> None:
    cfg = Config.from_env(
        {
            "OBSERVER_API_URL": "http://10.0.0.2:8765/",
            "OBSERVER_SOURCE_TYPE": "career_page",
            "OBSERVER_POLL_LIMIT": "25",
            "PERSONAL_CONTEXT_API_URL": "http://10.0.0.3:8770/",
            "PERSONAL_CONTEXT_TOKEN": "tok_123",
            "OPPORTUNITY_RUNNER_INTAKE_INTERVAL_S": "120",
        }
    )
    assert cfg.observer_api_url == "http://10.0.0.2:8765"
    assert cfg.observer_source_type == "career_page"
    assert cfg.observer_poll_limit == 25
    assert cfg.personal_context_api_url == "http://10.0.0.3:8770"
    assert cfg.personal_context_token == "tok_123"
    assert cfg.intake_interval_s == 120.0


def test_observer_intake_advances_persisted_cursor_across_pages_and_reopen(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runner.db"
    observations = [
        _sample_observation(1, "obs_1", "Backend Engineer"),
        _sample_observation(2, "obs_2", "ML Engineer"),
        _sample_observation(3, "obs_3", "Research Collaboration"),
    ]
    observer = _make_fake_observer(observations)

    with OpportunityStore(db_path) as store:
        intake = IntakeService(store, observer, page_limit=2)
        result = intake.run_once()
        assert result.observer_available is True
        assert result.fetched == 3
        assert result.created == 3
        assert result.existing == 0
        assert result.start_cursor == 0
        assert result.end_cursor == 3

    # Reopen store from disk and verify cursor + candidates persisted.
    with OpportunityStore(db_path) as reopened:
        assert reopened.get_int_cursor(DEFAULT_OBSERVER_CURSOR_KEY) == 3
        candidates = reopened.list_candidates()
        assert len(candidates) == 3
        assert {c.observation_id for c in candidates} == {"obs_1", "obs_2", "obs_3"}

        # Polling again with no new observations is a clean no-op.
        intake2 = IntakeService(reopened, observer, page_limit=2)
        result2 = intake2.run_once()
        assert result2.fetched == 0
        assert result2.created == 0
        assert result2.end_cursor == 3


def test_observer_intake_is_replay_safe_without_duplicates_or_state_clobber() -> None:
    observations = [
        _sample_observation(1, "obs_1", "Backend Engineer"),
        _sample_observation(2, "obs_2", "Systems Engineer"),
    ]
    observer = _make_fake_observer(observations)

    with OpportunityStore(":memory:") as store:
        intake = IntakeService(store, observer)
        first = intake.run_once()
        assert first.created == 2
        assert first.end_cursor == 2

        # Advance candidate 1's status to verify replay does not overwrite state.
        cand = store.get_candidate_by_observation_id("obs_1")
        assert cand is not None
        store.transition_candidate_status(cand.id, CandidateStatus.EVALUATED)

        # Rewind cursor to 0 and replay all observations.
        store.set_int_cursor(DEFAULT_OBSERVER_CURSOR_KEY, 0)
        replay = intake.run_once()
        assert replay.fetched == 2
        assert replay.created == 0
        assert replay.existing == 2
        assert replay.end_cursor == 2

        assert len(store.list_candidates()) == 2
        reloaded = store.get_candidate_by_observation_id("obs_1")
        assert reloaded is not None
        assert reloaded.status == CandidateStatus.EVALUATED


def test_observer_unavailable_degrades_gracefully_and_preserves_cursor() -> None:
    observations = [_sample_observation(1, "obs_1", "Role A")]
    healthy_observer = _make_fake_observer(observations)
    down_observer = _make_fake_observer(
        observations,
        fail_with=httpx.ConnectError("connection refused"),
    )

    with OpportunityStore(":memory:") as store:
        first = IntakeService(store, healthy_observer).run_once()
        assert first.end_cursor == 1

        # Observer goes down: intake does not crash and cursor stays at 1.
        degraded = IntakeService(store, down_observer).run_once()
        assert degraded.observer_available is False
        assert degraded.observer_error is not None
        assert degraded.start_cursor == 1
        assert degraded.end_cursor == 1
        assert store.get_int_cursor(DEFAULT_OBSERVER_CURSOR_KEY) == 1


def test_personal_context_client_preserves_provenance_timestamps_and_uncertainty() -> None:
    records = [
        {
            "id": "discord:111:222",
            "source_system": "discord-hub",
            "source_channel_id": "111",
            "source_name": "mission",
            "content": "Focus on high-leverage backend and AI infrastructure work.",
            "created_at": "2026-12-01T12:00:00Z",
            "edited_at": "2026-12-02T15:30:00Z",
            "deleted": False,
            "tags": ["direction"],
            "attachments": [],
        }
    ]
    projections = {
        "current_mission": {
            "name": "current_mission",
            "version": "1",
            "generated_at": "2026-12-07T09:00:00Z",
            "model": "test-model",
            "data": {"focus": "distributed systems"},
            "source_record_ids": ["discord:111:222"],
        }
    }
    client, requests = _make_fake_personal_context(
        records=records,
        projections=projections,
        expected_token="secret-token",
    )

    health = client.health()
    assert health["status"] == "ok"
    # Health endpoint must not send bearer auth per contract.
    assert "Authorization" not in requests[0].headers

    snapshot = client.fetch_snapshot(
        projection_names=("current_mission", "missing_projection"),
        record_sources=("mission",),
    )
    assert snapshot.available is True
    assert snapshot.error is None
    assert "current_mission" in snapshot.projections
    assert len(snapshot.records) == 1
    assert len(snapshot.provenance) == 2
    assert any(p.claim_id == "discord:111:222" for p in snapshot.provenance)
    assert any("missing_projection" in note for note in snapshot.uncertainty)

    hits = client.search("backend", sources=("mission",))
    assert len(hits) == 1
    assert hits[0].score == 0.91
    assert hits[0].record.id == "discord:111:222"


def test_personal_context_unavailable_does_not_block_observer_intake() -> None:
    observer = _make_fake_observer([_sample_observation(1, "obs_1", "Role A")])
    down_context, _ = _make_fake_personal_context(fail_with=503)

    with OpportunityStore(":memory:") as store:
        result = IntakeService(store, observer, down_context).run_once()
        assert result.observer_available is True
        assert result.created == 1
        assert result.end_cursor == 1
        assert result.context_snapshot is not None
        assert result.context_snapshot.available is False
        assert result.context_snapshot.error is not None
        assert len(result.context_snapshot.uncertainty) == 1


def test_wire_intake_job_registers_with_automation_harness(tmp_path: Path) -> None:
    observer = _make_fake_observer([_sample_observation(1, "obs_1", "Role A")])
    context_client, _ = _make_fake_personal_context(
        records=[],
        projections={},
        expected_token="secret-token",
    )
    harness = Harness(
        HarnessConfig(data_dir=tmp_path / "harness"),
        name="opportunity-runner-test",
    )

    with OpportunityStore(tmp_path / "runner.db") as store:
        intake = IntakeService(store, observer, context_client)
        wire_intake_job(harness, intake, every_s=60.0, run_immediately=False)

        assert "observer_intake" in harness._jobs
        status_before = harness.status()
        assert status_before["health_checks"]["intake_upstreams"] is True

        # Invoke the registered job directly to verify state persistence.
        from automation_harness import JobContext

        ctx = JobContext(harness=harness, job_name="observer_intake", run_id="test-run")
        harness._jobs["observer_intake"].fn(ctx)

        assert ctx.get_state("last_cursor") == 1
        assert ctx.get_state("last_created") == 1
        assert ctx.get_state("last_observer_available") is True
        assert ctx.get_state("last_context_available") is True
        assert harness.status()["health_checks"]["intake_upstreams"] is True
