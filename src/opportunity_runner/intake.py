"""Cursor-based Observer intake loop and automation-harness scheduling."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from automation_harness import Harness, JobContext

from opportunity_runner.models import Candidate
from opportunity_runner.observer_client import (
    ObserverClient,
    ObserverObservation,
    ObserverUnavailableError,
)
from opportunity_runner.personal_context_client import (
    PersonalContextClient,
    PersonalContextSnapshot,
)
from opportunity_runner.store import OpportunityStore

logger = logging.getLogger(__name__)

DEFAULT_OBSERVER_CURSOR_KEY = "observer.after_seq"


@dataclass(frozen=True)
class IntakeResult:
    """Summary of a single intake polling cycle."""

    fetched: int
    created: int
    existing: int
    start_cursor: int
    end_cursor: int
    observer_available: bool = True
    observer_error: str | None = None
    context_snapshot: PersonalContextSnapshot | None = None


def observation_to_candidate(obs: ObserverObservation) -> Candidate:
    """Map a neutral Observer observation into an opportunity-neutral Candidate."""
    metadata: dict[str, Any] = {
        "observer_seq": obs.seq,
        "source_type": obs.source_type,
        "external_id": obs.external_id,
        "canonical_url": obs.canonical_url,
        "observed_at": obs.observed_at.isoformat(),
        "published_at": obs.published_at.isoformat() if obs.published_at else None,
        "content_hash": obs.content_hash,
        "provenance": dict(obs.provenance),
    }
    if obs.location is not None:
        metadata["location"] = dict(obs.location)
    return Candidate(
        observation_id=obs.id,
        opportunity_type="unknown",
        title=obs.title,
        summary=(obs.summary or "").strip(),
        source_id=obs.source_id,
        metadata=metadata,
    )


class IntakeService:
    """Polls Observer with a persisted cursor and creates Candidates idempotently."""

    def __init__(
        self,
        store: OpportunityStore,
        observer_client: ObserverClient,
        personal_context_client: PersonalContextClient | None = None,
        *,
        cursor_key: str = DEFAULT_OBSERVER_CURSOR_KEY,
        source_type: str | None = None,
        source_id: str | None = None,
        page_limit: int = 100,
        projection_names: Sequence[str] = ("current_mission",),
        record_sources: Sequence[str] | None = None,
    ) -> None:
        self.store = store
        self.observer_client = observer_client
        self.personal_context_client = personal_context_client
        self.cursor_key = cursor_key
        self.source_type = source_type
        self.source_id = source_id
        self.page_limit = page_limit
        self.projection_names = tuple(projection_names)
        self.record_sources = tuple(record_sources) if record_sources is not None else None

    def get_cursor(self) -> int:
        """Return the current persisted Observer sequence cursor."""
        return self.store.get_int_cursor(self.cursor_key, default=0)

    def run_once(self, *, max_pages: int | None = None) -> IntakeResult:
        """Run one full cursor-based intake pass and optional context refresh."""
        start_cursor = self.get_cursor()
        cursor = start_cursor
        fetched = 0
        created = 0
        existing = 0
        observer_available = True
        observer_error: str | None = None
        pages = 0

        try:
            while True:
                if max_pages is not None and pages >= max_pages:
                    break
                page = self.observer_client.fetch_observations(
                    after_seq=cursor,
                    source_type=self.source_type,
                    source_id=self.source_id,
                    limit=self.page_limit,
                )
                pages += 1

                for obs in page.items:
                    fetched += 1
                    _, was_created = self.store.create_or_get_candidate(
                        observation_to_candidate(obs)
                    )
                    if was_created:
                        created += 1
                    else:
                        existing += 1
                    if obs.seq > cursor:
                        cursor = obs.seq
                        self.store.set_int_cursor(self.cursor_key, cursor)

                if not page.has_more or not page.items:
                    break
        except ObserverUnavailableError as exc:
            observer_available = False
            observer_error = str(exc)
            logger.warning("Observer unavailable during intake at cursor %d: %s", cursor, exc)

        context_snapshot: PersonalContextSnapshot | None = None
        if self.personal_context_client is not None:
            context_snapshot = self.personal_context_client.fetch_snapshot(
                projection_names=self.projection_names,
                record_sources=self.record_sources,
            )
            if not context_snapshot.available:
                logger.warning(
                    "personal-context unavailable during intake: %s",
                    context_snapshot.error,
                )

        return IntakeResult(
            fetched=fetched,
            created=created,
            existing=existing,
            start_cursor=start_cursor,
            end_cursor=cursor,
            observer_available=observer_available,
            observer_error=observer_error,
            context_snapshot=context_snapshot,
        )


def wire_intake_job(
    harness: Harness,
    intake_service: IntakeService,
    *,
    every_s: float = 300.0,
    run_immediately: bool = False,
    job_name: str = "observer_intake",
) -> None:
    """Register the intake loop and upstream health check on an automation-harness instance."""
    last_healthy = {"observer": True, "personal_context": True}

    def _run_intake_job(ctx: JobContext) -> None:
        result = intake_service.run_once()
        last_healthy["observer"] = result.observer_available
        if result.context_snapshot is not None:
            last_healthy["personal_context"] = result.context_snapshot.available

        ctx.set_state("last_cursor", result.end_cursor)
        ctx.set_state("last_fetched", result.fetched)
        ctx.set_state("last_created", result.created)
        ctx.set_state("last_observer_available", result.observer_available)
        if result.context_snapshot is not None:
            ctx.set_state("last_context_available", result.context_snapshot.available)

    harness.add_job(
        job_name,
        _run_intake_job,
        every_s=every_s,
        run_immediately=run_immediately,
    )
    harness.add_health_check(
        "intake_upstreams",
        lambda: last_healthy["observer"] and last_healthy["personal_context"],
    )
