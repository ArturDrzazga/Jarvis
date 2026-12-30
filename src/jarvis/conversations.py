"""Zapis rozmów: jedna tura `/chat` w wierszu `JARVIS_LOG_DIR/conversations/YYYY-MM-DD.jsonl`."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from jarvis.jsonl import append_jsonl, read_jsonl
from jarvis.secret_filter import SecretFilter

CONVERSATIONS_DIR_NAME = "conversations"
RETENTION_DAYS = 35
DAY_FILE = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})\.jsonl")

type Source = Literal["cli", "voice", "telegram", "app"]

logger = logging.getLogger(__name__)


class ConversationLog:
    """Dopisuje tury rozmów do pliku dnia, w którym przyszła odpowiedź.

    `secrets` ukrywa sekrety przed zapisem (domyślnie same wzorce, bez wartości z `.env`).
    `clock` zwraca bieżący czas (w testach stały).
    """

    def __init__(
        self,
        log_dir: Path,
        secrets: SecretFilter | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.dir = log_dir / CONVERSATIONS_DIR_NAME
        self._secrets = secrets or SecretFilter()
        self._clock = clock or (lambda: datetime.now().astimezone())

    def record(
        self, source: Source, question: str, answer: str, outcome: str, session_id: str | None
    ) -> None:
        """Zapisz turę; błąd zapisu daje tylko ostrzeżenie, żeby odpowiedź nie przepadła."""
        now = self._clock()
        entry = {
            "time": now.isoformat(timespec="seconds"),
            "source": source,
            "session_id": session_id,
            "question": self._secrets.clean(question),
            "answer": self._secrets.clean(answer),
            "outcome": outcome,
        }
        try:
            append_jsonl(self.dir / f"{now.date().isoformat()}.jsonl", entry)
        except OSError as error:
            logger.warning("Nie zapisano tury rozmowy: %s", error)

    def read(self, day: date) -> list[dict[str, Any]]:
        """Tury z dnia `day` w kolejności zapisu (pusta lista, gdy pliku brak)."""
        return read_jsonl(self.dir / f"{day.isoformat()}.jsonl")

    def remove_old(self) -> list[str]:
        """Usuń pliki dni starszych niż `RETENTION_DAYS` i zwróć ich nazwy.

        Wiek wynika z daty w nazwie. Pliki o innych nazwach zostają.
        """
        oldest_kept = self._clock().date() - timedelta(days=RETENTION_DAYS)
        removed: list[str] = []
        if not self.dir.is_dir():
            return removed
        for path in sorted(self.dir.iterdir()):
            day = _file_day(path)
            if day is None or day >= oldest_kept:
                continue
            try:
                path.unlink()
            except OSError as error:
                logger.warning("Nie usunięto starego zapisu rozmów %s: %s", path.name, error)
            else:
                removed.append(path.name)
        return removed


def _file_day(path: Path) -> date | None:
    """Dzień z nazwy `YYYY-MM-DD.jsonl`; `None`, gdy to nie jest plik zapisu rozmów."""
    match = DAY_FILE.fullmatch(path.name)
    if match is None or not path.is_file():
        return None
    try:
        return date.fromisoformat(match[1])
    except ValueError:
        return None
