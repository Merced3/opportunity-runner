"""Read-only HTTP client for personal-context's v1 API."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from opportunity_runner.models import ContextProvenance, utc_now


class PersonalContextUnavailableError(RuntimeError):
    """Raised when personal-context cannot be reached or returns an error response."""


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    return datetime.fromisoformat(normalized)


@dataclass(frozen=True)
class PersonalContextRecord:
    """A single source-cited record from personal-context."""

    id: str
    source_system: str
    source_channel_id: str
    source_name: str
    content: str
    created_at: datetime
    edited_at: datetime | None = None
    thread_id: str | None = None
    thread_title: str | None = None
    author_id: str | None = None
    deleted: bool = False
    tags: list[str] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PersonalContextRecord:
        created_at = _parse_datetime(data["created_at"])
        if created_at is None:
            raise ValueError("PersonalContextRecord is missing created_at")
        return cls(
            id=str(data["id"]),
            source_system=str(data.get("source_system", "")),
            source_channel_id=str(data.get("source_channel_id", "")),
            source_name=str(data.get("source_name", "")),
            content=str(data.get("content", "")),
            created_at=created_at,
            edited_at=_parse_datetime(data.get("edited_at")),
            thread_id=data.get("thread_id"),
            thread_title=data.get("thread_title"),
            author_id=data.get("author_id"),
            deleted=bool(data.get("deleted", False)),
            tags=list(data.get("tags") or []),
            attachments=list(data.get("attachments") or []),
        )

    def to_provenance(
        self,
        *,
        confidence: float | None = None,
        summary_max_len: int = 200,
    ) -> ContextProvenance:
        """Convert this record into an evaluation ContextProvenance entry."""
        source_label = self.source_name or self.source_system or "personal-context"
        summary = self.content.strip()
        if len(summary) > summary_max_len:
            summary = summary[: summary_max_len - 3].rstrip() + "..."
        return ContextProvenance(
            source=source_label,
            claim_id=self.id,
            summary=summary,
            observed_at=self.edited_at or self.created_at,
            confidence=confidence,
        )


@dataclass(frozen=True)
class PersonalContextSearchHit:
    """A ranked search hit from POST /search."""

    score: float
    record: PersonalContextRecord

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PersonalContextSearchHit:
        return cls(
            score=float(data["score"]),
            record=PersonalContextRecord.from_dict(data["record"]),
        )


@dataclass(frozen=True)
class PersonalContextProjection:
    """An evidence-backed projection from GET /projections/{name}."""

    name: str
    version: str
    generated_at: datetime
    model: str
    data: dict[str, Any] = field(default_factory=dict)
    source_record_ids: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PersonalContextProjection:
        generated_at = _parse_datetime(data["generated_at"])
        if generated_at is None:
            raise ValueError("PersonalContextProjection is missing generated_at")
        return cls(
            name=str(data["name"]),
            version=str(data.get("version", "")),
            generated_at=generated_at,
            model=str(data.get("model", "")),
            data=dict(data.get("data") or {}),
            source_record_ids=[str(item) for item in (data.get("source_record_ids") or [])],
        )

    def to_provenance(self, *, confidence: float | None = None) -> list[ContextProvenance]:
        """Return provenance entries linking this projection to its source records."""
        if not self.source_record_ids:
            return [
                ContextProvenance(
                    source=f"projection:{self.name}",
                    claim_id=f"{self.name}:{self.version}",
                    summary=f"Projection {self.name} (v{self.version}, no source record IDs)",
                    observed_at=self.generated_at,
                    confidence=confidence,
                )
            ]
        return [
            ContextProvenance(
                source=f"projection:{self.name}",
                claim_id=record_id,
                summary=f"Cited by projection {self.name} (v{self.version})",
                observed_at=self.generated_at,
                confidence=confidence,
            )
            for record_id in self.source_record_ids
        ]


@dataclass(frozen=True)
class PersonalContextSnapshot:
    """Read-only context bundle preserving provenance, timestamps, and uncertainty."""

    fetched_at: datetime
    available: bool
    records: list[PersonalContextRecord] = field(default_factory=list)
    projections: dict[str, PersonalContextProjection] = field(default_factory=dict)
    provenance: list[ContextProvenance] = field(default_factory=list)
    uncertainty: list[str] = field(default_factory=list)
    error: str | None = None


class PersonalContextClient:
    """Read-only HTTP client for personal-context's documented API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8770",
        *,
        token: str | None = None,
        timeout_s: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._owns_client = http_client is None
        self._client = (
            http_client
            if http_client is not None
            else httpx.Client(base_url=self.base_url, timeout=timeout_s)
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> PersonalContextClient:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _auth_headers(self) -> dict[str, str]:
        if not self._token:
            return {}
        return {"Authorization": f"Bearer {self._token}"}

    def _request(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        **kwargs: Any,
    ) -> httpx.Response:
        url = path if self._client.base_url else f"{self.base_url}{path}"
        headers = dict(kwargs.pop("headers", {}) or {})
        if authenticated:
            headers.update(self._auth_headers())
        try:
            return self._client.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise PersonalContextUnavailableError(
                f"personal-context request failed: {exc}"
            ) from exc

    def health(self) -> dict[str, Any]:
        """Fetch liveness and sync status from GET /health."""
        response = self._request("GET", "/health", authenticated=False)
        if response.status_code >= 400:
            raise PersonalContextUnavailableError(
                f"personal-context GET /health returned HTTP {response.status_code}: "
                f"{response.text[:200]}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise PersonalContextUnavailableError(
                f"Invalid personal-context health payload: {exc}"
            ) from exc
        if not isinstance(data, dict):
            raise PersonalContextUnavailableError(
                "personal-context health payload must be a JSON object"
            )
        return data

    def list_records(
        self,
        *,
        sources: Sequence[str] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        thread_id: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[PersonalContextRecord], str | None]:
        """Query synced source records with provenance from GET /records."""
        params: list[tuple[str, str]] = [("limit", str(limit))]
        if sources:
            for source in sources:
                params.append(("source", source))
        if since is not None:
            params.append(("since", since.isoformat()))
        if until is not None:
            params.append(("until", until.isoformat()))
        if thread_id is not None:
            params.append(("thread_id", thread_id))
        if cursor is not None:
            params.append(("cursor", cursor))

        response = self._request("GET", "/records", params=params)
        if response.status_code >= 400:
            raise PersonalContextUnavailableError(
                f"personal-context GET /records returned HTTP {response.status_code}: "
                f"{response.text[:200]}"
            )
        try:
            payload = response.json()
            items = [PersonalContextRecord.from_dict(item) for item in payload.get("items", [])]
            next_cursor = payload.get("next_cursor")
        except (ValueError, KeyError, TypeError) as exc:
            raise PersonalContextUnavailableError(
                f"Invalid personal-context records payload: {exc}"
            ) from exc
        return items, str(next_cursor) if next_cursor is not None else None

    def search(
        self,
        query: str,
        *,
        sources: Sequence[str] | None = None,
        since: datetime | None = None,
        limit: int = 15,
    ) -> list[PersonalContextSearchHit]:
        """Run hybrid semantic + keyword search via POST /search."""
        body: dict[str, Any] = {"query": query, "limit": limit}
        if sources is not None:
            body["sources"] = list(sources)
        if since is not None:
            body["since"] = since.isoformat()

        response = self._request("POST", "/search", json=body)
        if response.status_code >= 400:
            raise PersonalContextUnavailableError(
                f"personal-context POST /search returned HTTP {response.status_code}: "
                f"{response.text[:200]}"
            )
        try:
            payload = response.json()
            return [PersonalContextSearchHit.from_dict(hit) for hit in payload.get("hits", [])]
        except (ValueError, KeyError, TypeError) as exc:
            raise PersonalContextUnavailableError(
                f"Invalid personal-context search payload: {exc}"
            ) from exc

    def get_projection(
        self,
        name: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> PersonalContextProjection | None:
        """Fetch an evidence-backed projection from GET /projections/{name}, or None if 404."""
        response = self._request("GET", f"/projections/{name}", params=params)
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise PersonalContextUnavailableError(
                f"personal-context GET /projections/{name} returned HTTP {response.status_code}: "
                f"{response.text[:200]}"
            )
        try:
            return PersonalContextProjection.from_dict(response.json())
        except (ValueError, KeyError, TypeError) as exc:
            raise PersonalContextUnavailableError(
                f"Invalid personal-context projection payload: {exc}"
            ) from exc

    def fetch_snapshot(
        self,
        *,
        projection_names: Sequence[str] = ("current_mission",),
        record_sources: Sequence[str] | None = None,
        record_limit: int = 20,
    ) -> PersonalContextSnapshot:
        """Read a provenance-preserving context snapshot, degrading gracefully if unavailable."""
        fetched_at = utc_now()
        projections: dict[str, PersonalContextProjection] = {}
        provenance: list[ContextProvenance] = []
        uncertainty: list[str] = []

        try:
            for name in projection_names:
                projection = self.get_projection(name)
                if projection is None:
                    uncertainty.append(f"Projection '{name}' is not available (404).")
                    continue
                projections[name] = projection
                provenance.extend(projection.to_provenance())
                if not projection.source_record_ids:
                    uncertainty.append(
                        f"Projection '{name}' returned no source_record_ids; "
                        "provenance cannot be verified."
                    )

            records, _ = self.list_records(sources=record_sources, limit=record_limit)
            for record in records:
                if not record.deleted:
                    provenance.append(record.to_provenance())
            if not records and not projections:
                uncertainty.append("personal-context returned no records or projections.")
        except PersonalContextUnavailableError as exc:
            return PersonalContextSnapshot(
                fetched_at=fetched_at,
                available=False,
                uncertainty=[f"personal-context unavailable: {exc}"],
                error=str(exc),
            )

        return PersonalContextSnapshot(
            fetched_at=fetched_at,
            available=True,
            records=records,
            projections=projections,
            provenance=provenance,
            uncertainty=uncertainty,
        )
