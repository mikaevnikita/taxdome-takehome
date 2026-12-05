"""Composition root, the only module that sees every layer; Uvicorn factory ``create_app``."""

import logging
import os
from functools import partial
from typing import Final

from fastapi import FastAPI

from firm_payments.application.make_bulk_payment import MakeBulkPayment
from firm_payments.infrastructure.config import Settings
from firm_payments.infrastructure.db import check_database, create_db_engine
from firm_payments.infrastructure.unit_of_work import SqlUnitOfWork
from firm_payments.interface.routes import build_http_app


def build_app(settings: Settings) -> FastAPI:
    """Wire engine, unit of work and routes; the pool is disposed on shutdown."""
    engine = create_db_engine(settings)
    return build_http_app(
        MakeBulkPayment(partial(SqlUnitOfWork, engine)),
        partial(check_database, engine),
        on_shutdown=engine.dispose,
    )


LOG_FORMAT: Final = "%(asctime)s %(levelname)s %(name)s %(message)s"


def configure_logging(log_level: str) -> None:
    """Send ``firm_payments`` logs to stderr.

    Called by ``create_app`` only, so tests keep their own log capture. Uvicorn attaches no root
    handler, so propagation does not print a line twice.
    """
    handler = logging.StreamHandler()  # stderr
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    service_logger = logging.getLogger("firm_payments")
    service_logger.addHandler(handler)
    service_logger.setLevel(log_level)


def create_app() -> FastAPI:
    """Uvicorn factory; raises ``ConfigError`` when required configuration is missing."""
    settings = Settings.from_env(os.environ)
    configure_logging(settings.log_level)
    return build_app(settings)
