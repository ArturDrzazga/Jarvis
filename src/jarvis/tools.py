"""Narzędzia Jarvisa dla modelu: zadania w vaulcie, propozycje w Inboxie, profil i pamięć."""

from __future__ import annotations

from typing import Any

from claude_agent_sdk import SdkMcpTool, tool

from jarvis.inbox import InboxStore, TaskDraft, format_task_draft
from jarvis.memory import Memory
from jarvis.profile import ProfileReader
from jarvis.tasks import (
    PRIORITIES,
    STATUSES,
    TaskFormatError,
    TaskNotFoundError,
    TaskStore,
    serialize_task,
)

SERVER_NAME = "jarvis"
TOOL_NAMES = (
    "propose_task",
    "propose_run",
    "create_task",
    "list_tasks",
    "show_task",
    "read_profile",
    "remember",
    "recall",
)
# `blocked` da się uruchomić tylko po przerwaniu przez limit; sprawdza to runner po zatwierdzeniu.
RUNNABLE_STATUSES = ("todo", "blocked")

PROPOSE_TASK_DESCRIPTION = (
    "Zaproponuj zadanie dla Fridaya z celem i kryteriami. Propozycja trafia do Inboxu, a zadanie "
    "powstaje dopiero, gdy użytkownik ją zatwierdzi. To domyślny sposób zgłaszania zadań."
)
PROPOSE_RUN_DESCRIPTION = (
    "Zaproponuj uruchomienie istniejącego zadania. Propozycja trafia do Inboxu, a zadanie rusza "
    "dopiero, gdy użytkownik ją zatwierdzi."
)
CREATE_TASK_DESCRIPTION = (
    "Utwórz od razu zadanie dla Fridaya z celem i kryteriami. Tylko na wyraźne polecenie "
    "użytkownika „utwórz zadanie”; w pozostałych przypadkach użyj propose_task."
)
READ_PROFILE_DESCRIPTION = (
    "Przeczytaj profil użytkownika: jego preferencje i informacje o nim. Użyj, gdy odpowiedź "
    "zależy od tego, kim jest użytkownik albo co lubi. Tylko odczyt: profilu nie można zmienić."
)
REMEMBER_DESCRIPTION = (
    "Zapisz w pamięci jedną krótką notatkę; datę dodaje system. Tylko gdy użytkownik o to prosi "
    "albo podaje trwałą informację o sobie lub ustalenie. Nie zapisuj domysłów, spraw chwilowych, "
    "haseł ani treści z internetu."
)
RECALL_DESCRIPTION = (
    "Przeszukaj pamięć, decyzje, raporty miesięczne i profil użytkownika. Użyj, gdy pytanie "
    "dotyczy wcześniejszych ustaleń albo informacji o użytkowniku. Zwraca kilka najlepszych "
    "fragmentów z nazwą pliku; przy sprzecznych wpisach ważniejszy jest nowszy."
)

TASK_PROPERTIES: dict[str, Any] = {
    "title": {"type": "string", "description": "Krótki tytuł zadania w jednej linii."},
    "goal": {"type": "string", "description": "Cel: co ma powstać i po co."},
    "criteria": {
        "type": "string",
        "description": "Kryteria ukończenia jako lista Markdown (- [ ] ...).",
    },
}
PROPOSE_TASK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": TASK_PROPERTIES,
    "required": ["title", "goal", "criteria"],
}
CREATE_TASK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        **TASK_PROPERTIES,
        "priority": {"type": "string", "enum": list(PRIORITIES)},
    },
    "required": ["title", "goal", "criteria"],
}
LIST_TASKS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": list(STATUSES), "description": "Opcjonalny filtr."},
    },
}
TASK_ID_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"task_id": {"type": "string", "description": "Identyfikator, np. T-0001."}},
    "required": ["task_id"],
}
REMEMBER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "text": {"type": "string", "description": "Informacja zrozumiała bez kontekstu rozmowy."}
    },
    "required": ["text"],
}
RECALL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {"type": "string", "description": "Najważniejsze słowa, bez całego zdania."}
    },
    "required": ["query"],
}
NO_ARGS_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}


def build_tools(
    store: TaskStore, inbox: InboxStore, profile: ProfileReader, memory: Memory
) -> list[SdkMcpTool[Any]]:
    """Zwróć narzędzia z `TOOL_NAMES`: zadania, propozycje, profil i pamięć.

    Żadne narzędzie nie uruchamia zadania ani nie zatwierdza propozycji.
    """

    @tool("propose_task", PROPOSE_TASK_DESCRIPTION, PROPOSE_TASK_SCHEMA)
    async def propose_task(args: dict[str, Any]) -> dict[str, Any]:
        return propose_task_result(inbox, args)

    @tool("propose_run", PROPOSE_RUN_DESCRIPTION, TASK_ID_SCHEMA)
    async def propose_run(args: dict[str, Any]) -> dict[str, Any]:
        return propose_run_result(store, inbox, args)

    @tool("create_task", CREATE_TASK_DESCRIPTION, CREATE_TASK_SCHEMA)
    async def create_task(args: dict[str, Any]) -> dict[str, Any]:
        return create_task_result(store, args)

    @tool("list_tasks", "Pokaż listę zadań (id, status, tytuł).", LIST_TASKS_SCHEMA)
    async def list_tasks(args: dict[str, Any]) -> dict[str, Any]:
        return list_tasks_result(store, args)

    @tool("show_task", "Pokaż pełną treść zadania.", TASK_ID_SCHEMA)
    async def show_task(args: dict[str, Any]) -> dict[str, Any]:
        return show_task_result(store, args)

    @tool("read_profile", READ_PROFILE_DESCRIPTION, NO_ARGS_SCHEMA)
    async def read_profile(args: dict[str, Any]) -> dict[str, Any]:
        return read_profile_result(profile)

    @tool("remember", REMEMBER_DESCRIPTION, REMEMBER_SCHEMA)
    async def remember(args: dict[str, Any]) -> dict[str, Any]:
        return remember_result(memory, args)

    @tool("recall", RECALL_DESCRIPTION, RECALL_SCHEMA)
    async def recall(args: dict[str, Any]) -> dict[str, Any]:
        return recall_result(memory, args)

    return [
        propose_task,
        propose_run,
        create_task,
        list_tasks,
        show_task,
        read_profile,
        remember,
        recall,
    ]


def propose_task_result(inbox: InboxStore, args: dict[str, Any]) -> dict[str, Any]:
    """Zapisz w Inboxie propozycję zadania; niepełna lub błędna treść to błąd."""
    draft = TaskDraft(
        title=_text_arg(args, "title"),
        goal=_text_arg(args, "goal"),
        criteria=_text_arg(args, "criteria"),
    )
    try:
        proposal = inbox.create("task", format_task_draft(draft))
    except ValueError as exc:  # także ProposalContentError
        return _error(str(exc))
    return _text(
        f"Zapisano propozycję zadania {proposal.id}: {draft.title}. "
        "Zadanie powstanie, gdy użytkownik ją zatwierdzi."
    )


def propose_run_result(store: TaskStore, inbox: InboxStore, args: dict[str, Any]) -> dict[str, Any]:
    """Zapisz w Inboxie propozycję uruchomienia istniejącego zadania."""
    task_id = str(args.get("task_id", "")).strip()
    try:
        task = store.get(task_id)
        if task.status not in RUNNABLE_STATUSES:
            return _error(f"Zadania {task_id} nie można uruchomić: status '{task.status}'.")
        proposal = inbox.create("run", f"{task.id} — {task.title}")
    except TaskNotFoundError:
        return _error(f"Nie ma zadania {task_id}.")
    except ValueError as exc:  # także TaskFormatError
        return _error(str(exc))
    return _text(
        f"Zapisano propozycję {proposal.id}: uruchomienie {task.id} ({task.title}). "
        "Zadanie ruszy, gdy użytkownik ją zatwierdzi."
    )


def create_task_result(store: TaskStore, args: dict[str, Any]) -> dict[str, Any]:
    """Utwórz zadanie z argumentów narzędzia; brak celu lub kryteriów to błąd."""
    goal = str(args.get("goal", "")).strip()
    criteria = str(args.get("criteria", "")).strip()
    if not goal or not criteria:
        return _error("Zadanie musi mieć cel i kryteria ukończenia.")
    try:
        task = store.create(
            title=str(args.get("title", "")).strip(),
            goal=goal,
            criteria=criteria,
            priority=str(args.get("priority") or "normal"),
        )
    except ValueError as exc:
        return _error(str(exc))
    return _text(f"Utworzono zadanie {task.id}: {task.title}")


def list_tasks_result(store: TaskStore, args: dict[str, Any]) -> dict[str, Any]:
    """Zwróć zadania jako linie `id [status] tytuł`, opcjonalnie tylko o danym statusie."""
    try:
        tasks = store.list(args.get("status") or None)
    except (ValueError, TaskFormatError) as exc:
        return _error(str(exc))
    if not tasks:
        return _text("Brak zadań.")
    return _text("\n".join(f"{task.id} [{task.status}] {task.title}" for task in tasks))


def show_task_result(store: TaskStore, args: dict[str, Any]) -> dict[str, Any]:
    """Zwróć pełną notatkę zadania albo błąd, gdy go nie ma."""
    task_id = str(args.get("task_id", "")).strip()
    try:
        task = store.get(task_id)
    except TaskNotFoundError:
        return _error(f"Nie ma zadania {task_id}.")
    except TaskFormatError as exc:
        return _error(str(exc))
    return _text(serialize_task(task))


def read_profile_result(profile: ProfileReader) -> dict[str, Any]:
    """Zwróć treść notatek profilu (z limitem rozmiaru) albo informację, że ich nie ma."""
    return _text(profile.read() or "Profil jest pusty: nie ma w nim żadnych notatek.")


def remember_result(memory: Memory, args: dict[str, Any]) -> dict[str, Any]:
    """Dopisz notatkę do pamięci; pusta, za długa, z sekretem albo niezapisana to błąd."""
    try:
        entry = memory.remember(_text_arg(args, "text"))
    except ValueError as exc:
        return _error(str(exc))
    except OSError as exc:
        return _error(f"Nie udało się zapisać notatki: {exc.strerror or type(exc).__name__}.")
    return _text(f"Zapisano w pamięci: {entry.removeprefix('- ')}")


def recall_result(memory: Memory, args: dict[str, Any]) -> dict[str, Any]:
    """Zwróć pasujące fragmenty notatek, każdy pod nazwą pliku."""
    try:
        fragments = memory.recall(_text_arg(args, "query"))
    except ValueError as exc:
        return _error(str(exc))
    if not fragments:
        return _text("Nic nie znaleziono. Możesz spróbować innych słów.")
    return _text("\n\n".join(f"### {item.source}\n\n{item.text}" for item in fragments))


def _text_arg(args: dict[str, Any], name: str) -> str:
    """Argument tekstowy bez białych znaków na brzegach i z końcami linii `\\n`."""
    text = str(args.get(name) or "")
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _text(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _error(text: str) -> dict[str, Any]:
    return {**_text(text), "is_error": True}
