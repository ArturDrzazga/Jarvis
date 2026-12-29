"""Testy zdarzeń usługi: zapis wyników zadań i skracanie ich do jednego zdania."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from jarvis.events import EventLog, first_sentence
from jarvis.tasks import TaskStore

NOW = datetime(2026, 12, 29, 10, 0)


@pytest.fixture
def store(tmp_path: Path) -> TaskStore:
    store = TaskStore(tmp_path / "vault", clock=lambda: NOW)
    store.create("Dodać testy")
    return store


@pytest.fixture
def events(tmp_path: Path) -> EventLog:
    return EventLog(tmp_path / "logs", clock=lambda: NOW)


def test_event_has_title_status_and_one_sentence(events: EventLog, store: TaskStore) -> None:
    store.update_status("T-0001", "blocked")
    events.record_run(store, "T-0001", "timeout", "Friday nie skończył. Sesję przerwano.")
    assert events.after(0) == [
        {
            "id": 1,
            "time": "2026-12-29T10:00:00",
            "task_id": "T-0001",
            "title": "Dodać testy",
            "status": "blocked",
            "outcome": "timeout",
            "summary": "Friday nie skończył.",
        }
    ]


def test_ids_grow_across_restart(events: EventLog, store: TaskStore, tmp_path: Path) -> None:
    events.record_run(store, "T-0001", "ok", "Raz.")
    events.record_run(store, "T-0001", "ok", "Dwa.")
    restarted = EventLog(tmp_path / "logs")
    assert restarted.last_id == 2
    restarted.record_run(store, "T-0001", "ok", "Trzy.")
    assert [(event["id"], event["summary"]) for event in restarted.after(1)] == [
        (2, "Dwa."),
        (3, "Trzy."),
    ]


def test_broken_lines_are_skipped(events: EventLog, store: TaskStore) -> None:
    events.path.parent.mkdir()
    events.path.write_bytes(b'{"id": 4, "summary": "x"}\n{"bez": "id"}\n{"id": 5, "su')
    events.record_run(store, "T-0001", "ok", "Nowe.")
    restarted = EventLog(events.path.parent)
    assert [event["id"] for event in restarted.after(0)] == [4, 5]
    assert restarted.after(4)[0]["summary"] == "Nowe."


def test_missing_note_and_unwritable_file_do_not_lose_event(
    events: EventLog, store: TaskStore, caplog: pytest.LogCaptureFixture
) -> None:
    events.path.mkdir(parents=True)  # katalog zamiast pliku: zapis się nie uda
    events.record_run(store, "T-0099", "ok", "Gotowe.")
    [event] = events.after(0)
    assert (event["title"], event["status"], event["summary"]) == ("", None, "Gotowe.")
    assert "Nie zapisano zdarzenia" in caplog.text


def test_rejected_task_does_not_quote_the_review(events: EventLog, store: TaskStore) -> None:
    events.record_run(store, "T-0001", "changes_requested", "WERDYKT: CHANGES_REQUESTED\nDługo.")
    assert events.after(0)[0]["summary"] == "Recenzent odrzucił zmiany 3 razy."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Zrobione. Dodałem testy.", "Zrobione."),
        ("## Podsumowanie\n\n- **Dodałem** `x.py`. Reszta bez zmian.", "Dodałem x.py."),
        ("**Podsumowanie**\n\nZmiany:\n1. Nowy moduł", "Nowy moduł"),
        ("---\nWersja 3.12 działa! Koniec.", "Wersja 3.12 działa!"),
        ("Plik np. config.py jest gotowy.", "Plik np. config.py jest gotowy."),
        ("# Tylko nagłówek", "# Tylko nagłówek"),
        ("", "(brak treści)"),
    ],
)
def test_first_sentence(text: str, expected: str) -> None:
    assert first_sentence(text) == expected


def test_first_sentence_is_shortened() -> None:
    assert len(first_sentence("a" * 1000)) == 300
