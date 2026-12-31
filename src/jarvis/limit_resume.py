"""Automatyczne wznawianie zadań wstrzymanych przez limit: po jego odnowieniu, przez kolejkę."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from jarvis.engine import OUTCOME_RATE_LIMIT
from jarvis.events import EventLog
from jarvis.friday import LimitPause, RunRefusedError, limit_pause
from jarvis.runqueue import OUTCOME_REFUSED, FinishedRun, RunQueue
from jarvis.tasks import TaskClaimError, TaskFormatError, TaskNotFoundError, TaskStore

CHECK_INTERVAL_S = 60.0
RESET_MARGIN = timedelta(minutes=1)  # czas odnowienia jest zapisany z dokładnością do minuty
MIN_PAUSE = timedelta(minutes=15)  # po kolejnym limicie, gdy podany czas odnowienia już minął
REFUSED_TEXT = "Nie wznowiono po limicie: {reason}"

logger = logging.getLogger(__name__)


@dataclass
class _Waiting:
    """Zadanie czekające na wznowienie od chwili `due`."""

    pause: LimitPause
    due: datetime
    reported: bool = False  # odmowa jest zgłaszana raz


class LimitResumer:
    """Dodaje do kolejki zadania wstrzymane przez limit, po jednym i tylko gdy jest pusta.

    Przy starcie usługi bierze wszystkie wstrzymane zadania: ze znanym czasem odnowienia czekają
    na niego, pozostałe ruszają od razu. Limit trafiony w trakcie pracy usługi wznawia tylko
    przy znanym czasie. Po odmowie (np. cudze zmiany w repozytorium) próbuje dalej.
    Metody trzeba wołać z pętli zdarzeń usługi. `clock` zwraca czas lokalny (w testach atrapa).
    """

    def __init__(
        self,
        store: TaskStore,
        queue: RunQueue,
        events: EventLog,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._store = store
        self._queue = queue
        self._events = events
        self._clock = clock
        self._waiting: dict[str, _Waiting] = {}

    async def watch(self) -> None:
        """Wczytaj wstrzymane zadania, a potem co `CHECK_INTERVAL_S` sekund wznawiaj gotowe."""
        loaded = False
        while True:
            try:
                if not loaded:
                    self.load()
                    loaded = True
                self.run_due()
            except Exception as error:  # żaden błąd nie może po cichu zakończyć wznawiania
                logger.warning("Błąd wznawiania po limicie: %s: %s", type(error).__name__, error)
            await asyncio.sleep(CHECK_INTERVAL_S)

    def load(self) -> None:
        """Zapamiętaj zadania wstrzymane przed startem usługi."""
        now = self._clock()
        for task in self._store.list("blocked"):
            pause = limit_pause(task)
            if pause is not None:
                due = pause.resets_at + RESET_MARGIN if pause.resets_at else now
                self._waiting[task.id] = _Waiting(pause, due)

    def observe(self, run: FinishedRun) -> None:
        """Zapamiętaj zadanie, które właśnie wstrzymał limit o znanym czasie odnowienia."""
        if run.outcome != OUTCOME_RATE_LIMIT:
            return
        self._waiting.pop(run.task_id, None)  # wpis po wcześniejszym limicie jest nieaktualny
        pause = limit_pause(self._store.get(run.task_id))
        if pause is not None and pause.resets_at is not None:
            due = max(pause.resets_at + RESET_MARGIN, self._clock() + MIN_PAUSE)
            self._waiting[run.task_id] = _Waiting(pause, due)

    def run_due(self) -> None:
        """Dodaj do pustej kolejki pierwsze gotowe zadanie, które da się teraz wznowić.

        Odmowy są zgłaszane dopiero wtedy, gdy nie ruszyło żadne: zmiany blokujące jedno zadanie
        mogą być niedokończoną pracą innego, które wznowi się wcześniej.
        """
        if self._queue.busy:
            return
        now = self._clock()
        ready = [(item.due, task_id) for task_id, item in self._waiting.items() if item.due <= now]
        refused: dict[str, str] = {}
        for _, task_id in sorted(ready):
            if not self._still_paused(task_id):
                del self._waiting[task_id]
                continue
            try:
                self._queue.submit(task_id, pause=self._waiting[task_id].pause)
            except (RunRefusedError, TaskClaimError) as error:
                refused[task_id] = str(error)
                continue
            del self._waiting[task_id]
            logger.info("Wznowienie %s po limicie", task_id)
            return
        for task_id, reason in refused.items():
            self._report(task_id, reason)

    def _still_paused(self, task_id: str) -> bool:
        """Czy zadanie nadal czeka po tym samym limicie (użytkownik mógł je zmienić)."""
        try:
            return limit_pause(self._store.get(task_id)) == self._waiting[task_id].pause
        except (TaskNotFoundError, TaskFormatError) as error:
            logger.warning("Zadanie %s nie zostanie wznowione: %s", task_id, error)
            return False

    def _report(self, task_id: str, reason: str) -> None:
        """Zgłoś odmowę w logu i zdarzeniach (powiadomienie bota), raz na wstrzymanie."""
        item = self._waiting[task_id]
        if item.reported:
            return
        item.reported = True
        text = REFUSED_TEXT.format(reason=reason)
        logger.warning("%s: %s", task_id, text)
        self._events.record_run(self._store, task_id, OUTCOME_REFUSED, text)
