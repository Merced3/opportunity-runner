"""Offline tests for Session 05: ExecutionAdapter, approval gating, and VPS runtime."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from opportunity_runner.approval import ExecutionApprovalBoundary
from opportunity_runner.config import Config
from opportunity_runner.discord_hub import DiscordHubClient, compute_hub_signature
from opportunity_runner.execution import (
    AdapterValidationError,
    ExecutionCoordinator,
    ExecutionDisabledError,
    RiskLevel,
    WebhookSubmissionAdapter,
)
from opportunity_runner.models import (
    ActionRecord,
    ActionStatus,
    Candidate,
    CandidateStatus,
    InvalidStateTransitionError,
)
from opportunity_runner.observer_client import ObserverClient
from opportunity_runner.personal_context_client import PersonalContextClient
from opportunity_runner.review_queue import ReviewCallbackServer, ReviewQueueService
from opportunity_runner.runtime import OpportunityRunnerRuntime
from opportunity_runner.store import OpportunityStore


def _make_approved_action(
    store: OpportunityStore,
    boundary: ExecutionApprovalBoundary,
    *,
    target_url: str = "https://submissions.example.test/apply",
    approve: bool = True,
) -> ActionRecord:
    candidate = Candidate(
        observation_id="obs-exec-1",
        source_id="src-1",
        opportunity_type="job",
        title="Backend Engineer",
        summary="Build reliable Python services.",
        status=CandidateStatus.ACCEPTED,
    )
    store.create_or_get_candidate(candidate)

    action = ActionRecord(
        candidate_id=candidate.id,
        adapter_name=WebhookSubmissionAdapter.ADAPTER_NAME,
        action_type="submit_application",
        payload={
            "privacy_check": {"passed": True, "excluded_record_ids": []},
            "would_submit_summary": f"Submit application to {target_url}",
            "submission_payload": {
                "target_url": target_url,
                "candidate_title": "Backend Engineer",
                "note": "Excited to apply.",
            },
        },
    )
    store.create_action(action)
    action = boundary.submit_for_approval(action.id, actor="system")
    if approve:
        action = boundary.approve(action.id, actor="cedgo", note="Reviewed and approved")
    return action


def test_config_execution_defaults_off_and_env_overrides() -> None:
    cfg = Config.from_env({})
    assert cfg.autonomous_execution is False
    assert cfg.execution_enabled is False
    assert cfg.resolved_artifacts_dir == Path("data/artifacts")

    custom = Config.from_env(
        {
            "OPPORTUNITY_RUNNER_DATA_DIR": "/var/lib/opp-runner",
            "OPPORTUNITY_RUNNER_ARTIFACTS_DIR": "/var/lib/opp-runner/drafts",
            "OPPORTUNITY_RUNNER_EXECUTION_ENABLED": "true",
            "OPPORTUNITY_RUNNER_AUTONOMOUS_EXECUTION": "false",
            "OPPORTUNITY_RUNNER_EXECUTION_WEBHOOK_TIMEOUT_S": "20",
        }
    )
    assert custom.data_dir == Path("/var/lib/opp-runner")
    assert custom.resolved_artifacts_dir == Path("/var/lib/opp-runner/drafts")
    assert custom.execution_enabled is True
    assert custom.autonomous_execution is False
    assert custom.execution_webhook_timeout_s == 20.0


def test_webhook_adapter_descriptor_and_outcome_mapping(tmp_path: Path) -> None:
    store = OpportunityStore(tmp_path / "runner.db")
    boundary = ExecutionApprovalBoundary(store)
    action = _make_approved_action(store, boundary)

    # 1. 2xx -> SUCCEEDED with external_ref
    def _ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Opportunity-Runner-Action-Id"] == action.id
        return httpx.Response(201, json={"reference_id": "ext-ref-123"})

    adapter_ok = WebhookSubmissionAdapter(
        http_client=httpx.Client(transport=httpx.MockTransport(_ok_handler))
    )
    assert adapter_ok.descriptor.risk_level == RiskLevel.MEDIUM
    assert adapter_ok.descriptor.compensation.reversible is False
    assert adapter_ok.descriptor.external_dependency == "httpx"

    res_ok = adapter_ok.execute(action)
    assert res_ok.outcome == ActionStatus.SUCCEEDED
    assert res_ok.external_ref == "ext-ref-123"

    # 2. 4xx -> FAILED
    adapter_4xx = WebhookSubmissionAdapter(
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(422, text="invalid payload"))
        )
    )
    res_4xx = adapter_4xx.execute(action)
    assert res_4xx.outcome == ActionStatus.FAILED

    # 3. 5xx -> UNKNOWN_OUTCOME
    adapter_5xx = WebhookSubmissionAdapter(
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(503, text="upstream timeout"))
        )
    )
    res_5xx = adapter_5xx.execute(action)
    assert res_5xx.outcome == ActionStatus.UNKNOWN_OUTCOME

    # 4. Timeout -> UNKNOWN_OUTCOME
    def _timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    adapter_timeout = WebhookSubmissionAdapter(
        http_client=httpx.Client(transport=httpx.MockTransport(_timeout_handler))
    )
    res_timeout = adapter_timeout.execute(action)
    assert res_timeout.outcome == ActionStatus.UNKNOWN_OUTCOME

    # 5. Missing target_url -> AdapterValidationError
    bad_action = ActionRecord(
        candidate_id=action.candidate_id,
        adapter_name=WebhookSubmissionAdapter.ADAPTER_NAME,
        action_type="submit_application",
        payload={"submission_payload": {"note": "no url"}},
    )
    with pytest.raises(AdapterValidationError):
        adapter_ok.validate_payload(bad_action)

    store.close()


def test_execution_coordinator_enforces_disabled_default_and_approval_gate(tmp_path: Path) -> None:
    store = OpportunityStore(tmp_path / "runner.db")
    boundary = ExecutionApprovalBoundary(store)
    approved = _make_approved_action(store, boundary, approve=True)

    called = {"count": 0}

    def _handler(_request: httpx.Request) -> httpx.Response:
        called["count"] += 1
        return httpx.Response(200, json={"id": "sub-999"})

    adapter = WebhookSubmissionAdapter(
        http_client=httpx.Client(transport=httpx.MockTransport(_handler))
    )

    # Default execution_enabled=False blocks live execution, allows dry_run
    disabled_coord = ExecutionCoordinator(boundary)
    disabled_coord.register_adapter(adapter)

    _, dry_res = disabled_coord.execute_action(approved.id, dry_run=True)
    assert dry_res.outcome == ActionStatus.SUCCEEDED
    assert called["count"] == 0

    with pytest.raises(ExecutionDisabledError):
        disabled_coord.execute_action(approved.id)
    assert called["count"] == 0

    # Enabled coordinator still blocks unapproved actions
    unapproved = ActionRecord(
        candidate_id=approved.candidate_id,
        adapter_name=WebhookSubmissionAdapter.ADAPTER_NAME,
        action_type="submit_application",
        payload=approved.payload,
    )
    store.create_action(unapproved)
    boundary.submit_for_approval(unapproved.id)

    enabled_coord = ExecutionCoordinator(boundary, execution_enabled=True)
    enabled_coord.register_adapter(adapter)

    with pytest.raises(InvalidStateTransitionError):
        enabled_coord.execute_action(unapproved.id)
    assert called["count"] == 0

    # Approved action executes cleanly and records durable receipts
    final_action, result = enabled_coord.execute_action(approved.id)
    assert called["count"] == 1
    assert final_action.status == ActionStatus.SUCCEEDED
    assert result.external_ref == "sub-999"
    events = [r.event for r in final_action.receipts]
    assert "human_approved" in events
    assert "execution_started" in events
    assert "execution_succeeded" in events

    store.close()


def test_discord_callback_approves_and_rejects_actions(tmp_path: Path) -> None:
    store = OpportunityStore(tmp_path / "runner.db")
    boundary = ExecutionApprovalBoundary(store)
    action_to_approve = _make_approved_action(store, boundary, approve=False)

    action_to_reject = ActionRecord(
        candidate_id=action_to_approve.candidate_id,
        adapter_name=WebhookSubmissionAdapter.ADAPTER_NAME,
        action_type="submit_application",
        payload=action_to_approve.payload,
    )
    store.create_action(action_to_reject)
    boundary.submit_for_approval(action_to_reject.id)

    review_service = ReviewQueueService(store, approval_boundary=boundary)
    hub_token = "test-hub-secret"
    server = ReviewCallbackServer(review_service, hub_token=hub_token, host="127.0.0.1", port=0)
    host, port = server.start()

    try:
        base_url = f"http://{host}:{port}"

        def _post_signed(payload: dict[str, Any]) -> httpx.Response:
            raw = json.dumps(payload).encode("utf-8")
            ts = str(int(time.time()))
            sig = compute_hub_signature(hub_token, ts, raw)
            return httpx.post(
                f"{base_url}/discord/callback",
                content=raw,
                headers={
                    "Content-Type": "application/json",
                    "X-Discord-Hub-Timestamp": ts,
                    "X-Discord-Hub-Signature": f"sha256={sig}",
                },
            )

        # 1. Health endpoint
        health = httpx.get(f"{base_url}/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        # 2. Slash command /opp-approve
        resp1 = _post_signed(
            {
                "type": "command",
                "command": "opp-approve",
                "user": {"id": "user-cedgo", "name": "cedgo"},
                "options": [
                    {"name": "decision", "value": "approve"},
                    {"name": "action_id", "value": action_to_approve.id},
                    {"name": "note", "value": "Ship it"},
                ],
            }
        )
        assert resp1.status_code == 200
        updated_approved = store.get_action(action_to_approve.id)
        assert updated_approved is not None
        assert updated_approved.status == ActionStatus.APPROVED
        assert updated_approved.approval_actor == "user-cedgo"

        # 3. Text command !reject-action
        resp2 = _post_signed(
            {
                "type": "message",
                "author": {"id": "user-cedgo", "name": "cedgo"},
                "text": f"!reject-action {action_to_reject.id} Not the right timing",
            }
        )
        assert resp2.status_code == 200
        updated_rejected = store.get_action(action_to_reject.id)
        assert updated_rejected is not None
        assert updated_rejected.status == ActionStatus.REJECTED
    finally:
        server.stop()
        store.close()


def test_runtime_run_once_offline_with_fake_boundaries(tmp_path: Path) -> None:
    cfg = Config.from_env({"OPPORTUNITY_RUNNER_DATA_DIR": str(tmp_path / "data")})

    observer = ObserverClient(
        base_url="http://observer.test",
        http_client=httpx.Client(
            base_url="http://observer.test",
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(
                    200,
                    json={
                        "items": [
                            {
                                "seq": 1,
                                "id": "obs-rt-1",
                                "source_id": "careers",
                                "source_type": "career_page",
                                "title": "Staff Python Engineer",
                                "summary": "Distributed systems & automation",
                                "canonical_url": "https://example.test/jobs/1",
                                "observed_at": "2026-12-07T12:00:00Z",
                            }
                        ],
                        "next_seq": 1,
                        "has_more": False,
                    },
                )
            ),
        ),
    )
    personal_context = PersonalContextClient(
        base_url="http://pc.test",
        http_client=httpx.Client(
            base_url="http://pc.test",
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"records": []})),
        ),
    )
    discord_hub = DiscordHubClient(
        base_url="http://hub.test",
        http_client=httpx.Client(
            base_url="http://hub.test",
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"status": "ok"})),
        ),
    )

    runtime = OpportunityRunnerRuntime(
        cfg,
        observer_client=observer,
        personal_context_client=personal_context,
        discord_hub_client=discord_hub,
    )
    try:
        summary = runtime.run_once()
        assert summary["intake_ingested"] == 1
        assert summary["evaluated"] == 1
        assert summary["autonomous_execution"] is False
        assert summary["execution_enabled"] is False
    finally:
        runtime.close()
