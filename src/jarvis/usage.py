"""Licznik wywołań modelu: jeden wiersz JSON na wywołanie w `JARVIS_LOG_DIR/usage.jsonl`."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from jarvis.jsonl import append_jsonl, read_jsonl

USAGE_FILE_NAME = "usage.jsonl"
WEEK_DAYS = 7


class UsageLog:
    """Dopisuje wpisy o wywołaniach modelu do `log_dir/usage.jsonl`.

    `clock` zwraca bieżący czas (w testach można podać stały).
    """

    def __init__(self, log_dir: Path, clock: Callable[[], datetime] | None = None) -> None:
        self.path = log_dir / USAGE_FILE_NAME
        self._clock = clock or (lambda: datetime.now().astimezone())

    def record(
        self,
        component: str,
        duration_ms: int,
        outcome: str,
        session_id: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, object]:
        """Dopisz wpis (czas, komponent, sesja/zadanie, czas trwania, wynik) i go zwróć."""
        entry: dict[str, object] = {
            "time": self._clock().isoformat(timespec="seconds"),
            "component": component,
            "session_id": session_id,
            "task_id": task_id,
            "duration_ms": duration_ms,
            "outcome": outcome,
        }
        append_jsonl(self.path, entry)
        return entry

    def read(self) -> list[dict[str, object]]:
        """Wszystkie wpisy w kolejności zapisu (pusta lista, gdy pliku brak).

        Uszkodzone wiersze (np. ucięte przy awarii) są pomijane z ostrzeżeniem w logu.
        """
        return read_jsonl(self.path)

    def recent(self) -> dict[str, dict[str, Any]]:
        """Podsumowanie wywołań z dziś (`today`) i z 7 dni razem z dzisiejszym (`week`)."""
        today = self._clock().date()
        days = [(today - timedelta(days=back)).isoformat() for back in range(WEEK_DAYS)]
        week = [entry for entry in self.read() if str(entry.get("time"))[:10] in days]
        return {
            "today": _counts([entry for entry in week if str(entry["time"])[:10] == days[0]]),
            "week": _counts(week),
        }


def _counts(entries: list[dict[str, object]]) -> dict[str, Any]:
    """Liczba wywołań: razem, według komponentu i według wyniku."""
    return {
        "calls": len(entries),
        "by_component": dict(Counter(str(entry.get("component")) for entry in entries)),
        "by_outcome": dict(Counter(str(entry.get("outcome")) for entry in entries)),
    }
