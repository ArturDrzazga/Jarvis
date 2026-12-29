"""Logowanie Jarvisa do pliku z rotacją (usługa: `jarvis.log`, bot: `telegram.log`)."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "jarvis"
LOG_FILE_NAME = "jarvis.log"
TELEGRAM_LOG_FILE_NAME = "telegram.log"
MAX_BYTES = 1_000_000
BACKUP_COUNT = 5
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def setup_logging(
    log_dir: Path,
    level: str = "INFO",
    max_bytes: int = MAX_BYTES,
    backup_count: int = BACKUP_COUNT,
    file_name: str = LOG_FILE_NAME,
) -> Path:
    """Skieruj logger `jarvis` do `log_dir/file_name` z rotacją i zwróć ścieżkę pliku.

    Każdy proces potrzebuje własnego pliku: na Windows rotacja nie zmieni nazwy pliku
    otwartego przez inny proces.

    Tworzy katalog, jeśli go brak. Ponowne wywołanie zastępuje poprzedni
    handler plikowy (bez dublowania wpisów).
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / file_name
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
