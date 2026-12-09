"""VPS-portable always-on runtime for opportunity-runner.

Wires automation-harness, OpportunityStore, Observer intake, Personal Context
evaluation, Discord Hub review/callback server, and approval-gated execution
adapters with zero hardcoded machine-specific paths.
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from typing import Any

from automation_harness import Harness, HarnessConfig

from opportunity_runner.approval import ExecutionApprovalBoundary
from opportunity_runner.config import Config
from opportunity_runner.discord_hub import (
    DiscordHubClient,
    DiscordHubError,
    DiscordHubReviewTransport,
)
from opportunity_runner.evaluator import EvaluationPipeline
from opportunity_runner.execution import ExecutionCoordinator, WebhookSubmissionAdapter
from opportunity_runner.intake import IntakeService, wire_intake_job
from opportunity_runner.llm_evaluator import (
    LLMAssistedEvaluator,
    LLMClient,
    OpenAICompatibleLLMClient,
)
from opportunity_runner.material_prep import MaterialPreparer
from opportunity_runner.models import Candidate
from opportunity_runner.observer_client import ObserverClient
from opportunity_runner.personal_context_client import PersonalContextClient
from opportunity_runner.review_queue import (
    REVIEW_SLASH_COMMANDS,
    ReviewCallbackServer,
    ReviewQueuePolicy,
    ReviewQueueService,
)
from opportunity_runner.store import OpportunityStore

logger = logging.getLogger(__name__)


class OpportunityRunnerRuntime:
    """Assembles and runs opportunity-runner services for local or VPS operation."""

    def __init__(
        self,
        config: Config,
        *,
        observer_client: ObserverClient | None = None,
        personal_context_client: PersonalContextClient | None = None,
        discord_hub_client: DiscordHubClient | None = None,
        llm_client: LLMClient | None = None,
    ) -> None:
        self.config = config
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        self.config.resolved_artifacts_dir.mkdir(parents=True, exist_ok=True)

        self.store = OpportunityStore(self.config.db_path)
        self.observer_client = observer_client or ObserverClient(
            base_url=self.config.observer_api_url,
            timeout_s=self.config.http_timeout_s,
        )
        self.personal_context_client = personal_context_client or PersonalContextClient(
            base_url=self.config.personal_context_api_url,
            token=self.config.personal_context_token,
            timeout_s=self.config.http_timeout_s,
        )
        self._owned_llm_client: OpenAICompatibleLLMClient | None = None
        if llm_client is not None:
            self.llm_client: LLMClient | None = llm_client
        elif self.config.llm_api_key:
            self._owned_llm_client = OpenAICompatibleLLMClient(
                api_key=self.config.llm_api_key,
                model=self.config.llm_model,
                base_url=self.config.llm_api_url,
                timeout_s=self.config.llm_timeout_s,
            )
            self.llm_client = self._owned_llm_client
        else:
            self.llm_client = None

        self.intake_service = IntakeService(
            store=self.store,
            observer_client=self.observer_client,
            personal_context_client=self.personal_context_client,
            source_type=self.config.observer_source_type,
            source_id=self.config.observer_source_id,
            page_limit=self.config.observer_poll_limit,
        )
        self.evaluator = LLMAssistedEvaluator(
            llm_client=self.llm_client,
            hard_constraints=self.config.hard_constraints,
            human_review_threshold=self.config.review_min_score,
        )
        self.evaluation_pipeline = EvaluationPipeline(
            self.store,
            evaluator=self.evaluator,
        )
        self.approval_boundary = ExecutionApprovalBoundary(self.store)
        self.execution_coordinator = ExecutionCoordinator(
            self.approval_boundary,
            execution_enabled=self.config.execution_enabled,
            autonomous_execution=self.config.autonomous_execution,
        )
        self.webhook_adapter = WebhookSubmissionAdapter(
            timeout_s=self.config.execution_webhook_timeout_s,
        )
        self.execution_coordinator.register_adapter(self.webhook_adapter)

        self.discord_hub_client = discord_hub_client or DiscordHubClient(
            base_url=self.config.discord_hub_url,
            token=self.config.discord_hub_token,
            timeout_s=self.config.http_timeout_s,
        )
        self.transport = (
            DiscordHubReviewTransport(
                self.discord_hub_client,
                self.config.discord_review_channel_id,
            )
            if self.config.discord_review_channel_id
            else None
        )
        self.material_preparer = MaterialPreparer(
            self.store,
            artifacts_dir=self.config.resolved_artifacts_dir,
            llm_client=self.llm_client,
        )
        self.review_service = ReviewQueueService(
            store=self.store,
            transport=self.transport,
            policy=ReviewQueuePolicy(
                max_per_cycle=self.config.review_max_per_cycle,
                max_per_day=self.config.review_max_per_day,
                min_score=self.config.review_min_score,
                cooldown_s=self.config.review_cooldown_s,
            ),
            approval_boundary=self.approval_boundary,
            on_accept=self._prepare_materials_on_accept,
        )
        self.callback_server: ReviewCallbackServer | None = (
            ReviewCallbackServer(
                self.review_service,
                hub_token=self.config.discord_hub_token,
                host=self.config.discord_callback_host,
                port=self.config.discord_callback_port,
            )
            if self.config.discord_hub_token
            else None
        )
        self.harness = Harness(
            HarnessConfig(
                data_dir=self.config.data_dir / "harness",
            ),
            name="opportunity-runner",
        )
        wire_intake_job(
            self.harness,
            self.intake_service,
            every_s=self.config.intake_interval_s,
            run_immediately=True,
        )

    def register_discord_hub(self) -> None:
        """Register channel and slash commands with discord-hub when configured."""
        if not self.config.discord_hub_token or not self.config.discord_callback_url:
            return
        try:
            if self.config.discord_review_channel_id:
                self.discord_hub_client.register_channel(
                    self.config.discord_review_channel_id,
                    self.config.discord_callback_url,
                    avatar_url=self.config.discord_avatar_url,
                )
            self.discord_hub_client.declare_commands(
                self.config.discord_callback_url,
                REVIEW_SLASH_COMMANDS,
            )
        except DiscordHubError as exc:
            logger.warning("discord-hub registration skipped/failed: %s", exc)

    def _prepare_materials_on_accept(self, candidate: Candidate) -> str | None:
        """Prepare tailored draft materials and post a summary when a candidate is accepted."""
        snapshot = self.personal_context_client.fetch_snapshot(
            projection_names=("current_mission",),
        )
        material, action = self.material_preparer.prepare_for_candidate(
            candidate.id,
            snapshot,
            submit_for_approval=True,
            transport=self.transport,
        )
        logger.info(
            "Prepared draft materials for accepted candidate %s (action=%s, artifact=%s)",
            candidate.id[:8],
            action.id[:8],
            material.artifact_path,
        )
        return action.id

    def run_once(self) -> dict[str, Any]:
        """Run one bounded intake -> evaluate -> review delivery cycle."""
        intake_result = self.intake_service.run_once()
        evaluated_pairs = self.evaluation_pipeline.evaluate_new_candidates(
            intake_result.context_snapshot,
            limit=50,
        )
        evaluated_count = len(evaluated_pairs)

        review_delivered = 0
        if self.config.discord_review_channel_id:
            delivery = self.review_service.deliver_batch(
                channel_id=self.config.discord_review_channel_id,
            )
            review_delivered = len(delivery.delivered_candidate_ids)
        return {
            "intake_ingested": intake_result.created,
            "intake_error": intake_result.observer_error,
            "evaluated": evaluated_count,
            "review_delivered": review_delivered,
            "autonomous_execution": self.config.autonomous_execution,
            "execution_enabled": self.config.execution_enabled,
        }

    def close(self) -> None:
        if self.callback_server is not None:
            self.callback_server.stop()
        if self._owned_llm_client is not None:
            self._owned_llm_client.close()
        self.webhook_adapter.close()
        self.discord_hub_client.close()
        self.observer_client.close()
        self.personal_context_client.close()
        self.store.close()

    def run_forever(self) -> None:
        """Start callback server and run periodic intake/eval/review loop until signalled."""
        stop_requested = False

        def _handle_signal(signum: int, _frame: Any) -> None:
            nonlocal stop_requested
            logger.info("Received signal %s; shutting down opportunity-runner.", signum)
            stop_requested = True

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

        if self.callback_server is not None:
            host, port = self.callback_server.start()
            logger.info("Callback server listening on http://%s:%s", host, port)
            self.register_discord_hub()

        try:
            while not stop_requested:
                summary = self.run_once()
                logger.info("Cycle complete: %s", summary)
                deadline = time.monotonic() + self.config.intake_interval_s
                while not stop_requested and time.monotonic() < deadline:
                    time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
        finally:
            self.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Opportunity Runner VPS/local runtime")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single intake/evaluation/review cycle and exit.",
    )
    args = parser.parse_args(argv)

    config = Config.from_env()
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    runtime = OpportunityRunnerRuntime(config)
    if args.once:
        try:
            summary = runtime.run_once()
            logger.info("Single cycle complete: %s", summary)
        finally:
            runtime.close()
        return 0

    runtime.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
