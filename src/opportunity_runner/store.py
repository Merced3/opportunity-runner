"""SQLite persistence for opportunity-runner core contracts."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from opportunity_runner.models import (
    ActionReceipt,
    ActionRecord,
    ActionStatus,
    Candidate,
    CandidateStatus,
    ContextProvenance,
    Evaluation,
    Feedback,
    FeedbackKind,
    MissingCapability,
    utc_now,
    validate_action_transition,
    validate_candidate_transition,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS candidates (
    id TEXT PRIMARY KEY,
    observation_id TEXT NOT NULL UNIQUE,
    source_id TEXT NOT NULL DEFAULT '',
    opportunity_type TEXT NOT NULL DEFAULT 'unknown',
    title TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_candidates_status ON candidates(status);
CREATE INDEX IF NOT EXISTS idx_candidates_created_at ON candidates(created_at);

CREATE TABLE IF NOT EXISTS evaluations (
    id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
    ranking_score REAL NOT NULL,
    reasons_json TEXT NOT NULL DEFAULT '[]',
    uncertainty TEXT NOT NULL DEFAULT '',
    missing_information_json TEXT NOT NULL DEFAULT '[]',
    context_provenance_json TEXT NOT NULL DEFAULT '[]',
    recommended_route TEXT NOT NULL DEFAULT 'human_review',
    missing_capability_json TEXT,
    actionable_play TEXT NOT NULL DEFAULT '',
    evaluator_version TEXT NOT NULL DEFAULT 'v0',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_evaluations_candidate_id ON evaluations(candidate_id);
CREATE INDEX IF NOT EXISTS idx_evaluations_ranking_score ON evaluations(ranking_score DESC);

CREATE TABLE IF NOT EXISTS feedback (
    id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    actor TEXT NOT NULL DEFAULT 'human',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_feedback_candidate_id ON feedback(candidate_id);

CREATE TABLE IF NOT EXISTS action_records (
    id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
    adapter_name TEXT NOT NULL,
    action_type TEXT NOT NULL,
    status TEXT NOT NULL,
    approval_actor TEXT,
    approved_at TEXT,
    receipts_json TEXT NOT NULL DEFAULT '[]',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_action_records_candidate_id ON action_records(candidate_id);
CREATE INDEX IF NOT EXISTS idx_action_records_status ON action_records(status);

CREATE TABLE IF NOT EXISTS sync_cursors (
    cursor_key TEXT PRIMARY KEY,
    cursor_value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_deliveries (
    id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES candidates(id) ON DELETE CASCADE,
    channel_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    delivered_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_review_deliveries_candidate_id
    ON review_deliveries(candidate_id);
CREATE INDEX IF NOT EXISTS idx_review_deliveries_message_id
    ON review_deliveries(message_id);
CREATE INDEX IF NOT EXISTS idx_review_deliveries_delivered_at
    ON review_deliveries(delivered_at DESC);
"""


class RecordNotFoundError(LookupError):
    """Raised when a requested record does not exist."""


class OpportunityStore:
    """SQLite-backed store for candidates, evaluations, feedback, and actions."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(SCHEMA_SQL)
        self._migrate_schema()
        self._conn.commit()

    def _migrate_schema(self) -> None:
        """Apply idempotent in-place schema migrations for existing SQLite databases."""
        cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(evaluations)").fetchall()
        }
        if "actionable_play" not in cols:
            self._conn.execute(
                "ALTER TABLE evaluations ADD COLUMN actionable_play TEXT NOT NULL DEFAULT ''"
            )

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> OpportunityStore:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Candidates
    # ------------------------------------------------------------------

    def create_or_get_candidate(self, candidate: Candidate) -> tuple[Candidate, bool]:
        """Insert a candidate idempotently keyed by observation_id.

        Returns ``(candidate, True)`` if newly inserted, or
        ``(existing_candidate, False)`` if a candidate for ``observation_id``
        already exists.
        """
        cursor = self._conn.execute(
            """
            INSERT OR IGNORE INTO candidates (
                id, observation_id, source_id, opportunity_type, title,
                summary, status, metadata_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                candidate.id,
                candidate.observation_id,
                candidate.source_id,
                candidate.opportunity_type,
                candidate.title,
                candidate.summary,
                candidate.status.value,
                json.dumps(candidate.metadata),
                candidate.created_at.isoformat(),
                candidate.updated_at.isoformat(),
            ),
        )
        self._conn.commit()
        if cursor.rowcount == 1:
            return candidate, True
        existing = self.get_candidate_by_observation_id(candidate.observation_id)
        if existing is None:  # pragma: no cover - defensive
            raise RuntimeError(
                "Candidate insert ignored but "
                f"observation_id={candidate.observation_id!r} not found"
            )
        return existing, False

    def get_candidate(self, candidate_id: str) -> Candidate | None:
        row = self._conn.execute(
            "SELECT * FROM candidates WHERE id = ?",
            (candidate_id,),
        ).fetchone()
        return _row_to_candidate(row) if row else None

    def get_candidate_by_id_prefix(self, prefix: str) -> Candidate | None:
        """Resolve a candidate by exact ID or unambiguous ID prefix."""
        cleaned = prefix.strip()
        if not cleaned:
            return None
        exact = self.get_candidate(cleaned)
        if exact is not None:
            return exact
        rows = self._conn.execute(
            "SELECT * FROM candidates WHERE id LIKE ? LIMIT 2",
            (f"{cleaned}%",),
        ).fetchall()
        if len(rows) == 1:
            return _row_to_candidate(rows[0])
        return None

    def update_candidate_opportunity_type(
        self,
        candidate_id: str,
        opportunity_type: str,
    ) -> Candidate:
        """Update a candidate's hypothesized or corrected opportunity_type."""
        candidate = self.get_candidate(candidate_id)
        if candidate is None:
            raise RecordNotFoundError(f"Candidate not found: {candidate_id!r}")
        now = utc_now()
        self._conn.execute(
            "UPDATE candidates SET opportunity_type = ?, updated_at = ? WHERE id = ?",
            (opportunity_type, now.isoformat(), candidate_id),
        )
        self._conn.commit()
        candidate.opportunity_type = opportunity_type
        candidate.updated_at = now
        return candidate

    def get_candidate_by_observation_id(self, observation_id: str) -> Candidate | None:
        row = self._conn.execute(
            "SELECT * FROM candidates WHERE observation_id = ?",
            (observation_id,),
        ).fetchone()
        return _row_to_candidate(row) if row else None

    def list_candidates(
        self,
        *,
        status: CandidateStatus | None = None,
        limit: int = 100,
    ) -> list[Candidate]:
        if status is not None:
            rows = self._conn.execute(
                "SELECT * FROM candidates WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status.value, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM candidates ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_row_to_candidate(row) for row in rows]

    def transition_candidate_status(
        self,
        candidate_id: str,
        new_status: CandidateStatus,
    ) -> Candidate:
        candidate = self.get_candidate(candidate_id)
        if candidate is None:
            raise RecordNotFoundError(f"Candidate not found: {candidate_id!r}")
        validate_candidate_transition(candidate.status, new_status)
        now = utc_now()
        self._conn.execute(
            "UPDATE candidates SET status = ?, updated_at = ? WHERE id = ?",
            (new_status.value, now.isoformat(), candidate_id),
        )
        self._conn.commit()
        candidate.status = new_status
        candidate.updated_at = now
        return candidate

    # ------------------------------------------------------------------
    # Evaluations & Leaderboard
    # ------------------------------------------------------------------

    def add_evaluation(self, evaluation: Evaluation) -> Evaluation:
        self._conn.execute(
            """
            INSERT INTO evaluations (
                id, candidate_id, ranking_score, reasons_json, uncertainty,
                missing_information_json, context_provenance_json,
                recommended_route, missing_capability_json, actionable_play,
                evaluator_version, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                evaluation.id,
                evaluation.candidate_id,
                evaluation.ranking_score,
                json.dumps(evaluation.reasons),
                evaluation.uncertainty,
                json.dumps(evaluation.missing_information),
                json.dumps([p.to_dict() for p in evaluation.context_provenance]),
                evaluation.recommended_route,
                json.dumps(evaluation.missing_capability.to_dict())
                if evaluation.missing_capability
                else None,
                evaluation.actionable_play,
                evaluation.evaluator_version,
                evaluation.created_at.isoformat(),
            ),
        )
        self._conn.commit()
        return evaluation

    def list_evaluations(self, candidate_id: str) -> list[Evaluation]:
        rows = self._conn.execute(
            "SELECT * FROM evaluations WHERE candidate_id = ? ORDER BY created_at ASC",
            (candidate_id,),
        ).fetchall()
        return [_row_to_evaluation(row) for row in rows]

    def get_latest_evaluation(self, candidate_id: str) -> Evaluation | None:
        row = self._conn.execute(
            """
            SELECT * FROM evaluations
            WHERE candidate_id = ?
            ORDER BY created_at DESC, rowid DESC
            LIMIT 1
            """,
            (candidate_id,),
        ).fetchone()
        return _row_to_evaluation(row) if row else None

    def get_leaderboard(
        self,
        *,
        limit: int = 20,
        statuses: list[CandidateStatus] | None = None,
    ) -> list[tuple[Candidate, Evaluation]]:
        """Return candidates ordered by their latest evaluation's ranking_score DESC."""
        params: list[Any] = []
        where_clause = ""
        if statuses:
            placeholders = ", ".join("?" for _ in statuses)
            where_clause = f"WHERE c.status IN ({placeholders})"
            params.extend(s.value for s in statuses)
        params.append(limit)

        rows = self._conn.execute(
            f"""
            SELECT
                c.id AS c_id,
                c.observation_id AS c_observation_id,
                c.source_id AS c_source_id,
                c.opportunity_type AS c_opportunity_type,
                c.title AS c_title,
                c.summary AS c_summary,
                c.status AS c_status,
                c.metadata_json AS c_metadata_json,
                c.created_at AS c_created_at,
                c.updated_at AS c_updated_at,
                e.id AS e_id,
                e.candidate_id AS e_candidate_id,
                e.ranking_score AS e_ranking_score,
                e.reasons_json AS e_reasons_json,
                e.uncertainty AS e_uncertainty,
                e.missing_information_json AS e_missing_information_json,
                e.context_provenance_json AS e_context_provenance_json,
                e.recommended_route AS e_recommended_route,
                e.missing_capability_json AS e_missing_capability_json,
                e.actionable_play AS e_actionable_play,
                e.evaluator_version AS e_evaluator_version,
                e.created_at AS e_created_at
            FROM candidates c
            JOIN evaluations e ON e.id = (
                SELECT e2.id
                FROM evaluations e2
                WHERE e2.candidate_id = c.id
                ORDER BY e2.created_at DESC, e2.rowid DESC
                LIMIT 1
            )
            {where_clause}
            ORDER BY e.ranking_score DESC, e.created_at DESC
            LIMIT ?
            """,
            params,
        ).fetchall()

        results: list[tuple[Candidate, Evaluation]] = []
        for row in rows:
            candidate = Candidate(
                id=row["c_id"],
                observation_id=row["c_observation_id"],
                source_id=row["c_source_id"],
                opportunity_type=row["c_opportunity_type"],
                title=row["c_title"],
                summary=row["c_summary"],
                status=CandidateStatus(row["c_status"]),
                metadata=json.loads(row["c_metadata_json"]),
                created_at=datetime.fromisoformat(row["c_created_at"]),
                updated_at=datetime.fromisoformat(row["c_updated_at"]),
            )
            mc_raw = row["e_missing_capability_json"]
            evaluation = Evaluation(
                id=row["e_id"],
                candidate_id=row["e_candidate_id"],
                ranking_score=row["e_ranking_score"],
                reasons=json.loads(row["e_reasons_json"]),
                uncertainty=row["e_uncertainty"],
                missing_information=json.loads(row["e_missing_information_json"]),
                context_provenance=[
                    ContextProvenance.from_dict(p)
                    for p in json.loads(row["e_context_provenance_json"])
                ],
                recommended_route=row["e_recommended_route"],
                missing_capability=MissingCapability.from_dict(json.loads(mc_raw))
                if mc_raw
                else None,
                actionable_play=row["e_actionable_play"] or "",
                evaluator_version=row["e_evaluator_version"],
                created_at=datetime.fromisoformat(row["e_created_at"]),
            )
            results.append((candidate, evaluation))
        return results

    # ------------------------------------------------------------------
    # Feedback
    # ------------------------------------------------------------------

    def add_feedback(self, feedback: Feedback) -> Feedback:
        self._conn.execute(
            """
            INSERT INTO feedback (
                id, candidate_id, kind, note, payload_json, actor, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                feedback.id,
                feedback.candidate_id,
                feedback.kind.value,
                feedback.note,
                json.dumps(feedback.payload),
                feedback.actor,
                feedback.created_at.isoformat(),
            ),
        )
        self._conn.commit()
        return feedback

    def list_feedback(self, candidate_id: str) -> list[Feedback]:
        rows = self._conn.execute(
            "SELECT * FROM feedback WHERE candidate_id = ? ORDER BY created_at ASC",
            (candidate_id,),
        ).fetchall()
        return [_row_to_feedback(row) for row in rows]

    def list_all_feedback(self, *, limit: int = 200) -> list[Feedback]:
        """Return recent feedback entries across all candidates, newest first."""
        rows = self._conn.execute(
            "SELECT * FROM feedback ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [_row_to_feedback(row) for row in rows]

    # ------------------------------------------------------------------
    # Action Records (Approval State Machine)
    # ------------------------------------------------------------------

    def create_action(self, action: ActionRecord) -> ActionRecord:
        if not action.receipts:
            action.receipts.append(
                ActionReceipt(
                    event="created",
                    actor="system",
                    details={"status": action.status.value},
                    timestamp=action.created_at,
                )
            )
        self._conn.execute(
            """
            INSERT INTO action_records (
                id, candidate_id, adapter_name, action_type, status,
                approval_actor, approved_at, receipts_json, payload_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                action.id,
                action.candidate_id,
                action.adapter_name,
                action.action_type,
                action.status.value,
                action.approval_actor,
                action.approved_at.isoformat() if action.approved_at else None,
                json.dumps([r.to_dict() for r in action.receipts]),
                json.dumps(action.payload),
                action.created_at.isoformat(),
                action.updated_at.isoformat(),
            ),
        )
        self._conn.commit()
        return action

    def get_action(self, action_id: str) -> ActionRecord | None:
        row = self._conn.execute(
            "SELECT * FROM action_records WHERE id = ?",
            (action_id,),
        ).fetchone()
        return _row_to_action(row) if row else None

    def list_actions(
        self,
        *,
        candidate_id: str | None = None,
        status: ActionStatus | None = None,
    ) -> list[ActionRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if candidate_id is not None:
            clauses.append("candidate_id = ?")
            params.append(candidate_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM action_records {where} ORDER BY created_at ASC",
            params,
        ).fetchall()
        return [_row_to_action(row) for row in rows]

    def transition_action_status(
        self,
        action_id: str,
        new_status: ActionStatus,
        *,
        actor: str,
        event: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> ActionRecord:
        action = self.get_action(action_id)
        if action is None:
            raise RecordNotFoundError(f"ActionRecord not found: {action_id!r}")
        validate_action_transition(action.status, new_status)

        now = utc_now()
        receipt = ActionReceipt(
            event=event or f"transition:{action.status.value}->{new_status.value}",
            actor=actor,
            details=details or {},
            timestamp=now,
        )
        action.receipts.append(receipt)
        action.status = new_status
        action.updated_at = now
        if new_status == ActionStatus.APPROVED:
            action.approval_actor = actor
            action.approved_at = now

        self._conn.execute(
            """
            UPDATE action_records
            SET status = ?,
                approval_actor = ?,
                approved_at = ?,
                receipts_json = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                action.status.value,
                action.approval_actor,
                action.approved_at.isoformat() if action.approved_at else None,
                json.dumps([r.to_dict() for r in action.receipts]),
                action.updated_at.isoformat(),
                action.id,
            ),
        )
        self._conn.commit()
        return action

    # ------------------------------------------------------------------
    # Sync cursors
    # ------------------------------------------------------------------

    def get_cursor(self, cursor_key: str, default: str | None = None) -> str | None:
        """Return the persisted cursor value for *cursor_key*, or *default*."""
        row = self._conn.execute(
            "SELECT cursor_value FROM sync_cursors WHERE cursor_key = ?",
            (cursor_key,),
        ).fetchone()
        if row is None:
            return default
        return str(row["cursor_value"])

    def set_cursor(self, cursor_key: str, cursor_value: str) -> None:
        """Upsert a persisted cursor value."""
        now = utc_now().isoformat()
        self._conn.execute(
            """
            INSERT INTO sync_cursors (cursor_key, cursor_value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(cursor_key) DO UPDATE SET
                cursor_value = excluded.cursor_value,
                updated_at = excluded.updated_at
            """,
            (cursor_key, cursor_value, now),
        )
        self._conn.commit()

    def get_int_cursor(self, cursor_key: str, default: int = 0) -> int:
        """Return an integer cursor value for *cursor_key*, or *default*."""
        raw = self.get_cursor(cursor_key)
        return default if raw is None else int(raw)

    def set_int_cursor(self, cursor_key: str, cursor_value: int) -> None:
        """Persist an integer cursor value."""
        self.set_cursor(cursor_key, str(cursor_value))

    # ------------------------------------------------------------------
    # Review deliveries (bounded queue accounting)
    # ------------------------------------------------------------------

    def record_review_delivery(
        self,
        *,
        candidate_id: str,
        channel_id: str,
        message_id: str,
        delivered_at: datetime | None = None,
    ) -> str:
        """Record a review item delivered to a human review channel."""
        from opportunity_runner.models import new_id

        delivery_id = new_id()
        ts = (delivered_at or utc_now()).isoformat()
        self._conn.execute(
            """
            INSERT INTO review_deliveries (
                id, candidate_id, channel_id, message_id, delivered_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (delivery_id, candidate_id, channel_id, message_id, ts),
        )
        self._conn.commit()
        return delivery_id

    def count_review_deliveries_since(self, since: datetime) -> int:
        """Return the number of review items delivered at or after *since*."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS cnt FROM review_deliveries WHERE delivered_at >= ?",
            (since.isoformat(),),
        ).fetchone()
        return int(row["cnt"]) if row else 0

    def get_latest_review_delivery_at(self) -> datetime | None:
        """Return the timestamp of the most recent review delivery, or None."""
        row = self._conn.execute(
            "SELECT delivered_at FROM review_deliveries ORDER BY delivered_at DESC LIMIT 1",
        ).fetchone()
        if row is None:
            return None
        return datetime.fromisoformat(row["delivered_at"])

    def has_review_delivery(self, candidate_id: str) -> bool:
        """Return True if *candidate_id* has already been delivered for review."""
        row = self._conn.execute(
            "SELECT 1 FROM review_deliveries WHERE candidate_id = ? LIMIT 1",
            (candidate_id,),
        ).fetchone()
        return row is not None

    def get_candidate_by_review_message_id(self, message_id: str) -> Candidate | None:
        """Look up the Candidate associated with a delivered review message ID."""
        row = self._conn.execute(
            """
            SELECT c.*
            FROM review_deliveries rd
            JOIN candidates c ON c.id = rd.candidate_id
            WHERE rd.message_id = ?
            ORDER BY rd.delivered_at DESC
            LIMIT 1
            """,
            (message_id,),
        ).fetchone()
        return _row_to_candidate(row) if row else None


def _row_to_candidate(row: sqlite3.Row) -> Candidate:
    return Candidate(
        id=row["id"],
        observation_id=row["observation_id"],
        source_id=row["source_id"],
        opportunity_type=row["opportunity_type"],
        title=row["title"],
        summary=row["summary"],
        status=CandidateStatus(row["status"]),
        metadata=json.loads(row["metadata_json"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _row_to_evaluation(row: sqlite3.Row) -> Evaluation:
    mc_raw = row["missing_capability_json"]
    return Evaluation(
        id=row["id"],
        candidate_id=row["candidate_id"],
        ranking_score=row["ranking_score"],
        reasons=json.loads(row["reasons_json"]),
        uncertainty=row["uncertainty"],
        missing_information=json.loads(row["missing_information_json"]),
        context_provenance=[
            ContextProvenance.from_dict(p) for p in json.loads(row["context_provenance_json"])
        ],
        recommended_route=row["recommended_route"],
        missing_capability=MissingCapability.from_dict(json.loads(mc_raw)) if mc_raw else None,
        actionable_play=row["actionable_play"] or "",
        evaluator_version=row["evaluator_version"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _row_to_feedback(row: sqlite3.Row) -> Feedback:
    return Feedback(
        id=row["id"],
        candidate_id=row["candidate_id"],
        kind=FeedbackKind(row["kind"]),
        note=row["note"],
        payload=json.loads(row["payload_json"]),
        actor=row["actor"],
        created_at=datetime.fromisoformat(row["created_at"]),
    )


def _row_to_action(row: sqlite3.Row) -> ActionRecord:
    approved_raw = row["approved_at"]
    return ActionRecord(
        id=row["id"],
        candidate_id=row["candidate_id"],
        adapter_name=row["adapter_name"],
        action_type=row["action_type"],
        status=ActionStatus(row["status"]),
        approval_actor=row["approval_actor"],
        approved_at=datetime.fromisoformat(approved_raw) if approved_raw else None,
        receipts=[ActionReceipt.from_dict(r) for r in json.loads(row["receipts_json"])],
        payload=json.loads(row["payload_json"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )
