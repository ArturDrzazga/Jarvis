"""Kolejka uruchomień Fridaya: praca w tle w usłudze, jedno zadanie naraz."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from jarvis.friday import RunRefusedError, RunResult
from jarvis.tasks import TaskClaimError, TaskFormatError, TaskNotFoundError

OUTCOME_REFUSED = "refused"
OUTCOME_ERROR = "error"
DUPLICATE_TEXT = "Zadanie {task_id} jest już w toku albo czeka w kolejce."
ERROR_TEXT = "Nieoczekiwany błąd: {error}. Szczegóły są w logu usługi."
FINISHED_LIMIT = 20  # tyle ostatnich wyników pamięta usługa (do restartu)

logger = logging.getLogger(__name__)


class TaskRunner(Protocol):
    """To, czego kolejka potrzebuje od runnera Fridaya (w testach atrapa)."""

    def check(self, task_id: str, repo: bool = True) -> None:
        """Rzuć wyjątek, gdy zadania nie można uruchomić; `repo` sprawdza też repozytorium."""
        ...

    async def run(self, task_id: str) -> RunResult:
        """Wykonaj zadanie i zwróć wynik."""
        ...


@dataclass(frozen=True)
class QueuedRun:
    """Przyjęte uruchomienie; `run_id` odróżnia kolejne uruchomienia tego samego zadania."""

    run_id: str
    task_id: str


@dataclass(frozen=True)
class FinishedRun:
    """Wynik uruchomienia.

    `outcome` jak w `RunResult` albo `refused` (Friday nie zaczął, zadanie bez zmian) i `error`
    (nieoczekiwany wyjątek). W tych dwóch przypadkach `status` to `None`.
    """

    run_id: str
    task_id: str
    status: str | None
    outcome: str
    text: str


class RunQueue:
    """Uruchamia zadania w tle, po jednym, w kolejności zgłoszeń.

    Kolejka żyje w pamięci: po zatrzymaniu usługi czekające zadania zostają `todo`.
    Metody trzeba wołać z pętli zdarzeń usługi. `clock` zwraca sekundy (w testach atrapa).
    """

    def __init__(self, runner: TaskRunner, clock: Callable[[], float] = time.monotonic) -> None:
        self._runner = runner
        self._clock = clock
        self._waiting: deque[QueuedRun] = deque()
        self._finished: deque[FinishedRun] = deque(maxlen=FINISHED_LIMIT)
        self._current: QueuedRun | None = None
        self._started = 0.0
        self._worker: asyncio.Task[None] | None = None

    def submit(self, task_id: str, on_accept: Callable[[], object] | None = None) -> dict[str, Any]:
        """Przyjmij zadanie: `{run_id, task_id, position}`; `position` to liczba zadań przed nim.

        Odmowa to wyjątek z `TaskRunner.check`. Repozytorium jest sprawdzane od razu tylko przy
        pustej kolejce, bo w trakcie pracy Fridaya ma niezacommitowane zmiany; przed startem
        i tak sprawdza je `run`. `on_accept` jest wołane przed dodaniem do kolejki, a jego
        wyjątek je wstrzymuje. Metoda nie oddaje sterowania pętli zdarzeń.
        """
        ahead = [*([self._current] if self._current else []), *self._waiting]
        if any(item.task_id == task_id for item in ahead):
            raise RunRefusedError(DUPLICATE_TEXT.format(task_id=task_id))
        self._runner.check(task_id, repo=not ahead)
        if on_accept is not None:
            on_accept()
        item = QueuedRun(secrets.token_hex(4), task_id)
        self._waiting.append(item)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._drain())
        return {**asdict(item), "position": len(ahead)}

    def state(self) -> dict[str, Any]:
        """Bieżące zadanie z czasem trwania w sekundach, kolejka i ostatnie wyniki."""
        current = None
        if self._current is not None:
            duration = round(self._clock() - self._started)
            current = {**asdict(self._current), "duration_s": duration}
        return {
            "current": current,
            "queue": [asdict(item) for item in self._waiting],
            "finished": [asdict(item) for item in self._finished],
        }

    async def close(self) -> None:
        """Porzuć czekające zadania i przerwij bieżące (runner oznacza je jako `blocked`)."""
        for item in self._waiting:
            logger.warning("Zatrzymanie usługi: %s nie zostało uruchomione", item.task_id)
        self._waiting.clear()
        if self._worker is not None and not self._worker.done():
            self._worker.cancel()
            await asyncio.wait([self._worker])

    async def _drain(self) -> None:
        """Wykonuj zadania, aż kolejka się opróżni."""
        while self._waiting:
            item = self._waiting.popleft()
            self._current, self._started = item, self._clock()
            try:
                finished = await self._execute(item)
            finally:
                self._current = None
            self._finished.append(finished)

    async def _execute(self, item: QueuedRun) -> FinishedRun:
        """Jedno uruchomienie; żaden błąd nie zatrzymuje kolejki."""
        try:
            result = await self._runner.run(item.task_id)
        except (RunRefusedError, TaskClaimError, TaskFormatError, TaskNotFoundError) as error:
            logger.warning("Friday nie zaczął %s: %s", item.task_id, error)
            return FinishedRun(item.run_id, item.task_id, None, OUTCOME_REFUSED, str(error))
        except Exception as error:
            logger.exception("Nieoczekiwany błąd pracy nad %s", item.task_id)
            text = ERROR_TEXT.format(error=error)
            return FinishedRun(item.run_id, item.task_id, None, OUTCOME_ERROR, text)
        return FinishedRun(item.run_id, item.task_id, result.status, result.outcome, result.text)
