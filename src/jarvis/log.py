"""Logowanie Jarvisa do pliku `jarvis.log` z rotacją."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "jarvis"
LOG_FILE_NAME = "jarvis.log"
MAX_BYTES = 1_000_000
BACKUP_COUNT = 5
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def setup_logging(
    log_dir: Path,
    level: str = "INFO",
    max_bytes: int = MAX_BYTES,
    backup_count: int = BACKUP_COUNT,
) -> Path:
    """Skieruj logger `jarvis` do `log_dir/jarvis.log` z rotacją i zwróć ścieżkę pliku.

    Tworzy katalog, jeśli go brak. Ponowne wywołanie zastępuje poprzedni
    handler plikowy (bez dublowania wpisów).
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / LOG_FILE_NAME
    logger = logging.getLogger(LOGGER_NAME)
    close_logging()
    handler = RotatingFileHandler(
        log_file, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    logger.addHandler(handler)
    logger.setLevel(level)
    return log_file


def close_logging() -> None:
    """Odłącz i zamknij handlery plikowe loggera `jarvis`."""
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        if isinstance(handler, RotatingFileHandler):
            logger.removeHandler(handler)
            handler.close()
