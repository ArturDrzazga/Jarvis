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

from jarvis.friday import LimitPause, RunRefusedError, RunResult
from jarvis.tasks import TaskClaimError, TaskFormatError, TaskNotFoundError

OUTCOME_REFUSED = "refused"
OUTCOME_ERROR = "error"
OUTCOME_INTERRUPTED = "interrupted"
DUPLICATE_TEXT = "Zadanie {task_id} jest już w toku albo czeka w kolejce."
ERROR_TEXT = "Nieoczekiwany błąd: {error}. Szczegóły są w logu usługi."
INTERRUPTED_TEXT = "Zatrzymano usługę w trakcie pracy."
DROPPED_TEXT = "Zatrzymano usługę, zanim przyszła kolej na to zadanie. Uruchom je ponownie."
FINISHED_LIMIT = 20  # tyle ostatnich wyników pamięta usługa (do restartu)

logger = logging.getLogger(__name__)


class TaskRunner(Protocol):
    """To, czego kolejka potrzebuje od runnera Fridaya (w testach atrapa)."""

    def check(self, task_id: str, repo: bool = True) -> None:
        """Rzuć wyjątek, gdy zadania nie można uruchomić; `repo` sprawdza też repozytorium."""
        ...

    def check_repo(self) -> None:
        """Rzuć wyjątek, gdy repozytorium nie jest gotowe na nowe zadanie."""
        ...

    async def run(self, task_id: str) -> RunResult:
        """Wykonaj zadanie i zwróć wynik."""
        ...

    async def resume(self, task_id: str, pause: LimitPause) -> RunResult:
        """Wznów zadanie, o ile nadal wstrzymuje je limit `pause`."""
        ...


@dataclass(frozen=True)
class QueuedRun:
    """Przyjęte uruchomienie; `run_id` odróżnia kolejne uruchomienia tego samego zadania.

    `pause` ma tylko automatyczne wznowienie po limicie.
    """

    run_id: str
    task_id: str
    pause: LimitPause | None = None

    def public(self) -> dict[str, Any]:
        """Pola dla API."""
        return {"run_id": self.run_id, "task_id": self.task_id}


@dataclass(frozen=True)
class FinishedRun:
    """Wynik uruchomienia.

    `outcome` jak w `RunResult` albo `refused` (Friday nie zaczął, zadanie bez zmian), `error`
    (nieoczekiwany wyjątek) i `interrupted` (zatrzymano usługę). W tych trzech przypadkach
    `status` to `None`.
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
    `on_finish` dostaje każdy wynik, także odmowę i przerwanie; jego błąd trafia tylko do logu.
    """

    def __init__(
        self,
        runner: TaskRunner,
        clock: Callable[[], float] = time.monotonic,
        on_finish: Callable[[FinishedRun], object] | None = None,
    ) -> None:
        self._runner = runner
        self._clock = clock
        self._on_finish = on_finish
        self._waiting: deque[QueuedRun] = deque()
        self._finished: deque[FinishedRun] = deque(maxlen=FINISHED_LIMIT)
        self._current: QueuedRun | None = None
        self._started = 0.0
        self._worker: asyncio.Task[None] | None = None

    def submit(
        self,
        task_id: str,
        on_accept: Callable[[], object] | None = None,
        pause: LimitPause | None = None,
    ) -> dict[str, Any]:
        """Przyjmij zadanie: `{run_id, task_id, position}`; `position` to liczba zadań przed nim.

        Odmowa to wyjątek z `TaskRunner.check`. Repozytorium jest sprawdzane od razu tylko przy
        pustej kolejce, bo w trakcie pracy Fridaya ma niezacommitowane zmiany; przed startem
        i tak sprawdza je `run`. `on_accept` jest wołane przed dodaniem do kolejki, a jego
        wyjątek je wstrzymuje. `pause` oznacza automatyczne wznowienie: ruszy tylko, gdy zadanie
        nadal wstrzymuje ten sam limit. Metoda nie oddaje sterowania pętli zdarzeń.
        """
        ahead = self._ahead()
        if any(item.task_id == task_id for item in ahead):
            raise RunRefusedError(DUPLICATE_TEXT.format(task_id=task_id))
        self._runner.check(task_id, repo=not ahead)
        if on_accept is not None:
            on_accept()
        return self._add(task_id, pause)

    def submit_new(self, create: Callable[[], str]) -> dict[str, Any]:
        """Utwórz zadanie przez `create` (zwraca jego ID) i dodaj je do kolejki; wynik jak `submit`.

        Repozytorium jest sprawdzane przed `create`, na tych samych zasadach co w `submit`, więc
        odmowa nie zostawia zadania. Metoda nie oddaje sterowania pętli zdarzeń.
        """
        if not self._ahead():
            self._runner.check_repo()
        return self._add(create())

    @property
    def busy(self) -> bool:
        """Czy jakieś zadanie trwa albo czeka."""
        return bool(self._ahead())

    def _ahead(self) -> list[QueuedRun]:
        """Bieżące i czekające zadania."""
        return [*([self._current] if self._current else []), *self._waiting]

    def _add(self, task_id: str, pause: LimitPause | None = None) -> dict[str, Any]:
        """Dopisz przyjęte zadanie na koniec kolejki i w razie potrzeby wznów jej pracę."""
        position = len(self._ahead())
        item = QueuedRun(secrets.token_hex(4), task_id, pause)
        self._waiting.append(item)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._drain())
        return {**item.public(), "position": position}

    def state(self) -> dict[str, Any]:
        """Bieżące zadanie z czasem trwania w sekundach, kolejka i ostatnie wyniki."""
        current = None
        if self._current is not None:
            duration = round(self._clock() - self._started)
            current = {**self._current.public(), "duration_s": duration}
        return {
            "current": current,
            "queue": [item.public() for item in self._waiting],
            "finished": [asdict(item) for item in self._finished],
        }

    async def close(self) -> None:
        """Porzuć czekające zadania i przerwij bieżące (runner oznacza je jako `blocked`)."""
        dropped = list(self._waiting)
        self._waiting.clear()
        if self._worker is not None and not self._worker.done():
            self._worker.cancel()
            await asyncio.wait([self._worker])
        for item in dropped:
            logger.warning("Zatrzymanie usługi: %s nie zostało uruchomione", item.task_id)
            self._finish(_without_status(item, OUTCOME_REFUSED, DROPPED_TEXT))

    async def _drain(self) -> None:
        """Wykonuj zadania, aż kolejka się opróżni."""
        while self._waiting:
            item = self._waiting.popleft()
            self._current, self._started = item, self._clock()
            try:
                finished = await self._execute(item)
            except asyncio.CancelledError:  # zatrzymanie usługi; runner zablokował już zadanie
                self._finish(_without_status(item, OUTCOME_INTERRUPTED, INTERRUPTED_TEXT))
                raise
            finally:
                self._current = None
            self._finish(finished)

    def _finish(self, finished: FinishedRun) -> None:
        """Zapamiętaj wynik i przekaż go do `on_finish`."""
        self._finished.append(finished)
        if self._on_finish is None:
            return
        try:
            self._on_finish(finished)
        except Exception:
            logger.exception("Nie udało się zgłosić wyniku %s", finished.task_id)

    async def _execute(self, item: QueuedRun) -> FinishedRun:
        """Jedno uruchomienie; żaden błąd nie zatrzymuje kolejki."""
        try:
            if item.pause is None:
                result = await self._runner.run(item.task_id)
            else:
                result = await self._runner.resume(item.task_id, item.pause)
        except (RunRefusedError, TaskClaimError, TaskFormatError, TaskNotFoundError) as error:
            logger.warning("Friday nie zaczął %s: %s", item.task_id, error)
            return _without_status(item, OUTCOME_REFUSED, str(error))
        except Exception as error:
            logger.exception("Nieoczekiwany błąd pracy nad %s", item.task_id)
            return _without_status(item, OUTCOME_ERROR, ERROR_TEXT.format(error=error))
        return FinishedRun(item.run_id, item.task_id, result.status, result.outcome, result.text)


def _without_status(item: QueuedRun, outcome: str, text: str) -> FinishedRun:
    """Wynik uruchomienia, którego runner nie zakończył zwykłą drogą."""
    return FinishedRun(item.run_id, item.task_id, None, outcome, text)
