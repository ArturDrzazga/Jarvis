"""Testy zapisu rozmów: plik dnia, ukrywanie sekretów i usuwanie starych plików."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from jarvis.conversations import RETENTION_DAYS, ConversationLog
from jarvis.jsonl import read_jsonl
from jarvis.secret_filter import HIDDEN, SecretFilter

NOW = datetime(2026, 12, 29, 23, 59, 58)


def make_log(tmp_path: Path, now: datetime = NOW, secrets: SecretFilter | None = None):
    return ConversationLog(tmp_path, secrets, clock=lambda: now)


def test_turn_is_saved_in_file_of_the_day(tmp_path: Path) -> None:
    make_log(tmp_path).record("voice", "Która godzina?", "Północ.", "ok", "s-1")
    assert read_jsonl(tmp_path / "conversations" / "2026-12-29.jsonl") == [
        {
            "time": "2026-12-29T23:59:58",
            "source": "voice",
            "session_id": "s-1",
            "question": "Która godzina?",
            "answer": "Północ.",
            "outcome": "ok",
        }
    ]


def test_turns_are_appended_and_split_by_day(tmp_path: Path) -> None:
    log = make_log(tmp_path)
    log.record("cli", "raz", "a", "ok", None)
    log.record("telegram", "dwa", "b", "rate_limit", None)
    make_log(tmp_path, NOW + timedelta(seconds=2)).record("cli", "trzy", "c", "ok", None)
    saved = {
        path.name: [entry["question"] for entry in read_jsonl(path)] for path in log.dir.iterdir()
    }
    assert saved == {"2026-12-29.jsonl": ["raz", "dwa"], "2026-12-30.jsonl": ["trzy"]}


def test_secrets_are_hidden_before_saving(tmp_path: Path) -> None:
    log = make_log(tmp_path, secrets=SecretFilter({"kotek"}))
    log.record("cli", "mój kotek", "TEST_TOKEN=abc123", "ok", None)
    [entry] = read_jsonl(log.dir / "2026-12-29.jsonl")
    assert (entry["question"], entry["answer"]) == (f"mój {HIDDEN}", f"TEST_TOKEN={HIDDEN}")


def test_remove_old_keeps_35_days_and_other_files(tmp_path: Path) -> None:
    log = make_log(tmp_path)
    log.dir.mkdir()
    limit = (NOW - timedelta(days=RETENTION_DAYS)).date().isoformat()
    older = (NOW - timedelta(days=RETENTION_DAYS + 1)).date().isoformat()
    kept = {
        f"{limit}.jsonl",
        "2026-12-29.jsonl",
        "notatki.jsonl",
        "2020-13-45.jsonl",
        "2020-01-01.jsonl.bak",
    }
    for name in {*kept, f"{older}.jsonl", "2020-01-01.jsonl"}:
        (log.dir / name).write_text("", encoding="utf-8")
    (log.dir / "2019-01-01.jsonl").mkdir()
    assert log.remove_old() == ["2020-01-01.jsonl", f"{older}.jsonl"]
    assert {path.name for path in log.dir.iterdir()} == {*kept, "2019-01-01.jsonl"}


def test_remove_old_without_directory(tmp_path: Path) -> None:
    assert make_log(tmp_path).remove_old() == []


def test_remove_old_continues_after_locked_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    log = make_log(tmp_path)
    log.dir.mkdir()
    for name in ("2020-01-01.jsonl", "2020-01-02.jsonl"):
        (log.dir / name).write_text("", encoding="utf-8")
    unlink = Path.unlink

    def locked(path: Path, missing_ok: bool = False) -> None:
        if path.name == "2020-01-01.jsonl":
            raise PermissionError("zajęty")
        unlink(path, missing_ok)

    monkeypatch.setattr(Path, "unlink", locked)
    assert log.remove_old() == ["2020-01-02.jsonl"]
    assert "2020-01-01.jsonl" in caplog.text
