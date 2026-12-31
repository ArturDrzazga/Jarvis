"""Okres raportu dziennego: od końca poprzedniego raportu, z polami `od` i `do` w pliku."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from jarvis.conversations import ConversationLog
from jarvis.frontmatter import FrontmatterError, split_frontmatter
from jarvis.report_base import END_FIELD, START_FIELD, daily_reports

LAST_SECOND = time(23, 59, 59)


@dataclass(frozen=True)
class Period:
    """Czas lokalny z dokładnością do sekundy; oba końce należą do okresu.

    Wspólna sekunda dwóch raportów może powtórzyć turę, ale żadnej nie zgubi.
    """

    start: datetime
    end: datetime

    def frontmatter(self) -> str:
        """Frontmatter raportu z początkiem i końcem okresu."""
        start, end = self.start.isoformat(), self.end.isoformat()
        return f"---\n{START_FIELD}: {start}\n{END_FIELD}: {end}\n---"

    def turns(self, conversations: ConversationLog) -> list[dict[str, Any]]:
        """Tury rozmów z okresu, od najstarszej."""
        start, end = self.start.isoformat(), self.end.isoformat()
        days = (self.end.date() - self.start.date()).days + 1
        turns = (
            turn
            for n in range(days)
            for turn in conversations.read(self.start.date() + timedelta(days=n))
        )
        # Zapis ma czas lokalny z przesunięciem strefy; bez niego porównuje się jak tekst.
        return [turn for turn in turns if start <= str(turn.get("time"))[:19] <= end]


def report_period(daily_dir: Path, day: date, now: datetime) -> Period:
    """Okres raportu za `day`: od końca poprzedniego raportu do teraz albo do końca dnia.

    Bez poprzednika zaczyna się o północy. Poprzednik bez pola `do` (starszy format) nie mówi,
    gdzie skończył, więc jego dzień jest ujęty od początku: lepiej powtórzyć niż zgubić. Raport
    za miniony dzień kończy się tam, gdzie zaczyna się następny już istniejący.
    """
    reports = daily_reports(daily_dir)
    day_start = datetime.combine(day, time())
    start = day_start
    if previous := max((d for d in reports if d < day), default=None):
        end_of_previous = _read_time(reports[previous], END_FIELD)
        if end_of_previous is None or end_of_previous.date() != previous:
            end_of_previous = datetime.combine(previous, time())
        start = end_of_previous
    if day == now.date():
        return Period(start, now.replace(microsecond=0, tzinfo=None))
    end = datetime.combine(day, LAST_SECOND)
    if following := min((d for d in reports if d > day), default=None):
        next_start = _read_time(reports[following], START_FIELD)
        if next_start is not None and day_start < next_start < end:
            end = next_start
    return Period(start, end)


def _read_time(path: Path, field: str) -> datetime | None:
    """Czas z frontmattera raportu; `None`, gdy pola nie ma albo jest niepoprawne."""
    try:
        value = split_frontmatter(path.read_text("utf-8", errors="replace"), path.name)[0].get(
            field
        )
        # Obsidian może zapisać czas bez sekund, a wtedy YAML zwraca tekst.
        moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    except (FrontmatterError, ValueError):
        return None
    if not isinstance(moment, datetime) or moment.tzinfo is not None:
        return None
    return moment.replace(microsecond=0)
