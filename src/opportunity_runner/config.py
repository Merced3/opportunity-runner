"""VPS-portable runtime configuration for opportunity-runner."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


def _optional_str(source: Mapping[str, str], key: str) -> str | None:
    value = source.get(key)
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


@dataclass(frozen=True)
class Config:
    """Environment-driven runtime configuration."""

    data_dir: Path
    db_path: Path
    log_level: str = "INFO"
    observer_api_url: str = "http://127.0.0.1:8765"
    observer_source_type: str | None = None
    observer_source_id: str | None = None
    observer_poll_limit: int = 100
    personal_context_api_url: str = "http://127.0.0.1:8770"
    personal_context_token: str | None = None
    intake_interval_s: float = 300.0
    http_timeout_s: float = 10.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        source = os.environ if env is None else env
        data_dir = Path(source.get("OPPORTUNITY_RUNNER_DATA_DIR", "data"))
        db_override = _optional_str(source, "OPPORTUNITY_RUNNER_DB_PATH")
        db_path = Path(db_override) if db_override else data_dir / "opportunity_runner.db"
        log_level = source.get("OPPORTUNITY_RUNNER_LOG_LEVEL", "INFO").upper()
        observer_api_url = source.get("OBSERVER_API_URL", "http://127.0.0.1:8765").rstrip("/")
        personal_context_api_url = source.get(
            "PERSONAL_CONTEXT_API_URL",
            "http://127.0.0.1:8770",
        ).rstrip("/")
        return cls(
            data_dir=data_dir,
            db_path=db_path,
            log_level=log_level,
            observer_api_url=observer_api_url,
            observer_source_type=_optional_str(source, "OBSERVER_SOURCE_TYPE"),
            observer_source_id=_optional_str(source, "OBSERVER_SOURCE_ID"),
            observer_poll_limit=int(source.get("OBSERVER_POLL_LIMIT", "100")),
            personal_context_api_url=personal_context_api_url,
            personal_context_token=_optional_str(source, "PERSONAL_CONTEXT_TOKEN"),
            intake_interval_s=float(source.get("OPPORTUNITY_RUNNER_INTAKE_INTERVAL_S", "300")),
            http_timeout_s=float(source.get("OPPORTUNITY_RUNNER_HTTP_TIMEOUT_S", "10")),
        )
