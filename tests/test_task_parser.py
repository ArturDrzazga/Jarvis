"""Testy modelu zadania i parsera notatki."""

import re
from datetime import date
from pathlib import Path

import pytest

from jarvis.tasks import (
    ALLOWED_TRANSITIONS,
    PRIORITIES,
    SECTIONS,
    STATUSES,
    Task,
    TaskFormatError,
    parse_task,
    read_task,
    serialize_task,
)

DOC = Path(__file__).resolve().parents[1] / "docs" / "task-format.md"

MINIMAL = """---
id: T-0007
title: Krótkie zadanie
status: todo
created: 2026-12-16
updated: 2026-12-16
---
"""


def make_task(**changes: object) -> Task:
    """Pełne zadanie testowe z możliwością nadpisania pól."""
    values: dict[str, object] = {
        "id": "T-0042",
        "title": "Zadanie: z dwukropkiem i 'cudzysłowem'",
        "status": "in_progress",
        "created": date(2026, 12, 1),
        "updated": date(2026, 12, 16),
        "agent": "friday",
        "priority": "high",
        "goal": "Coś działa.",
        "criteria": "- punkt pierwszy\n- punkt drugi",
        "notes": "### Podsekcja\n\nTekst z [linkiem](https://example.com).\n\nDruga linia.",
        "log": "- 2026-12-16 14:05 — utworzono zadanie",
        "extra": {"tags": ["jarvis", "test"]},
    }
    values.update(changes)
    return Task(**values)  # type: ignore[arg-type]


def doc_example() -> str:
    """Przykładowa notatka z `docs/task-format.md`."""
    text = DOC.read_text(encoding="utf-8")
    match = re.search(r"```markdown\n(.*?)```", text, re.DOTALL)
    assert match is not None
    return match.group(1)


def without_line(text: str, prefix: str) -> str:
    return "\n".join(line for line in text.split("\n") if not line.startswith(prefix))


def test_round_trip_task() -> None:
    task = make_task()
    text = serialize_task(task)
    assert parse_task(text) == task
    assert serialize_task(parse_task(text)) == text


def test_round_trip_doc_example_is_byte_exact() -> None:
    example = doc_example()
    task = parse_task(example)
    assert task.id == "T-0001"
    assert task.created == date(2026, 12, 16)
    assert task.notes == ""
    assert task.log == "- 2026-12-16 14:05 — utworzono zadanie"
    assert serialize_task(task) == example


def test_round_trip_preserves_unknown_fields() -> None:
    text = MINIMAL.replace("---\n", "---\ntags:\n- a\n- b\naliases: [x]\n", 1)
    task = parse_task(text)
    assert task.extra == {"tags": ["a", "b"], "aliases": ["x"]}
    assert parse_task(serialize_task(task)) == task


def test_defaults_and_missing_sections() -> None:
    task = parse_task(MINIMAL)
    assert task.agent == "friday"
    assert task.priority == "normal"
    assert (task.goal, task.criteria, task.notes, task.log) == ("", "", "", "")
    text = serialize_task(task)
    for heading in SECTIONS:
        assert f"\n## {heading}\n" in text


def test_serialize_quotes_dates() -> None:
    text = serialize_task(make_task())
    assert 'created: "2026-12-01"' in text
    assert 'updated: "2026-12-16"' in text


def test_windows_line_endings() -> None:
    assert parse_task(MINIMAL.replace("\n", "\r\n")) == parse_task(MINIMAL)


@pytest.mark.parametrize("field", ["id", "title", "status", "created", "updated"])
def test_missing_required_field_names_field_and_file(field: str) -> None:
    text = without_line(MINIMAL, f"{field}:")
    with pytest.raises(TaskFormatError, match=rf"T-0007\.md: brak wymaganego pola '{field}'"):
        parse_task(text, source="T-0007.md")


def test_read_task_reports_file_name(tmp_path: Path) -> None:
    path = tmp_path / "T-0009.md"
    path.write_text(without_line(MINIMAL, "title:"), encoding="utf-8")
    with pytest.raises(TaskFormatError, match=r"T-0009\.md: brak wymaganego pola 'title'"):
        read_task(path)


def test_read_task_from_file(tmp_path: Path) -> None:
    path = tmp_path / "T-0042.md"
    path.write_text(serialize_task(make_task()), encoding="utf-8")
    assert read_task(path) == make_task()


@pytest.mark.parametrize(
    ("line", "replacement", "message"),
    [
        ("id:", "id: 7", "'id'"),
        ("id:", "id: T-7", "'id'"),
        ("title:", "title: ''", "'title'"),
        ("status:", "status: started", "'status'"),
        ("created:", "created: 16.12.2026", "'created'"),
        ("created:", "created: 2026-02-30", "niepoprawny YAML"),
        ("created:", 'created: "2026-02-30"', "'created'"),
        ("updated:", "updated: 2026-12-16 10:00", "'updated'"),
        ("updated:", "updated: 2026-12-15", "wcześniejsze"),
    ],
)
def test_invalid_values(line: str, replacement: str, message: str) -> None:
    text = "\n".join(replacement if row.startswith(line) else row for row in MINIMAL.split("\n"))
    with pytest.raises(TaskFormatError, match=message):
        parse_task(text)


@pytest.mark.parametrize(
    ("extra_line", "message"),
    [("priority: urgent", "'priority'"), ("agent: ''", "'agent'")],
)
def test_invalid_optional_values(extra_line: str, message: str) -> None:
    with pytest.raises(TaskFormatError, match=message):
        parse_task(MINIMAL.replace("---\n", f"---\n{extra_line}\n", 1))


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("# Bez frontmattera\n", "brak frontmattera"),
        ("---\nid: T-0001\n", "nie jest zamknięty"),
        ("---\nid: [T-0001\n---\n", "niepoprawny YAML"),
        ("---\n- lista\n---\n", "słownikiem"),
        (MINIMAL + "\n## Inna\n", "nieznana sekcja"),
        (MINIMAL + "\n## Cel\n\n## Cel\n", "dwa razy"),
        (MINIMAL + "\nluźny tekst\n## Cel\n", "przed pierwszą sekcją"),
    ],
)
def test_malformed_notes(text: str, message: str) -> None:
    with pytest.raises(TaskFormatError, match=message):
        parse_task(text)


def test_doc_matches_code_constants() -> None:
    text = DOC.read_text(encoding="utf-8")
    for status in STATUSES:
        assert f"| `{status}` |" in text
    assert f"`{'`, `'.join(PRIORITIES)}`" in text
    for source, targets in ALLOWED_TRANSITIONS.items():
        listed = ", ".join(f"`{t}`" for t in STATUSES if t in targets) or "—"
        assert f"| `{source}` | {listed}" in text
    positions = [text.index(f"`## {heading}`") for heading in SECTIONS]
    assert positions == sorted(positions)
