"""Testy wczytywania podpowiedzi słownictwa dla rozpoznawania mowy."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from jarvis.voice.hints import HINTS_FILE, load_stt_hints


def load(private_dir: Path, text: str, encoding: str = "utf-8") -> str | None:
    (private_dir / HINTS_FILE).write_text(text, encoding=encoding)
    return load_stt_hints(private_dir)


def test_words_are_joined_in_order(tmp_path: Path) -> None:
    assert load(tmp_path, "Jarvis\nClaude Code\nkończymy\n") == "Jarvis, Claude Code, kończymy"


def test_comments_and_blank_lines_are_skipped(tmp_path: Path) -> None:
    assert load(tmp_path, "# nazwy\n\n  GitHub  # serwis\nC#\n") == "GitHub, C#"


def test_missing_file_means_no_hints(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    assert load_stt_hints(tmp_path) is None
    assert caplog.records == []


@pytest.mark.parametrize("text", ["", "\n  \n", "# tylko komentarz\n"])
def test_file_without_words_means_no_hints(tmp_path: Path, text: str) -> None:
    assert load(tmp_path, text) is None


def test_file_with_bom(tmp_path: Path) -> None:
    assert load(tmp_path, "Jarvis\n", "utf-8-sig") == "Jarvis"


def test_unreadable_file_warns_and_gives_no_hints(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert load(tmp_path, "kończymy\n", "cp1250") is None
    assert "Nie można wczytać podpowiedzi słownictwa" in caplog.text
