"""Bounded, low-noise human review queue and feedback capture.

Core queue logic is channel-agnostic (via ReviewTransport); discord-hub
callback handling lives alongside it without importing any Discord library.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Protocol

from opportunity_runner.approval import ApprovalError, ExecutionApprovalBoundary
from opportunity_runner.discord_hub import verify_hub_signature
from opportunity_runner.evaluator import LeaderboardEntry
from opportunity_runner.models import (
    Candidate,
    CandidateStatus,
    Feedback,
    FeedbackKind,
    utc_now,
)
from opportunity_runner.store import OpportunityStore, RecordNotFoundError

logger = logging.getLogger(__name__)


class ReviewTransport(Protocol):
    """Channel-agnostic outbound transport for review queue items."""

    def send_review_item(self, text: str, *, reply_to_id: str | None = None) -> str:
        """Send a review item and return the channel-assigned message ID."""
        ...


@dataclass(frozen=True)
class ReviewQueuePolicy:
    """Rate and volume bounds to keep human review low-noise."""

    max_per_cycle: int = 3
    max_per_day: int = 10
    min_score: float = 0.55
    cooldown_s: float = 3600.0


@dataclass(frozen=True)
class ReviewDeliveryResult:
    """Summary of a single bounded review-queue delivery attempt."""

    delivered_candidate_ids: list[str] = field(default_factory=list)
    delivered_message_ids: list[str] = field(default_factory=list)
    skipped_reason: str | None = None
    remaining_daily_budget: int = 0


REVIEW_SLASH_COMMANDS: list[dict[str, Any]] = [
    {
        "name": "opp-review",
        "description": "Record human feedback (accept, reject, snooze, correction) on a candidate",
        "options": [
            {
                "name": "action",
                "description": "Feedback action: accept, reject, snooze, or correction",
                "type": "string",
                "required": True,
            },
            {
                "name": "candidate_id",
                "description": "Full or short (8-char) candidate ID",
                "type": "string",
                "required": True,
            },
            {
                "name": "note",
                "description": "Optional reason or context note",
                "type": "string",
                "required": False,
            },
            {
                "name": "opportunity_type",
                "description": "Optional corrected opportunity type (for correction)",
                "type": "string",
                "required": False,
            },
        ],
    },
    {
        "name": "opp-leaderboard",
        "description": "Show the top-ranked opportunities on the live leaderboard",
        "options": [
            {
                "name": "limit",
                "description": "Number of items to show (1-10)",
                "type": "integer",
                "required": False,
            }
        ],
    },
    {
        "name": "opp-approve",
        "description": "Explicitly approve or reject a prepared execution ActionRecord",
        "options": [
            {
                "name": "decision",
                "description": "Decision: approve or reject",
                "type": "string",
                "required": True,
            },
            {
                "name": "action_id",
                "description": "ActionRecord ID awaiting approval",
                "type": "string",
                "required": True,
            },
            {
                "name": "note",
                "description": "Optional approval note or rejection reason",
                "type": "string",
                "required": False,
            },
        ],
    },
]


def format_review_message(entry: LeaderboardEntry) -> str:
    """Format a concise, low-noise review card for a ranked candidate."""
    cand = entry.candidate
    ev = entry.evaluation
    short_id = cand.id[:8]
    url = cand.metadata.get("canonical_url")

    source_label = cand.source_id or "unknown"
    lines = [
        f"**[#{entry.rank} | {ev.ranking_score:.2f}] {cand.title or '(untitled)'}**",
        f"ID: `{short_id}` | Type: `{cand.opportunity_type}` | Source: `{source_label}`",
    ]
    if url:
        lines.append(f"Link: {url}")
    if ev.actionable_play:
        lines.append(f"**How to take advantage of this:** {ev.actionable_play}")
    if ev.reasons:
        lines.append("Reasons: " + " ".join(ev.reasons[:3]))
    if ev.uncertainty:
        lines.append(f"Uncertainty: {ev.uncertainty}")
    if ev.missing_information:
        lines.append("Missing info: " + "; ".join(ev.missing_information[:2]))
    if ev.missing_capability is not None:
        lines.append(
            f"Missing capability ({ev.missing_capability.priority}): "
            f"`{ev.missing_capability.capability}` — {ev.missing_capability.rationale}"
        )
    lines.append(
        f"Reply with `accept`, `reject <reason>`, `snooze`, or `correct <type> <note>` "
        f"(or `/opp-review action:<...> candidate_id:{short_id}`)."
    )
    return "\n".join(lines)


def format_leaderboard_message(entries: Sequence[LeaderboardEntry]) -> str:
    """Format a compact live leaderboard summary."""
    if not entries:
        return "Leaderboard is currently empty."
    lines = ["**Opportunity Runner — Live Leaderboard**"]
    for entry in entries:
        c = entry.candidate
        e = entry.evaluation
        lines.append(
            f"{entry.rank}. `{c.id[:8]}` [{e.ranking_score:.2f}] "
            f"({c.opportunity_type}, {c.status.value}) — {c.title or '(untitled)'}"
        )
    return "\n".join(lines)


class ReviewQueueService:
    """Delivers bounded review batches and captures human feedback into OpportunityStore."""

    def __init__(
        self,
        store: OpportunityStore,
        transport: ReviewTransport | None = None,
        *,
        policy: ReviewQueuePolicy | None = None,
        approval_boundary: ExecutionApprovalBoundary | None = None,
        on_accept: Callable[[Candidate], str | None] | None = None,
    ) -> None:
        self.store = store
        self.transport = transport
        self.policy = policy or ReviewQueuePolicy()
        self.approval_boundary = approval_boundary
        self.on_accept = on_accept

    def deliver_batch(
        self,
        *,
        channel_id: str,
        now: datetime | None = None,
    ) -> ReviewDeliveryResult:
        """Deliver at most `max_per_cycle` high-signal candidates within daily/cooldown caps."""
        if self.transport is None:
            return ReviewDeliveryResult(skipped_reason="no_transport_configured")

        current = now or utc_now()
        since_24h = current - timedelta(hours=24)
        delivered_today = self.store.count_review_deliveries_since(since_24h)
        remaining_daily = max(0, self.policy.max_per_day - delivered_today)
        if remaining_daily <= 0:
            return ReviewDeliveryResult(
                skipped_reason="daily_limit_reached",
                remaining_daily_budget=0,
            )

        latest_at = self.store.get_latest_review_delivery_at()
        if latest_at is not None and self.policy.cooldown_s > 0:
            elapsed = (current - latest_at).total_seconds()
            if elapsed < self.policy.cooldown_s:
                return ReviewDeliveryResult(
                    skipped_reason="cooldown_active",
                    remaining_daily_budget=remaining_daily,
                )

        batch_limit = min(self.policy.max_per_cycle, remaining_daily)
        ranked = self.store.get_leaderboard(
            limit=max(20, batch_limit * 3),
            statuses=[CandidateStatus.EVALUATED],
        )

        delivered_cands: list[str] = []
        delivered_msgs: list[str] = []
        rank = 0
        for candidate, evaluation in ranked:
            rank += 1
            if len(delivered_cands) >= batch_limit:
                break
            if evaluation.ranking_score < self.policy.min_score:
                continue
            if evaluation.recommended_route != "human_review":
                continue
            if self.store.has_review_delivery(candidate.id):
                continue

            entry = LeaderboardEntry(rank=rank, candidate=candidate, evaluation=evaluation)
            text = format_review_message(entry)
            message_id = self.transport.send_review_item(text)
            self.store.record_review_delivery(
                candidate_id=candidate.id,
                channel_id=channel_id,
                message_id=message_id,
                delivered_at=current,
            )
            self.store.transition_candidate_status(candidate.id, CandidateStatus.QUEUED)
            delivered_cands.append(candidate.id)
            delivered_msgs.append(message_id)

        skipped = None if delivered_cands else "no_eligible_candidates"
        return ReviewDeliveryResult(
            delivered_candidate_ids=delivered_cands,
            delivered_message_ids=delivered_msgs,
            skipped_reason=skipped,
            remaining_daily_budget=max(0, remaining_daily - len(delivered_cands)),
        )

    def record_human_feedback(
        self,
        *,
        kind: FeedbackKind,
        candidate_ref: str | None = None,
        reply_to_message_id: str | None = None,
        note: str = "",
        actor: str = "human",
        payload: dict[str, Any] | None = None,
    ) -> tuple[Candidate, Feedback]:
        """Persist human feedback and apply the corresponding candidate state transition."""
        candidate: Candidate | None = None
        if candidate_ref:
            candidate = self.store.get_candidate_by_id_prefix(candidate_ref)
        if candidate is None and reply_to_message_id:
            candidate = self.store.get_candidate_by_review_message_id(reply_to_message_id)
        if candidate is None:
            raise RecordNotFoundError(
                f"Could not resolve candidate from ref={candidate_ref!r} "
                f"or reply_to_message_id={reply_to_message_id!r}"
            )

        fb_payload = dict(payload or {})
        feedback = Feedback(
            candidate_id=candidate.id,
            kind=kind,
            note=note.strip(),
            payload=fb_payload,
            actor=actor,
        )
        self.store.add_feedback(feedback)

        target_status: CandidateStatus | None = None
        if kind == FeedbackKind.ACCEPT:
            target_status = CandidateStatus.ACCEPTED
        elif kind == FeedbackKind.REJECT:
            target_status = CandidateStatus.REJECTED
        elif kind == FeedbackKind.SNOOZE:
            target_status = CandidateStatus.SNOOZED
        elif kind == FeedbackKind.CORRECTION:
            corrected_type = fb_payload.get("opportunity_type")
            if isinstance(corrected_type, str) and corrected_type.strip():
                candidate = self.store.update_candidate_opportunity_type(
                    candidate.id,
                    corrected_type.strip().lower(),
                )

        if target_status is not None and candidate.status != target_status:
            candidate = self.store.transition_candidate_status(candidate.id, target_status)

        if kind == FeedbackKind.ACCEPT and self.on_accept is not None:
            try:
                self.on_accept(candidate)
            except Exception:
                logger.exception(
                    "on_accept material preparation hook failed for candidate %s",
                    candidate.id,
                )

        return candidate, feedback

    def handle_hub_event(self, event: dict[str, Any]) -> dict[str, Any]:
        """Handle an inbound discord-hub slash command or message event."""
        event_type = str(event.get("type") or "")

        # 1. Slash command invocation
        if event_type == "command" or "command" in event:
            return self._handle_command(event)

        # 2. Inbound human message (reply or !command)
        text = str(event.get("text") or "").strip()
        if not text:
            return {"status": "ignored"}

        author = event.get("author")
        actor = (
            str(author.get("id") or author.get("name") or "human")
            if isinstance(author, dict)
            else str(author or "human")
        )

        # 2a. Explicit per-action approval/rejection text commands (!approve / !reject-action)
        action_decision = _parse_action_decision_text(text)
        if action_decision is not None:
            decision, action_id, note = action_decision
            return self._apply_action_decision(
                decision=decision,
                action_id=action_id,
                actor=actor,
                note=note,
            )

        reply_to = event.get("reply_to_message_id") or (
            event.get("reference", {}).get("message_id")
            if isinstance(event.get("reference"), dict)
            else None
        )

        parsed = _parse_text_feedback(text, has_reply=bool(reply_to))
        if parsed is None:
            return {"status": "ignored"}

        kind, candidate_ref, note, extra_payload = parsed
        try:
            candidate, _ = self.record_human_feedback(
                kind=kind,
                candidate_ref=candidate_ref,
                reply_to_message_id=str(reply_to) if reply_to else None,
                note=note,
                actor=actor,
                payload=extra_payload,
            )
        except RecordNotFoundError as exc:
            return {"status": "not_found", "error": str(exc)}

        return {
            "status": "recorded",
            "candidate_id": candidate.id,
            "candidate_status": candidate.status.value,
            "feedback_kind": kind.value,
        }

    def _handle_command(self, event: dict[str, Any]) -> dict[str, Any]:
        cmd_name = str(event.get("command") or event.get("name") or "")
        options = _extract_command_options(event.get("options"))
        user = event.get("user") or event.get("author")
        actor = (
            str(user.get("id") or user.get("name") or "human")
            if isinstance(user, dict)
            else str(user or "human")
        )

        if cmd_name == "opp-leaderboard":
            raw_limit = options.get("limit", 5)
            try:
                limit = max(1, min(10, int(raw_limit)))
            except (TypeError, ValueError):
                limit = 5
            rows = self.store.get_leaderboard(
                limit=limit,
                statuses=[CandidateStatus.EVALUATED, CandidateStatus.QUEUED],
            )
            entries = [
                LeaderboardEntry(rank=i, candidate=c, evaluation=e)
                for i, (c, e) in enumerate(rows, start=1)
            ]
            return {"text": format_leaderboard_message(entries), "ephemeral": True}

        if cmd_name == "opp-review":
            action_raw = str(options.get("action") or "").strip().lower()
            kind_map = {
                "accept": FeedbackKind.ACCEPT,
                "reject": FeedbackKind.REJECT,
                "snooze": FeedbackKind.SNOOZE,
                "correction": FeedbackKind.CORRECTION,
                "correct": FeedbackKind.CORRECTION,
            }
            kind = kind_map.get(action_raw)
            if kind is None:
                return {
                    "text": (
                        f"Unknown action `{action_raw}`. "
                        "Use one of: accept, reject, snooze, correction."
                    ),
                    "ephemeral": True,
                }
            candidate_ref = str(options.get("candidate_id") or "").strip()
            note = str(options.get("note") or "").strip()
            payload: dict[str, Any] = {}
            if options.get("opportunity_type"):
                payload["opportunity_type"] = str(options["opportunity_type"]).strip()
            try:
                candidate, _ = self.record_human_feedback(
                    kind=kind,
                    candidate_ref=candidate_ref,
                    note=note,
                    actor=actor,
                    payload=payload,
                )
            except RecordNotFoundError:
                return {
                    "text": f"Candidate `{candidate_ref}` not found (or ambiguous prefix).",
                    "ephemeral": True,
                }
            return {
                "text": (
                    f"Recorded `{kind.value}` for `{candidate.id[:8]}` "
                    f"({candidate.title or 'untitled'}) -> status `{candidate.status.value}`."
                ),
                "ephemeral": True,
            }

        if cmd_name == "opp-approve":
            decision = str(options.get("decision") or "").strip().lower()
            action_id = str(options.get("action_id") or "").strip()
            note = str(options.get("note") or "").strip()
            result = self._apply_action_decision(
                decision=decision,
                action_id=action_id,
                actor=actor,
                note=note,
            )
            return {"text": result.get("message", str(result)), "ephemeral": True}

        return {"text": f"Unknown command: `{cmd_name}`.", "ephemeral": True}

    def _apply_action_decision(
        self,
        *,
        decision: str,
        action_id: str,
        actor: str,
        note: str = "",
    ) -> dict[str, Any]:
        if self.approval_boundary is None:
            return {
                "status": "error",
                "message": "Approval boundary is not configured on this callback server.",
            }
        if decision not in {"approve", "reject"}:
            return {
                "status": "error",
                "message": f"Unknown decision `{decision}`. Use `approve` or `reject`.",
            }
        try:
            if decision == "approve":
                action = self.approval_boundary.approve(action_id, actor=actor, note=note)
            else:
                action = self.approval_boundary.reject(action_id, actor=actor, reason=note)
        except (RecordNotFoundError, ApprovalError, ValueError) as exc:
            return {"status": "error", "error": str(exc), "message": str(exc)}
        return {
            "status": "recorded",
            "action_id": action.id,
            "action_status": action.status.value,
            "message": (
                f"Recorded `{decision}` for action `{action.id}` -> status `{action.status.value}`."
            ),
        }


def _extract_command_options(raw_options: Any) -> dict[str, Any]:
    """Normalize discord-hub command options (dict or list of {name, value})."""
    if isinstance(raw_options, dict):
        return dict(raw_options)
    if isinstance(raw_options, list):
        out: dict[str, Any] = {}
        for item in raw_options:
            if isinstance(item, dict) and "name" in item:
                out[str(item["name"])] = item.get("value")
        return out
    return {}


def _parse_action_decision_text(text: str) -> tuple[str, str, str] | None:
    """Parse `!approve <action_id> [note]` or `!reject-action <action_id> [reason]`."""
    parts = text.split()
    if len(parts) < 2:
        return None
    verb = parts[0].lower()
    if verb == "!approve":
        return "approve", parts[1], " ".join(parts[2:]).strip()
    if verb == "!reject-action":
        return "reject", parts[1], " ".join(parts[2:]).strip()
    return None


def _parse_text_feedback(
    text: str,
    *,
    has_reply: bool,
) -> tuple[FeedbackKind, str | None, str, dict[str, Any]] | None:
    """Parse concise human feedback commands from inbound Discord text."""
    parts = text.split()
    if not parts:
        return None
    verb = parts[0].lower()
    explicit_prefix = verb.startswith("!")
    if explicit_prefix:
        verb = verb[1:]
    elif not has_reply:
        return None

    verb_map = {
        "accept": FeedbackKind.ACCEPT,
        "reject": FeedbackKind.REJECT,
        "snooze": FeedbackKind.SNOOZE,
        "correct": FeedbackKind.CORRECTION,
        "correction": FeedbackKind.CORRECTION,
    }
    kind = verb_map.get(verb)
    if kind is None:
        return None

    rest = parts[1:]
    candidate_ref: str | None = None
    if explicit_prefix:
        if not rest:
            return None
        candidate_ref = rest[0]
        rest = rest[1:]

    extra_payload: dict[str, Any] = {}
    if kind == FeedbackKind.CORRECTION and rest:
        extra_payload["opportunity_type"] = rest[0].lower()
        rest = rest[1:]

    note = " ".join(rest).strip()
    return kind, candidate_ref, note, extra_payload


class ReviewCallbackServer:
    """Minimal stdlib HTTP callback server for discord-hub events and /health."""

    def __init__(
        self,
        review_service: ReviewQueueService,
        *,
        hub_token: str,
        host: str = "127.0.0.1",
        port: int = 8780,
    ) -> None:
        self.review_service = review_service
        self.hub_token = hub_token
        self.host = host
        self.port = port
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> tuple[str, int]:
        """Start serving in a background daemon thread and return (host, bound_port)."""
        review_service = self.review_service
        hub_token = self.hub_token

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                logger.debug("ReviewCallbackServer: " + format, *args)

            def _send_json(self, status: int, body: dict[str, Any]) -> None:
                encoded = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def do_GET(self) -> None:  # noqa: N802
                if self.path.rstrip("/") == "/health":
                    self._send_json(HTTPStatus.OK, {"status": "ok"})
                    return
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

            def do_POST(self) -> None:  # noqa: N802
                if self.path.rstrip("/") != "/discord/callback":
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw_body = self.rfile.read(length)
                timestamp = self.headers.get("X-Discord-Hub-Timestamp")
                signature = self.headers.get("X-Discord-Hub-Signature")

                if not verify_hub_signature(
                    token=hub_token,
                    timestamp=timestamp,
                    signature=signature,
                    raw_body=raw_body,
                ):
                    self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "invalid_signature"})
                    return

                try:
                    event = json.loads(raw_body.decode("utf-8"))
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
                    return

                result = review_service.handle_hub_event(event)
                self._send_json(HTTPStatus.OK, result)

        self._server = ThreadingHTTPServer((self.host, self.port), _Handler)
        bound_host, bound_port = self._server.server_address[:2]
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="opportunity-runner-callback",
            daemon=True,
        )
        self._thread.start()
        return str(bound_host), int(bound_port)

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
