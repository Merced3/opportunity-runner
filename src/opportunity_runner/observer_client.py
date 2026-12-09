"""Read-only HTTP client for Observer's v1 consumer API."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx


class ObserverUnavailableError(RuntimeError):
    """Raised when Observer cannot be reached or returns an error response."""


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    return datetime.fromisoformat(normalized)


@dataclass(frozen=True)
class ObserverObservation:
    """Normalized observation record from Observer's v1 API."""

    seq: int
    id: str
    source_type: str
    source_id: str
    external_id: str
    canonical_url: str
    observed_at: datetime
    title: str
    raw_content: str
    content_hash: str
    published_at: datetime | None = None
    summary: str | None = None
    location: dict[str, Any] | None = None
    provenance: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ObserverObservation:
        observed_at = _parse_datetime(data["observed_at"])
        if observed_at is None:
            raise ValueError("Observation is missing observed_at")
        raw_location = data.get("location")
        location = dict(raw_location) if isinstance(raw_location, dict) else None
        raw_summary = data.get("summary")
        summary = str(raw_summary) if raw_summary is not None else None
        return cls(
            seq=int(data["seq"]),
            id=str(data["id"]),
            source_type=str(data.get("source_type", "")),
            source_id=str(data.get("source_id", "")),
            external_id=str(data.get("external_id", "")),
            canonical_url=str(data.get("canonical_url", "")),
            observed_at=observed_at,
            published_at=_parse_datetime(data.get("published_at")),
            title=str(data.get("title", "")),
            raw_content=str(data.get("raw_content", "")),
            content_hash=str(data.get("content_hash", "")),
            summary=summary,
            location=location,
            provenance=dict(data.get("provenance") or {}),
        )


@dataclass(frozen=True)
class ObservationPage:
    """A single page of sequenced observations from GET /v1/observations."""

    items: list[ObserverObservation]
    next_cursor: int | None
    has_more: bool


class ObserverClient:
    """Cursor-based, read-only HTTP client for Observer's v1 API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8765",
        *,
        timeout_s: float = 10.0,
        http_client: httpx.Client | None = None,
    ) -> None:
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

    def __enter__(self) -> ObserverClient:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        url = path if self._client.base_url else f"{self.base_url}{path}"
        try:
            response = self._client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise ObserverUnavailableError(f"Observer request failed: {exc}") from exc
        return response

    def fetch_observations(
        self,
        *,
        after_seq: int | None = None,
        since: datetime | None = None,
        source_type: str | None = None,
        source_id: str | None = None,
        limit: int = 100,
    ) -> ObservationPage:
        """Fetch a page of observations strictly ordered by seq ASC."""
        params: dict[str, Any] = {"limit": limit}
        if after_seq is not None:
            params["after_seq"] = after_seq
        if since is not None:
            params["since"] = since.isoformat()
        if source_type is not None:
            params["source_type"] = source_type
        if source_id is not None:
            params["source_id"] = source_id

        response = self._request("GET", "/v1/observations", params=params)
        if response.status_code >= 400:
            raise ObserverUnavailableError(
                f"Observer GET /v1/observations returned HTTP {response.status_code}: "
                f"{response.text[:200]}"
            )
        try:
            payload = response.json()
            items = [ObserverObservation.from_dict(item) for item in payload.get("items", [])]
            next_cursor_raw = payload.get("next_cursor")
            next_cursor = int(next_cursor_raw) if next_cursor_raw is not None else None
            has_more = bool(payload.get("has_more", False))
        except (ValueError, KeyError, TypeError) as exc:
            raise ObserverUnavailableError(f"Invalid Observer response payload: {exc}") from exc

        return ObservationPage(items=items, next_cursor=next_cursor, has_more=has_more)

    def get_observation(self, observation_id: str) -> ObserverObservation | None:
        """Fetch a single observation by deterministic ID, or None if 404."""
        response = self._request("GET", f"/v1/observations/{observation_id}")
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise ObserverUnavailableError(
                f"Observer GET /v1/observations/{observation_id} returned HTTP "
                f"{response.status_code}: {response.text[:200]}"
            )
        try:
            return ObserverObservation.from_dict(response.json())
        except (ValueError, KeyError, TypeError) as exc:
            raise ObserverUnavailableError(f"Invalid Observer observation payload: {exc}") from exc

    def health(self) -> dict[str, Any]:
        """Fetch Observer operational health from GET /health."""
        response = self._request("GET", "/health")
        if response.status_code >= 400:
            raise ObserverUnavailableError(
                f"Observer GET /health returned HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise ObserverUnavailableError(f"Invalid Observer health payload: {exc}") from exc
        if not isinstance(data, dict):
            raise ObserverUnavailableError("Observer health payload must be a JSON object")
        return data
