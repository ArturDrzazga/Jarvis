"""Harmonogram raportów w usłudze: dzienny o stałej godzinie, miesięczny pierwszego dnia."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import datetime, time, timedelta
from pathlib import Path

from jarvis.events import EventLog
from jarvis.report_base import AGENTS_HEADING, CONVERSATIONS_HEADING, ReportRefusedError, section
from jarvis.reports import DailyReporter

STATE_FILE_NAME = "report_schedule.json"
CHECK_INTERVAL_S = 30.0
RETRY_DELAY = timedelta(minutes=30)  # po błędzie, żeby limit modelu nie był sprawdzany co chwilę
DIGEST_LINES = 5
MORE_TEXT = "… więcej w raporcie ({count})"

logger = logging.getLogger(__name__)


class ReportScheduler:
    """Pilnuje raportów automatycznych; każdy powstaje raz, także po restarcie usługi.

    `at` to godzina raportu dziennego. Ostatni zrobiony dzień i miesiąc są w pliku stanu
    w `log_dir`. Gdy usługa nie działała o czasie, nadrabia tylko ostatni zaległy raport i tylko
    wtedy, gdy jego pliku nie ma. `clock` zwraca czas lokalny (w testach stały).
    """

    def __init__(
        self,
        reports: DailyReporter,
        events: EventLog,
        log_dir: Path,
        at: time,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._reports = reports
        self._events = events
        self._path = log_dir / STATE_FILE_NAME
        self._at = at
        self._clock = clock
        self._done = _read_state(self._path)
        self._retry_at: datetime | None = None

    async def watch(self) -> None:
        """Co `CHECK_INTERVAL_S` sekund sprawdzaj, czy przyszła pora na raport."""
        while True:
            await self.run_due()
            await asyncio.sleep(CHECK_INTERVAL_S)

    async def run_due(self) -> None:
        """Zrób zaległe raporty; po błędzie spróbuj ponownie po `RETRY_DELAY`."""
        now = self._clock()
        if self._retry_at is not None and now < self._retry_at:
            return
        self._retry_at = None
        try:
            await self._daily(now)  # najpierw dzienny: miesięczny powstaje z dziennych
            await self._monthly(now)
        except Exception as error:  # żaden błąd nie może po cichu zakończyć harmonogramu
            self._retry_at = self._clock() + RETRY_DELAY
            logger.warning("Raport z harmonogramu nie powstał: %s: %s", type(error).__name__, error)

    async def _daily(self, now: datetime) -> None:
        """Raport za dziś (po `at`) albo zaległy za wczoraj, i jego skrót dla bota."""
        today = now.date()
        day = today if now.time() >= self._at else today - timedelta(days=1)
        key = day.isoformat()
        if self._done.get("daily", "") >= key:
            return
        if day == today or not (self._reports.dir / f"{key}.md").exists():
            try:
                path = await self._reports.generate(day)
            except ReportRefusedError as error:
                logger.info("Raport dzienny z harmonogramu pominięty: %s", error)
            else:
                self._mark("daily", key)
                self._events.record_report(day, digest(path))
                return
        self._mark("daily", key)

    async def _monthly(self, now: datetime) -> None:
        """Raport za poprzedni miesiąc; pierwszego dnia zastępuje wcześniejszą wersję."""
        month = (now.date().replace(day=1) - timedelta(days=1)).isoformat()[:7]
        if self._done.get("monthly", "") >= month:
            return
        monthly = self._reports.monthly
        if now.day == 1 or not (monthly.dir / f"{month}.md").exists():
            try:
                await monthly.generate(month)
            except ReportRefusedError as error:
                logger.info("Raport miesięczny z harmonogramu pominięty: %s", error)
        self._mark("monthly", month)

    def _mark(self, kind: str, period: str) -> None:
        """Zapamiętaj zrobiony raport; błąd zapisu nie powtarza go do restartu usługi."""
        self._done[kind] = period
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(self._done), encoding="utf-8")
        except OSError as error:
            logger.warning("Nie zapisano stanu harmonogramu raportów: %s", error)


def _read_state(path: Path) -> dict[str, str]:
    """Ostatni zrobiony dzień i miesiąc; brak lub uszkodzony plik to pusty stan."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(state, dict):
        return {}
    return {
        kind: value
        for kind, pattern in (("daily", "%Y-%m-%d"), ("monthly", "%Y-%m"))
        if _is_period(value := state.get(kind), pattern)
    }


def _is_period(value: object, pattern: str) -> bool:
    """Czy `value` to data w formacie `pattern` (inaczej mogłaby zatrzymać raporty na stałe)."""
    try:
        return isinstance(value, str) and bool(datetime.strptime(value, pattern))
    except ValueError:
        return False


def digest(path: Path) -> str:
    """Skrót raportu dziennego bez modelu: pierwsze punkty rozmów i liczby o agentach."""
    talks = [line for line in section(path, CONVERSATIONS_HEADING).splitlines() if line.strip()]
    lines = talks[:DIGEST_LINES]
    if len(talks) > DIGEST_LINES:
        lines.append(MORE_TEXT.format(count=len(talks) - DIGEST_LINES))
    parts = ["\n".join(lines), section(path, AGENTS_HEADING)]
    return "\n\n".join(part for part in parts if part).replace("**", "").replace("`", "")
