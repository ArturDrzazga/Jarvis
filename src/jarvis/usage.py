"""Licznik wywołań modelu: jeden wiersz JSON na wywołanie w `JARVIS_LOG_DIR/usage.jsonl`."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

USAGE_FILE_NAME = "usage.jsonl"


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
        """Wszystkie wpisy w kolejności zapisu (pusta lista, gdy pliku brak)."""
        if not self.path.is_file():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]
