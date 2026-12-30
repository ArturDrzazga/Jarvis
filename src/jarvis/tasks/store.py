"""Przechowywanie zadań jako notatek w vaulcie (aktywne i archiwum)."""

from __future__ import annotations

import builtins
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from jarvis.tasks.model import (
    ALLOWED_TRANSITIONS,
    DEFAULT_AGENT,
    DEFAULT_PRIORITY,
    PRIORITIES,
    STATUSES,
    Task,
)
from jarvis.tasks.parser import ID_PATTERN, TaskFormatError, read_task, serialize_task

TASKS_DIR = "20 Zadania"
ACTIVE_DIR = "Aktywne"
ARCHIVE_DIR = "Archiwum"
CREATED_LOG_ENTRY = "utworzono zadanie"
UNBLOCKED_LOG_ENTRY = "odblokowano zadanie"
RESTART_LOG_ENTRY = "przerwane: restart usługi"
UNFINISHED_STATUSES = frozenset({"in_progress", "review"})
STALE_LOCK_AGE = timedelta(hours=1)
SECTION_PREFIX = "## "
NOT_TODO_TEXT = "Zadania {task_id} nie można zająć: status '{status}', wymagany 'todo'."
CHANGED_TEXT = "Zadanie {task_id} zmieniono tuż przed startem, więc praca się nie zaczęła."

logger = logging.getLogger(__name__)


class TaskNotFoundError(LookupError):
    """Nie ma zadania o podanym identyfikatorze."""


class InvalidTransitionError(ValueError):
    """Zmiana statusu niezgodna z dozwolonymi przejściami."""


class TaskClaimError(RuntimeError):
    """Zadania nie można zająć: nie jest `todo` albo zajmuje je ktoś inny."""


class TaskStore:
    """Zadania w `<vault>/20 Zadania/Aktywne/`; zadania `done` w `Archiwum/`.

    `clock` zwraca bieżący czas lokalny (w testach można podać stały).
    """

    def __init__(self, vault_dir: Path, clock: Callable[[], datetime] = datetime.now) -> None:
        self.active_dir = vault_dir / TASKS_DIR / ACTIVE_DIR
        self.archive_dir = vault_dir / TASKS_DIR / ARCHIVE_DIR
        self._clock = clock

    def create(
        self,
        title: str,
        goal: str = "",
        criteria: str = "",
        notes: str = "",
        agent: str = DEFAULT_AGENT,
        priority: str = DEFAULT_PRIORITY,
    ) -> Task:
        """Utwórz nowe zadanie `todo` z kolejnym wolnym identyfikatorem."""
        if not title.strip() or "\n" in title:
            raise ValueError("Tytuł zadania musi być niepustym tekstem w jednej linii.")
        if priority not in PRIORITIES:
            raise ValueError(f"Niedozwolony priorytet {priority!r}.")
        for text in (goal, criteria, notes):
            _check_section_text(text)
        now = self._clock()
        task = Task(
            id=self._next_id(),
            title=title,
            status="todo",
            created=now.date(),
            updated=now.date(),
            agent=agent,
            priority=priority,
            goal=goal.strip("\n"),
            criteria=criteria.strip("\n"),
            notes=notes.strip("\n"),
            log=_log_line(now, CREATED_LOG_ENTRY),
        )
        self.active_dir.mkdir(parents=True, exist_ok=True)
        with (self.active_dir / f"{task.id}.md").open("x", encoding="utf-8", newline="\n") as file:
            file.write(serialize_task(task))
        return task

    def get(self, task_id: str) -> Task:
        """Zwróć zadanie o podanym identyfikatorze (aktywne lub z archiwum)."""
        return _read_checked(self._path(task_id))

    def list(self, status: str | None = None) -> builtins.list[Task]:
        """Zwróć zadania z obu folderów posortowane po `id`, opcjonalnie tylko o danym statusie.

        Notatka, której nie da się odczytać, jest pomijana z ostrzeżeniem w logu.
        """
        if status is not None and status not in STATUSES:
            raise ValueError(f"Nieznany status {status!r}.")
        tasks = []
        for path in self._task_files():
            try:
                tasks.append(_read_checked(path))
            except (OSError, ValueError) as error:  # ValueError: także zły format i kodowanie
                logger.warning("Pominięto notatkę zadania %s: %s", path.name, error)
        tasks.sort(key=lambda task: task.id)
        return [task for task in tasks if status is None or task.status == status]

    def update_status(self, task_id: str, new_status: str) -> Task:
        """Zmień status zgodnie z dozwolonymi przejściami; `done` przenosi zadanie do archiwum."""
        path = self._path(task_id)
        task = _read_checked(path)
        if new_status not in ALLOWED_TRANSITIONS.get(task.status, frozenset()):
            raise InvalidTransitionError(
                f"Zadanie {task_id}: niedozwolone przejście '{task.status}' → '{new_status}'."
            )
        now = self._clock()
        changed = replace(
            task,
            status=new_status,
            updated=now.date(),
            log=_append(task.log, _log_line(now, f"status: {task.status} → {new_status}")),
        )
        if new_status == "done":
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            _write(self.archive_dir / path.name, changed)
            if path.parent != self.archive_dir:  # zadanie mogło już leżeć w archiwum
                path.unlink()
        else:
            _write(path, changed)
        return changed

    def claim(
        self,
        task_id: str,
        resume_blocked: bool = False,
        unchanged: Callable[[Task], bool] | None = None,
    ) -> Task:
        """Zajmij zadanie: `todo → in_progress` pod plikiem blokady `.<id>.lock`.

        Blokada obejmuje odczyt, sprawdzenie statusu i zapis, więc z kilku równoczesnych
        wywołań tylko jedno się powiedzie. Pozostałe (i każde późniejsze, bo status nie jest
        już `todo`) kończą się `TaskClaimError`. Z `resume_blocked` zadanie `blocked` też
        można zająć (`blocked → todo → in_progress`), np. po wyczerpaniu limitu. `unchanged`
        sprawdza zadanie pod blokadą; `False` → `TaskClaimError`, a zadanie zostaje bez zmian.
        """
        with self._locked(task_id):
            task = self.get(task_id)
            if unchanged is not None and not unchanged(task):
                raise TaskClaimError(CHANGED_TEXT.format(task_id=task_id))
            if task.status == "blocked" and resume_blocked:
                task = self.update_status(task_id, "todo")
            if task.status != "todo":
                raise TaskClaimError(NOT_TODO_TEXT.format(task_id=task_id, status=task.status))
            return self.update_status(task_id, "in_progress")

    def unblock(self, task_id: str) -> Task:
        """Odblokuj zadanie: `blocked → todo`, pod tą samą blokadą co `claim`.

        Wpis w logu unieważnia znacznik limitu, więc następne `run` zaczyna od nowa.
        """
        with self._locked(task_id):
            status = self.get(task_id).status
            if status != "blocked":
                raise InvalidTransitionError(
                    f"Zadania {task_id} nie można odblokować: status '{status}', "
                    "wymagany 'blocked'."
                )
            self.append_log(task_id, UNBLOCKED_LOG_ENTRY)
            return self.update_status(task_id, "todo")

    def block_unfinished(self, task_id: str, entry: str) -> bool:
        """Zablokuj z wpisem `entry` zadanie w `in_progress` lub `review`; inne zostaw bez zmian.

        Zwraca, czy zadanie zostało zablokowane.
        """
        if self.get(task_id).status not in UNFINISHED_STATUSES:
            return False
        self.append_log(task_id, entry)
        self.update_status(task_id, "blocked")
        return True

    def recover_abandoned(self) -> builtins.list[str]:
        """Posprzątaj po przerwanej usłudze; wołać tylko, gdy żaden runner nie pracuje.

        Zadania w toku dostają `blocked`, a pliki `.lock` starsze niż `STALE_LOCK_AGE` znikają.
        Uszkodzona notatka lub błąd pliku daje ostrzeżenie w logu. Zwraca id zablokowanych zadań.
        """
        self._remove_stale_locks()
        blocked = []
        for task_id in sorted({path.stem for path in self._task_files()}):
            try:
                if self.block_unfinished(task_id, RESTART_LOG_ENTRY):
                    blocked.append(task_id)
            except (OSError, ValueError) as error:  # ValueError: także zły format i kodowanie
                logger.warning("Nie sprawdzono zadania %s po restarcie: %s", task_id, error)
        return blocked

    def _remove_stale_locks(self) -> None:
        """Usuń pliki blokady pozostawione przez przerwany proces."""
        limit = (self._clock() - STALE_LOCK_AGE).timestamp()
        for lock in self.active_dir.glob(".T-*.lock"):
            try:
                if lock.stat().st_mtime < limit:
                    lock.unlink()
                    logger.warning("Usunięto stary plik blokady %s", lock.name)
            except OSError as error:
                logger.warning("Nie usunięto pliku blokady %s: %s", lock.name, error)

    @contextmanager
    def _locked(self, task_id: str) -> Iterator[None]:
        """Plik blokady `.<id>.lock` na czas bloku; zajęty → `TaskClaimError`."""
        self._path(task_id)
        self.active_dir.mkdir(parents=True, exist_ok=True)
        lock = self.active_dir / f".{task_id}.lock"
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            raise TaskClaimError(
                f"Zadanie {task_id} jest właśnie zajmowane (plik blokady {lock})."
            ) from None
        try:
            yield
        finally:
            lock.unlink()

    def append_log(self, task_id: str, text: str) -> Task:
        """Dopisz wpis `- YYYY-MM-DD HH:MM — text` na koniec logu wykonania."""
        if not text.strip() or "\n" in text:
            raise ValueError("Wpis logu musi być niepustym tekstem w jednej linii.")
        path = self._path(task_id)
        task = _read_checked(path)
        now = self._clock()
        changed = replace(
            task, updated=now.date(), log=_append(task.log, _log_line(now, text.strip()))
        )
        _write(path, changed)
        return changed

    def _path(self, task_id: str) -> Path:
        """Ścieżka pliku zadania; najpierw folder aktywnych, potem archiwum."""
        if not ID_PATTERN.fullmatch(task_id):
            raise TaskNotFoundError(f"Niepoprawny identyfikator zadania {task_id!r}.")
        for folder in (self.active_dir, self.archive_dir):
            path = folder / f"{task_id}.md"
            if path.is_file():
                return path
        raise TaskNotFoundError(f"Nie znaleziono zadania {task_id}.")

    def _task_files(self) -> builtins.list[Path]:
        """Pliki `T-NNNN.md` z folderu aktywnych i archiwum."""
        return [
            path
            for folder in (self.active_dir, self.archive_dir)
            if folder.is_dir()
            for path in folder.glob("T-*.md")
            if ID_PATTERN.fullmatch(path.stem)
        ]

    def _next_id(self) -> str:
        """Kolejny identyfikator po największym istniejącym (w obu folderach)."""
        numbers = [int(path.stem[2:]) for path in self._task_files()]
        number = max(numbers, default=0) + 1
        if number > 9999:
            raise ValueError("Wyczerpano identyfikatory zadań (T-9999).")
        return f"T-{number:04d}"


def _read_checked(path: Path) -> Task:
    """Wczytaj zadanie i sprawdź, że `id` zgadza się z nazwą pliku."""
    task = read_task(path)
    if task.id != path.stem:
        raise TaskFormatError(f"{path.name}: pole 'id' ({task.id}) różni się od nazwy pliku.")
    return task


def _write(path: Path, task: Task) -> None:
    """Zapisz zadanie atomowo (plik tymczasowy + zamiana)."""
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(serialize_task(task), encoding="utf-8", newline="\n")
    os.replace(temp, path)


def _check_section_text(text: str) -> None:
    """Odrzuć treść, której parser nie odczyta: linia `## ` zaczęłaby nową sekcję."""
    if any(line.startswith(SECTION_PREFIX) for line in text.split("\n")):
        raise ValueError(
            "Treść zadania nie może zawierać linii zaczynających się od '## ' "
            "(to nagłówki sekcji notatki); użyj '### ' albo zwykłego tekstu."
        )


def _log_line(moment: datetime, text: str) -> str:
    return f"- {moment:%Y-%m-%d %H:%M} — {text}"


def _append(log: str, line: str) -> str:
    return f"{log}\n{line}" if log else line
