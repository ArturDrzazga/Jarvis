"""Powiadomienia bota Telegram o zadaniach i raporcie dziennym (odpytywanie `GET /events`)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from aiogram import Bot

from jarvis.client import JarvisClient
from jarvis.secret_filter import SecretFilter
from jarvis.telegram_base import in_thread, split_message

CURSOR_FILE_NAME = "telegram_events.txt"
WATCH_INTERVAL_S = 10.0
KIND_REPORT = "report"  # ta sama nazwa co w `jarvis.events` (bez importu usługi)
REPORT_HEADER = "📋 Raport dzienny {day}"
OUTCOME_REFUSED = "refused"  # ta sama nazwa co w `jarvis.runqueue` (bez importu usługi)
REFUSED_HEADER = "⚠️ {task_id} nie zostało rozpoczęte"
STATUS_HEADERS = {
    "done": "✅ {task_id} zrobione (done)",
    "blocked": "⛔ {task_id} zablokowane (blocked)",
}
OTHER_HEADER = "ℹ️ Koniec pracy nad {task_id}"

logger = logging.getLogger(__name__)


class RunNotifier:
    """Wysyła właścicielowi wyniki zadań i skróty raportów, każdy raz, także sprzed startu bota.

    `cursor_path` przechowuje `id` ostatniego wysłanego zdarzenia. Bez tego pliku (pierwszy
    start) bot pomija dotychczasowe zdarzenia i powiadamia dopiero o nowych.
    `secrets` czyści tekst, zanim zostanie skrócony do jednej wiadomości.
    """

    def __init__(
        self, client: JarvisClient, cursor_path: Path, secrets: SecretFilter | None = None
    ) -> None:
        self._client = client
        self._secrets = secrets or SecretFilter()
        self._cursor_path = cursor_path
        self._cursor = _read_cursor(cursor_path)
        self._last_problem: str | None = None

    async def watch(self, bot: Bot, chat_id: int) -> None:
        """Co `WATCH_INTERVAL_S` sekund wysyłaj nowe wyniki."""
        while True:
            await self.send_new(bot, chat_id)
            await asyncio.sleep(WATCH_INTERVAL_S)

    async def send_new(self, bot: Bot, chat_id: int) -> None:
        """Wyślij nowe wyniki po kolei; po błędzie reszta czeka na następne sprawdzenie."""
        problem = None
        try:
            for event in await self._new_events():
                await bot.send_message(chat_id, event_text(event, self._secrets))
                self._remember(event["id"])
        except Exception as exc:  # żaden błąd nie może po cichu zakończyć powiadomień
            problem = type(exc).__name__
        if problem and problem != self._last_problem:  # trwający błąd: jeden wpis w logu
            logger.warning("Nie udało się wysłać powiadomień: %s", problem)
        self._last_problem = problem

    async def _new_events(self) -> list[dict[str, Any]]:
        """Zdarzenia po ostatnim wysłanym; przy pierwszym starcie tylko zapamiętaj miejsce."""
        cursor = self._cursor
        reply = await in_thread(lambda: self._client.events(cursor or 0))
        if cursor is None:
            self._remember(reply["last"])
            return []
        if reply["last"] < cursor:  # plik zdarzeń usunięto i numeracja ruszyła od nowa
            self._remember(0)
            reply = await in_thread(lambda: self._client.events(0))
        return reply["events"]

    def _remember(self, event_id: int) -> None:
        self._cursor = event_id
        try:
            self._cursor_path.parent.mkdir(parents=True, exist_ok=True)
            self._cursor_path.write_text(str(event_id), encoding="utf-8")
        except OSError as exc:  # do restartu bota wystarczy pamięć
            logger.warning("Nie zapisano numeru zdarzenia: %s", type(exc).__name__)


def _read_cursor(path: Path) -> int | None:
    """Numer ostatniego wysłanego zdarzenia; `None`, gdy pliku brak albo jest uszkodzony."""
    try:
        return int(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def event_text(event: dict[str, Any], secrets: SecretFilter) -> str:
    """Wiadomość bez sekretów: status, tytuł i zdanie o zadaniu albo skrót raportu."""
    if event.get("kind") == KIND_REPORT:
        text = f"{REPORT_HEADER.format(day=event['day'])}\n\n{event['summary']}"
        return split_message(secrets.clean(text))[0]
    if event["outcome"] == OUTCOME_REFUSED:
        header = REFUSED_HEADER
    else:
        header = STATUS_HEADERS.get(event["status"], OTHER_HEADER)
    title = f": {event['title']}" if event["title"] else ""
    text = f"{header.format(task_id=event['task_id'])}{title}\n{event['summary']}"
    return split_message(secrets.clean(text))[0]
