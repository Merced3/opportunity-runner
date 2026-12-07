"""VPS-portable runtime configuration for opportunity-runner."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    """Environment-driven runtime configuration."""

    data_dir: Path
    db_path: Path
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Config:
        source = os.environ if env is None else env
        data_dir = Path(source.get("OPPORTUNITY_RUNNER_DATA_DIR", "data"))
        db_override = source.get("OPPORTUNITY_RUNNER_DB_PATH")
        db_path = Path(db_override) if db_override else data_dir / "opportunity_runner.db"
        log_level = source.get("OPPORTUNITY_RUNNER_LOG_LEVEL", "INFO").upper()
        return cls(
            data_dir=data_dir,
            db_path=db_path,
            log_level=log_level,
        )
