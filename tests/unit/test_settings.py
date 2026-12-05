"""Settings from the environment fail fast and never leak values (AC-16).

``Settings.from_env(environ)``:

- ``DATABASE_URL`` is required, no default; missing, empty or whitespace only -> ``ConfigError``
  whose message names the variable;
- ``DB_POOL_SIZE``: positive integer, default 10; ``LOG_LEVEL``: DEBUG, INFO, WARNING or ERROR,
  default INFO (only when the variable is absent); any other value, including an empty or
  whitespace-only one -> ``ConfigError`` naming the variable (never silently ignored);
- an error message never contains the value itself (it may be a secret).

``create_app`` (the Uvicorn factory) refuses to start without ``DATABASE_URL``, and
``configure_logging`` sends ``firm_payments`` logs at the configured level to stderr in
``LOG_FORMAT``.
"""

import logging
import re
from collections.abc import Iterator

import pytest

from firm_payments.infrastructure.config import ConfigError, Settings
from firm_payments.main import configure_logging, create_app

URL = "postgresql+psycopg://app:Zq9SecretPassword@db:5432/firm_payments"
"""A database URL with a recognisable password that must never appear in an error."""


# --- valid environments ---------------------------------------------------------------------


def test_only_database_url_given_uses_the_documented_defaults() -> None:
    """AC-16: optional settings default to pool size 10 and level INFO."""
    assert Settings.from_env({"DATABASE_URL": URL}) == Settings(URL, 10, "INFO")


@pytest.mark.parametrize(
    ("pool_size", "log_level", "expected"),
    [
        pytest.param("1", "DEBUG", Settings(URL, 1, "DEBUG"), id="smallest pool, DEBUG"),
        pytest.param("25", "WARNING", Settings(URL, 25, "WARNING"), id="25, WARNING"),
        pytest.param("10", "ERROR", Settings(URL, 10, "ERROR"), id="10, ERROR"),
        pytest.param("3", "INFO", Settings(URL, 3, "INFO"), id="3, INFO"),
    ],
)
def test_explicit_optional_settings_are_used(
    pool_size: str, log_level: str, expected: Settings
) -> None:
    environ = {"DATABASE_URL": URL, "DB_POOL_SIZE": pool_size, "LOG_LEVEL": log_level}

    assert Settings.from_env(environ) == expected


def test_unrelated_variables_are_ignored() -> None:
    """Only the documented variables are read."""
    environ = {"DATABASE_URL": URL, "PATH": "/usr/bin", "LOG_FORMAT": "x"}

    assert Settings.from_env(environ) == Settings(URL, 10, "INFO")


# --- invalid environments -------------------------------------------------------------------


@pytest.mark.parametrize(
    "environ",
    [
        pytest.param({}, id="missing"),
        pytest.param({"DATABASE_URL": ""}, id="empty"),
        pytest.param({"DATABASE_URL": "   \t"}, id="whitespace only"),
        pytest.param({"DB_POOL_SIZE": "5", "LOG_LEVEL": "INFO"}, id="missing, others set"),
    ],
)
def test_missing_or_blank_database_url_fails_naming_the_variable(environ: dict[str, str]) -> None:
    """AC-16: no usable ``DATABASE_URL`` -> ``ConfigError`` naming it."""
    with pytest.raises(ConfigError, match="DATABASE_URL"):
        Settings.from_env(environ)


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        pytest.param("DB_POOL_SIZE", "0", id="pool size zero"),
        pytest.param("DB_POOL_SIZE", "-1", id="pool size negative"),
        pytest.param("DB_POOL_SIZE", "abc", id="pool size not a number"),
        pytest.param("DB_POOL_SIZE", "1.5", id="pool size not an integer"),
        pytest.param("LOG_LEVEL", "TRACE", id="unknown level"),
        pytest.param("LOG_LEVEL", "CRITICAL", id="level not in the allowed list"),
        pytest.param("DB_POOL_SIZE", "", id="pool size empty"),
        pytest.param("DB_POOL_SIZE", "  ", id="pool size whitespace only"),
        pytest.param("LOG_LEVEL", "", id="level empty"),
        pytest.param("LOG_LEVEL", "  ", id="level whitespace only"),
    ],
)
def test_invalid_optional_value_fails_naming_the_variable_but_not_the_value(
    variable: str, value: str
) -> None:
    """An invalid optional value is an error naming the variable; the message does not repeat
    the value or the database URL. An empty or whitespace-only value is an error too, not the
    default: the service must not start."""
    environ = {"DATABASE_URL": URL, variable: value}

    with pytest.raises(ConfigError, match=re.escape(variable)) as raised:
        Settings.from_env(environ)

    message = str(raised.value)
    assert "Zq9SecretPassword" not in message
    assert URL not in message
    if len(value) >= 3:  # short values like "0" may occur in any fixed text
        assert value not in message


# --- the Uvicorn factory refuses to start ---------------------------------------------------


def test_service_refuses_to_start_without_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-16: ``create_app`` reads ``os.environ``; without ``DATABASE_URL`` it raises
    ``ConfigError`` naming the variable instead of building an application."""
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(ConfigError, match="DATABASE_URL"):
        create_app()


# --- logging configuration ------------------------------------------------------------------


@pytest.fixture
def restored_logging() -> Iterator[None]:
    """Restore handlers, level and propagation of the ``firm_payments`` and root loggers."""
    loggers = [logging.getLogger("firm_payments"), logging.getLogger()]
    saved = [(lg, list(lg.handlers), lg.level, lg.propagate) for lg in loggers]
    yield
    for lg, handlers, level, propagate in saved:
        for handler in lg.handlers:
            if handler not in handlers:
                lg.removeHandler(handler)
        for handler in handlers:
            if handler not in lg.handlers:
                lg.addHandler(handler)
        lg.setLevel(level)
        lg.propagate = propagate


def test_service_logs_at_the_configured_level_and_above_to_stderr_in_the_log_format(
    restored_logging: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """With ``LOG_LEVEL=WARNING`` an INFO line of the service is suppressed and a WARNING line
    reaches stderr as ``<time> WARNING <logger> <message>``."""
    # Given logging configured at WARNING
    configure_logging("WARNING")
    service_logger = logging.getLogger("firm_payments.requests")

    # When the service logs below and at that level
    service_logger.info("below-threshold-line")
    service_logger.warning("at-threshold-line")

    # Then only the WARNING line is written to stderr, in the documented format
    output = capsys.readouterr()
    assert "below-threshold-line" not in output.err + output.out
    lines = [line for line in output.err.splitlines() if "at-threshold-line" in line]
    assert len(lines) == 1
    assert re.fullmatch(
        r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} WARNING firm_payments\.requests "
        r"at-threshold-line",
        lines[0],
    )
