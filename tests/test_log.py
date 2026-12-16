"""Testy logowania (`jarvis.log`)."""

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest

from jarvis.log import LOG_FILE_NAME, LOGGER_NAME, close_logging, setup_logging


@pytest.fixture(autouse=True)
def _cleanup() -> Iterator[None]:
    yield
    close_logging()
    logging.getLogger(LOGGER_NAME).setLevel(logging.NOTSET)


def _flush() -> None:
    for handler in logging.getLogger(LOGGER_NAME).handlers:
        handler.flush()


def test_writes_to_jarvis_log_in_log_dir(tmp_path: Path) -> None:
    log_dir = tmp_path / "logs" / "nested"
    log_file = setup_logging(log_dir)
    logging.getLogger("jarvis.test").info("zażółć gęślą jaźń")
    _flush()
    assert log_file == log_dir / LOG_FILE_NAME
    content = log_file.read_text(encoding="utf-8")
    assert "INFO jarvis.test: zażółć gęślą jaźń" in content


def test_respects_log_level(tmp_path: Path) -> None:
    log_file = setup_logging(tmp_path, level="WARNING")
    logger = logging.getLogger(LOGGER_NAME)
    logger.info("ukryty")
    logger.warning("widoczny")
    _flush()
    content = log_file.read_text(encoding="utf-8")
    assert "widoczny" in content
    assert "ukryty" not in content


def test_rotates_when_file_exceeds_max_bytes(tmp_path: Path) -> None:
    setup_logging(tmp_path, max_bytes=200, backup_count=2)
    logger = logging.getLogger(LOGGER_NAME)
    for i in range(50):
        logger.info("wpis numer %d z odrobiną tekstu", i)
    _flush()
    assert (tmp_path / LOG_FILE_NAME).exists()
    assert (tmp_path / f"{LOG_FILE_NAME}.1").exists()
    assert (tmp_path / f"{LOG_FILE_NAME}.2").exists()
    assert not (tmp_path / f"{LOG_FILE_NAME}.3").exists()


def test_repeated_setup_does_not_duplicate_entries(tmp_path: Path) -> None:
    setup_logging(tmp_path)
    log_file = setup_logging(tmp_path)
    logging.getLogger(LOGGER_NAME).info("jeden raz")
    _flush()
    assert log_file.read_text(encoding="utf-8").count("jeden raz") == 1
    file_handlers = [
        h for h in logging.getLogger(LOGGER_NAME).handlers if isinstance(h, logging.FileHandler)
    ]
    assert len(file_handlers) == 1
