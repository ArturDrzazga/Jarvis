"""Zdarzenia usługi (wyniki zadań, raport dzienny) w `events.jsonl`, dla `GET /events`."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from jarvis.friday import MAX_REVIEW_ROUNDS, OUTCOME_REJECTED, REJECTED_TEXT, one_line
from jarvis.jsonl import append_jsonl, read_jsonl
from jarvis.tasks import TaskStore

EVENTS_FILE_NAME = "events.jsonl"
KIND_REPORT = "report"  # zdarzenie bez `kind` to wynik zadania

SENTENCE_END = re.compile(r"(?<=[.!?…])\s+(?=[A-ZĄĆĘŁŃÓŚŹŻ])")
LIST_MARKER = re.compile(r"^(?:[-*+>]|\d+[.)])\s+")
BOLD_HEADING = re.compile(r"\*\*[^*]+\*\*")

logger = logging.getLogger(__name__)


class EventLog:
    """Zdarzenia z rosnącym `id`, które przetrwają restart usługi.

    Plik jest czytany raz, przy pierwszym użyciu. Metody trzeba wołać z jednego wątku.
    `clock` zwraca bieżący czas (w testach stały).
    """

    def __init__(self, log_dir: Path, clock: Callable[[], datetime] | None = None) -> None:
        self.path = log_dir / EVENTS_FILE_NAME
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._loaded: list[dict[str, Any]] | None = None

    @property
    def last_id(self) -> int:
        """`id` najnowszego zdarzenia; 0, gdy nie ma żadnego."""
        events = self._events()
        return events[-1]["id"] if events else 0

    def after(self, event_id: int) -> list[dict[str, Any]]:
        """Zdarzenia nowsze niż `event_id`, od najstarszego."""
        return [event for event in self._events() if event["id"] > event_id]

    def record_run(self, store: TaskStore, task_id: str, outcome: str, text: str) -> None:
        """Zapisz koniec uruchomienia: tytuł i status z notatki, wynik w jednym zdaniu.

        `outcome` jak w `FinishedRun`. Nieczytelna notatka daje pusty tytuł i status `None`.
        """
        title, status = "", None
        try:
            task = store.get(task_id)
            title, status = task.title, task.status
        except (LookupError, OSError, ValueError) as error:
            logger.warning("Zdarzenie bez danych zadania %s: %s", task_id, error)
        self._append(
            {
                "task_id": task_id,
                "title": title,
                "status": status,
                "outcome": outcome,
                "summary": _summary(outcome, text),
            }
        )

    def record_report(self, day: date, summary: str) -> None:
        """Zapisz, że powstał raport dzienny za `day`; `summary` to jego skrót."""
        self._append({"kind": KIND_REPORT, "day": day.isoformat(), "summary": summary})

    def _append(self, fields: dict[str, Any]) -> None:
        """Dopisz zdarzenie z kolejnym `id` i czasem."""
        time = self._clock().isoformat(timespec="seconds")
        event = {"id": self.last_id + 1, "time": time, **fields}
        try:
            append_jsonl(self.path, event)
        except OSError as error:  # zdarzenie zostaje w pamięci, więc bot i tak je dostanie
            logger.warning("Nie zapisano zdarzenia %s: %s", event["id"], error)
        self._events().append(event)

    def _events(self) -> list[dict[str, Any]]:
        if self._loaded is None:
            entries = read_jsonl(self.path)
            self._loaded = [entry for entry in entries if isinstance(entry.get("id"), int)]
        return self._loaded


def _summary(outcome: str, text: str) -> str:
    """Wynik w jednym zdaniu; po odrzuceniach tekst to cała recenzja, więc go zastępuje."""
    if outcome == OUTCOME_REJECTED:
        reason = REJECTED_TEXT.format(rounds=MAX_REVIEW_ROUNDS)
        return f"{reason[0].upper()}{reason[1:]}."
    return first_sentence(text)


def first_sentence(text: str) -> str:
    """Pierwsze zdanie treści Markdown, bez nagłówków i znaczników, skrócone jak wpis logu."""
    for raw in text.splitlines():
        line = LIST_MARKER.sub("", raw.strip())
        if line.startswith(("#", "```", "|")) or BOLD_HEADING.fullmatch(line):
            continue
        line = line.replace("**", "").replace("`", "")
        if line.endswith(":") or not re.search(r"\w", line):
            continue
        return one_line(SENTENCE_END.split(line, maxsplit=1)[0])
    return one_line(text)
