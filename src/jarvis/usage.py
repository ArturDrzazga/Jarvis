"""Licznik wywołań modelu: jeden wiersz JSON na wywołanie w `JARVIS_LOG_DIR/usage.jsonl`."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

USAGE_FILE_NAME = "usage.jsonl"

logger = logging.getLogger(__name__)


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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def read(self) -> list[dict[str, object]]:
        """Wszystkie wpisy w kolejności zapisu (pusta lista, gdy pliku brak).

        Uszkodzone wiersze (np. ucięte przy awarii) są pomijane z ostrzeżeniem w logu.
        """
        if not self.path.is_file():
            return []
        entries: list[dict[str, object]] = []
        broken: list[int] = []
        for number, line in enumerate(self.path.read_bytes().splitlines(), 1):
            if not line.strip():
                continue
            entry = _parse_entry(line)
            if entry is None:
                broken.append(number)
            else:
                entries.append(entry)
        if broken:
            logger.warning("Pominięto uszkodzone wiersze %s w %s", broken, self.path.name)
        return entries


def _parse_entry(line: bytes) -> dict[str, object] | None:
    """Wpis z jednego wiersza; `None`, gdy to nie jest obiekt JSON w UTF-8."""
    try:
        entry = json.loads(line.decode("utf-8"))
    except ValueError:  # także błąd kodowania
        return None
    return entry if isinstance(entry, dict) else None
