"""Testy dokumentu formatu zadania (`docs/task-format.md`)."""

from pathlib import Path

import pytest

DOC = Path(__file__).resolve().parents[1] / "docs" / "task-format.md"

FIELDS = ["id", "title", "status", "agent", "priority", "created", "updated"]
STATUSES = ["todo", "in_progress", "review", "done", "blocked"]
PRIORITIES = ["low", "normal", "high"]
SECTIONS = ["## Cel", "## Kryteria ukończenia", "## Notatki", "## Log wykonania"]
TRANSITIONS = [
    ("todo", "in_progress, blocked"),
    ("in_progress", "review, blocked"),
    ("review", "done, blocked"),
    ("blocked", "todo"),
]


@pytest.fixture(scope="module")
def doc_text() -> str:
    """Treść dokumentu formatu zadania."""
    return DOC.read_text(encoding="utf-8")


def test_doc_lists_all_fields(doc_text: str) -> None:
    for field in FIELDS:
        assert f"| `{field}` |" in doc_text


def test_doc_lists_statuses_and_priorities(doc_text: str) -> None:
    for value in STATUSES + PRIORITIES:
        assert f"`{value}`" in doc_text


def test_doc_lists_sections_in_order(doc_text: str) -> None:
    positions = [doc_text.index(f"`{section}`") for section in SECTIONS]
    assert positions == sorted(positions)


def test_doc_describes_transitions(doc_text: str) -> None:
    for source, targets in TRANSITIONS:
        formatted = ", ".join(f"`{t}`" for t in targets.split(", "))
        assert f"| `{source}` | {formatted} |" in doc_text


def test_doc_example_uses_template_shape(doc_text: str) -> None:
    assert "id: T-0001" in doc_text
    assert "agent: friday" in doc_text
    for section in SECTIONS:
        assert f"\n{section}\n" in doc_text
