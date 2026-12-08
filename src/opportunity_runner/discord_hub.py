"""HTTP client and callback signature verification for discord-hub.

Never imports a Discord library or holds a Discord bot token; all Discord I/O
flows through discord-hub's documented HTTP API.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Sequence
from typing import Any

import httpx


class DiscordHubError(RuntimeError):
    """Raised when a discord-hub API call fails or returns an error status."""


def compute_hub_signature(token: str, timestamp: str, raw_body: bytes) -> str:
    """Compute the hex HMAC-SHA256 signature for a discord-hub callback."""
    message = f"{timestamp}.".encode() + raw_body
    return hmac.new(token.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_hub_signature(
    *,
    token: str,
    timestamp: str | None,
    signature: str | None,
    raw_body: bytes,
    max_age_s: float = 300.0,
    now: float | None = None,
) -> bool:
    """Verify X-Discord-Hub-Timestamp and X-Discord-Hub-Signature on raw bytes.

    Rejects missing headers, timestamps older/newer than *max_age_s* (default
    5 minutes), and mismatched HMAC-SHA256 digests using constant-time compare.
    """
    if not token or not timestamp or not signature:
        return False
    try:
        ts_val = float(timestamp)
    except ValueError:
        return False

    current = time.time() if now is None else now
    if abs(current - ts_val) > max_age_s:
        return False

    provided = signature.strip()
    for prefix in ("v1=", "sha256="):
        if provided.startswith(prefix):
            provided = provided[len(prefix) :]
            break

    expected = compute_hub_signature(token, timestamp, raw_body)
    return hmac.compare_digest(expected, provided)


class DiscordHubClient:
    """Thin HTTP client for discord-hub's REST API."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8100",
        *,
        token: str | None = None,
        timeout_s: float = 30.0,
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

    def __enter__(self) -> DiscordHubClient:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        if not self._token:
            return {}
        return {"Authorization": f"Bearer {self._token}"}

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        url = path if self._client.base_url else f"{self.base_url}{path}"
        headers = dict(kwargs.pop("headers", {}) or {})
        headers.update(self._headers())
        try:
            response = self._client.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise DiscordHubError(f"discord-hub {method} {path} failed: {exc}") from exc
        if response.status_code >= 400:
            raise DiscordHubError(
                f"discord-hub {method} {path} returned HTTP {response.status_code}: "
                f"{response.text[:200]}"
            )
        return response

    def health(self) -> dict[str, Any]:
        """Check discord-hub liveness via GET /health."""
        response = self._request("GET", "/health")
        return dict(response.json())

    def register_channel(
        self,
        channel_id: str,
        callback_url: str,
        *,
        display_name: str = "Opportunity Runner",
        avatar_url: str | None = None,
    ) -> dict[str, Any]:
        """Register a channel with discord-hub via POST /registrations."""
        payload: dict[str, Any] = {
            "channel_id": channel_id,
            "callback_url": callback_url,
            "display_name": display_name,
        }
        if avatar_url:
            payload["avatar_url"] = avatar_url
        response = self._request("POST", "/registrations", json=payload)
        return dict(response.json()) if response.content else {}

    def unregister_channel(self, channel_id: str) -> None:
        """Release a channel registration via DELETE /registrations/{channel_id}."""
        self._request("DELETE", f"/registrations/{channel_id}")

    def declare_commands(
        self,
        callback_url: str,
        commands: Sequence[dict[str, Any]],
    ) -> dict[str, Any]:
        """Declare slash commands via PUT /commands (idempotent)."""
        payload = {
            "callback_url": callback_url,
            "commands": list(commands),
        }
        response = self._request("PUT", "/commands", json=payload)
        return dict(response.json()) if response.content else {}

    def send_message(
        self,
        channel_id: str,
        text: str,
        *,
        reply_to_message_id: str | None = None,
    ) -> str:
        """Send a text message via POST /messages and return the created message ID."""
        payload: dict[str, Any] = {
            "channel_id": channel_id,
            "text": text,
        }
        if reply_to_message_id:
            payload["reply_to_message_id"] = reply_to_message_id
        response = self._request("POST", "/messages", json=payload)
        data = response.json()
        return str(data["id"])


class DiscordHubReviewTransport:
    """Channel-agnostic ReviewTransport implementation backed by DiscordHubClient."""

    def __init__(self, client: DiscordHubClient, channel_id: str) -> None:
        self.client = client
        self.channel_id = channel_id

    def send_review_item(self, text: str, *, reply_to_id: str | None = None) -> str:
        return self.client.send_message(
            self.channel_id,
            text,
            reply_to_message_id=reply_to_id,
        )
