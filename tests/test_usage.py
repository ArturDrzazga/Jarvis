"""Testy licznika wywołań modelu (`usage.jsonl`)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from jarvis.usage import USAGE_FILE_NAME, UsageLog

FIXED = datetime(2026, 12, 16, 10, 30, 5, tzinfo=UTC)


def test_record_writes_json_line(tmp_path: Path) -> None:
    usage = UsageLog(tmp_path / "logs", clock=lambda: FIXED)
    usage.record("jarvis", 1234, "ok", session_id="s-1")
    lines = (tmp_path / "logs" / USAGE_FILE_NAME).read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in lines] == [
        {
            "time": "2026-12-16T10:30:05+00:00",
            "component": "jarvis",
            "session_id": "s-1",
            "task_id": None,
            "duration_ms": 1234,
            "outcome": "ok",
        }
    ]


def test_records_are_appended(tmp_path: Path) -> None:
    usage = UsageLog(tmp_path, clock=lambda: FIXED)
    usage.record("jarvis", 1, "ok", session_id="s-1")
    usage.record("friday", 2, "rate_limit", task_id="T-0001")
    entries = UsageLog(tmp_path).read()
    assert [(e["component"], e["outcome"]) for e in entries] == [
        ("jarvis", "ok"),
        ("friday", "rate_limit"),
    ]
    assert entries[1]["task_id"] == "T-0001"
    assert entries[1]["session_id"] is None


def test_read_missing_file(tmp_path: Path) -> None:
    assert UsageLog(tmp_path / "brak").read() == []


@pytest.mark.parametrize(
    "broken", [b'{"component": "jar', b"\xff\xfe", b"[1, 2]", b"null"], ids=repr
)
def test_read_skips_broken_line_with_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, broken: bytes
) -> None:
    usage = UsageLog(tmp_path)
    usage.record("jarvis", 1, "ok")
    with usage.path.open("ab") as file:
        file.write(broken + b"\n")
    usage.record("friday", 2, "ok")

    with caplog.at_level("WARNING", logger="jarvis"):
        entries = usage.read()

    assert [entry["component"] for entry in entries] == ["jarvis", "friday"]
    assert "[2]" in caplog.text


def test_entry_after_torn_line_is_kept(tmp_path: Path) -> None:
    usage = UsageLog(tmp_path)
    usage.record("jarvis", 1, "ok")
    with usage.path.open("ab") as file:
        file.write(b'{"component": "jar')
    usage.record("friday", 2, "ok")
    assert [entry["component"] for entry in usage.read()] == ["jarvis", "friday"]


def test_recent_counts_today_and_seven_days(tmp_path: Path) -> None:
    for days, component, outcome in [
        (7, "friday", "ok"),  # za stary
        (6, "friday", "ok"),
        (1, "jarvis", "rate_limit"),
        (0, "jarvis", "ok"),
        (0, "report", "ok"),
    ]:
        moment = FIXED - timedelta(days=days)
        UsageLog(tmp_path, clock=lambda moment=moment: moment).record(component, 1, outcome)

    assert UsageLog(tmp_path, clock=lambda: FIXED).recent() == {
        "today": {
            "calls": 2,
            "by_component": {"jarvis": 1, "report": 1},
            "by_outcome": {"ok": 2},
        },
        "week": {
            "calls": 4,
            "by_component": {"friday": 1, "jarvis": 2, "report": 1},
            "by_outcome": {"ok": 3, "rate_limit": 1},
        },
    }


def test_recent_skips_entry_without_time(tmp_path: Path) -> None:
    usage = UsageLog(tmp_path, clock=lambda: FIXED)
    usage.path.write_text('{"component": "jarvis"}\n', encoding="utf-8")
    empty = {"calls": 0, "by_component": {}, "by_outcome": {}}
    assert usage.recent() == {"today": empty, "week": empty}


def test_default_clock_has_timezone(tmp_path: Path) -> None:
    entry = UsageLog(tmp_path).record("jarvis", 0, "ok")
    assert datetime.fromisoformat(str(entry["time"])).tzinfo is not None
