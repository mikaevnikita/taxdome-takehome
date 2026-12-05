"""Settings from the environment: ``DATABASE_URL`` has no default; invalid values fail start-up."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

DEFAULT_DB_POOL_SIZE: Final = 10
DEFAULT_LOG_LEVEL: Final = "INFO"
LOG_LEVELS: Final = frozenset({"DEBUG", "INFO", "WARNING", "ERROR"})


class ConfigError(Exception):
    """Names the bad variable, never its value (it may be a secret)."""


@dataclass(frozen=True, slots=True)
class Settings:
    database_url: str
    db_pool_size: int
    log_level: str

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "Settings":
        database_url = environ.get("DATABASE_URL", "").strip()
        if not database_url:
            raise ConfigError("DATABASE_URL is required and must not be empty.")
        pool_size = environ.get("DB_POOL_SIZE", str(DEFAULT_DB_POOL_SIZE))
        if not re.fullmatch(r"[1-9][0-9]*", pool_size):
            raise ConfigError("DB_POOL_SIZE must be a positive integer.")
        log_level = environ.get("LOG_LEVEL", DEFAULT_LOG_LEVEL)
        if log_level not in LOG_LEVELS:
            raise ConfigError(f"LOG_LEVEL must be one of {', '.join(sorted(LOG_LEVELS))}.")
        return cls(database_url=database_url, db_pool_size=int(pool_size), log_level=log_level)
