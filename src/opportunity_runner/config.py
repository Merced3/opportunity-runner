"""VPS-portable runtime configuration for opportunity-runner."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from opportunity_runner.constraints import HardConstraints


def _optional_str(source: Mapping[str, str], key: str) -> str | None:
    value = source.get(key)
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _optional_float(source: Mapping[str, str], key: str) -> float | None:
    raw = _optional_str(source, key)
    return float(raw) if raw is not None else None


def _optional_csv(source: Mapping[str, str], key: str) -> tuple[str, ...]:
    raw = _optional_str(source, key)
    if raw is None:
        return ()
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _optional_bool(source: Mapping[str, str], key: str, *, default: bool = False) -> bool:
    value = source.get(key)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    """Environment-driven runtime configuration."""

    data_dir: Path
    db_path: Path
    artifacts_dir: Path | None = None
    log_level: str = "INFO"
    observer_api_url: str = "http://127.0.0.1:8765"
    observer_source_type: str | None = None
    observer_source_id: str | None = None
    observer_poll_limit: int = 100
    personal_context_api_url: str = "http://127.0.0.1:8770"
    personal_context_token: str | None = None
    intake_interval_s: float = 300.0
    http_timeout_s: float = 10.0
    discord_hub_url: str = "http://127.0.0.1:8100"
    discord_hub_token: str | None = None
    discord_review_channel_id: str | None = None
    discord_avatar_url: str | None = None
    discord_callback_url: str | None = None
    discord_callback_host: str = "127.0.0.1"
    discord_callback_port: int = 8780
    review_max_per_cycle: int = 3
    review_max_per_day: int = 10
    review_min_score: float = 0.55
    review_cooldown_s: float = 3600.0
    autonomous_execution: bool = False
    execution_enabled: bool = False
    execution_webhook_timeout_s: float = 15.0
    home_city: str | None = None
    home_state: str | None = None
    home_country: str | None = None
    radius_miles: float | None = None
    allow_remote: bool = True
    remote_only: bool = False
    exclude_keywords: tuple[str, ...] = ()
    exclude_countries: tuple[str, ...] = ()
    llm_api_url: str = "https://api.openai.com/v1"
    llm_api_key: str | None = None
    llm_model: str = "gpt-4o-mini"
    llm_timeout_s: float = 30.0

    @property
    def resolved_artifacts_dir(self) -> Path:
        return self.artifacts_dir if self.artifacts_dir is not None else self.data_dir / "artifacts"

    @property
    def hard_constraints(self) -> HardConstraints:
        return HardConstraints(
            home_city=self.home_city,
            home_state=self.home_state,
            home_country=self.home_country,
            radius_miles=self.radius_miles,
            allow_remote=self.allow_remote,
            remote_only=self.remote_only,
            exclude_keywords=self.exclude_keywords,
            exclude_countries=self.exclude_countries,
        )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        source = os.environ if env is None else env
        data_dir = Path(source.get("OPPORTUNITY_RUNNER_DATA_DIR", "data"))
        db_override = _optional_str(source, "OPPORTUNITY_RUNNER_DB_PATH")
        db_path = Path(db_override) if db_override else data_dir / "opportunity_runner.db"
        artifacts_override = _optional_str(source, "OPPORTUNITY_RUNNER_ARTIFACTS_DIR")
        artifacts_dir = Path(artifacts_override) if artifacts_override else data_dir / "artifacts"
        log_level = source.get("OPPORTUNITY_RUNNER_LOG_LEVEL", "INFO").upper()
        observer_api_url = source.get("OBSERVER_API_URL", "http://127.0.0.1:8765").rstrip("/")
        personal_context_api_url = source.get(
            "PERSONAL_CONTEXT_API_URL",
            "http://127.0.0.1:8770",
        ).rstrip("/")
        discord_hub_url = (
            _optional_str(source, "DISCORD_HUB_URL")
            or _optional_str(source, "DISCORD_HUB_API_URL")
            or "http://127.0.0.1:8100"
        ).rstrip("/")
        return cls(
            data_dir=data_dir,
            db_path=db_path,
            artifacts_dir=artifacts_dir,
            log_level=log_level,
            observer_api_url=observer_api_url,
            observer_source_type=_optional_str(source, "OBSERVER_SOURCE_TYPE"),
            observer_source_id=_optional_str(source, "OBSERVER_SOURCE_ID"),
            observer_poll_limit=int(source.get("OBSERVER_POLL_LIMIT", "100")),
            personal_context_api_url=personal_context_api_url,
            personal_context_token=_optional_str(source, "PERSONAL_CONTEXT_TOKEN"),
            intake_interval_s=float(source.get("OPPORTUNITY_RUNNER_INTAKE_INTERVAL_S", "300")),
            http_timeout_s=float(source.get("OPPORTUNITY_RUNNER_HTTP_TIMEOUT_S", "10")),
            discord_hub_url=discord_hub_url,
            discord_hub_token=_optional_str(source, "DISCORD_HUB_TOKEN"),
            discord_review_channel_id=_optional_str(source, "DISCORD_REVIEW_CHANNEL_ID"),
            discord_avatar_url=_optional_str(source, "DISCORD_AVATAR_URL"),
            discord_callback_url=_optional_str(source, "DISCORD_CALLBACK_URL"),
            discord_callback_host=source.get("DISCORD_CALLBACK_HOST", "127.0.0.1"),
            discord_callback_port=int(source.get("DISCORD_CALLBACK_PORT", "8780")),
            review_max_per_cycle=int(source.get("OPPORTUNITY_RUNNER_REVIEW_MAX_PER_CYCLE", "3")),
            review_max_per_day=int(source.get("OPPORTUNITY_RUNNER_REVIEW_MAX_PER_DAY", "10")),
            review_min_score=float(source.get("OPPORTUNITY_RUNNER_REVIEW_MIN_SCORE", "0.55")),
            review_cooldown_s=float(source.get("OPPORTUNITY_RUNNER_REVIEW_COOLDOWN_S", "3600")),
            autonomous_execution=_optional_bool(
                source, "OPPORTUNITY_RUNNER_AUTONOMOUS_EXECUTION", default=False
            ),
            execution_enabled=_optional_bool(
                source, "OPPORTUNITY_RUNNER_EXECUTION_ENABLED", default=False
            ),
            execution_webhook_timeout_s=float(
                source.get("OPPORTUNITY_RUNNER_EXECUTION_WEBHOOK_TIMEOUT_S", "15")
            ),
            home_city=_optional_str(source, "OPPORTUNITY_RUNNER_HOME_CITY"),
            home_state=_optional_str(source, "OPPORTUNITY_RUNNER_HOME_STATE"),
            home_country=_optional_str(source, "OPPORTUNITY_RUNNER_HOME_COUNTRY"),
            radius_miles=_optional_float(source, "OPPORTUNITY_RUNNER_RADIUS_MILES"),
            allow_remote=_optional_bool(
                source, "OPPORTUNITY_RUNNER_ALLOW_REMOTE", default=True
            ),
            remote_only=_optional_bool(
                source, "OPPORTUNITY_RUNNER_REMOTE_ONLY", default=False
            ),
            exclude_keywords=_optional_csv(source, "OPPORTUNITY_RUNNER_EXCLUDE_KEYWORDS"),
            exclude_countries=_optional_csv(source, "OPPORTUNITY_RUNNER_EXCLUDE_COUNTRIES"),
            llm_api_url=(
                _optional_str(source, "OPPORTUNITY_RUNNER_LLM_API_URL")
                or "https://api.openai.com/v1"
            ).rstrip("/"),
            llm_api_key=(
                _optional_str(source, "OPPORTUNITY_RUNNER_LLM_API_KEY")
                or _optional_str(source, "OPENAI_API_KEY")
            ),
            llm_model=_optional_str(source, "OPPORTUNITY_RUNNER_LLM_MODEL") or "gpt-4o-mini",
            llm_timeout_s=float(source.get("OPPORTUNITY_RUNNER_LLM_TIMEOUT_S", "30")),
        )
