"""Narzędzia Jarvisa dla modelu: tworzenie, lista i podgląd zadań w vaulcie."""

from __future__ import annotations

from typing import Any

from claude_agent_sdk import SdkMcpTool, tool

from jarvis.tasks import (
    PRIORITIES,
    STATUSES,
    TaskFormatError,
    TaskNotFoundError,
    TaskStore,
    serialize_task,
)

SERVER_NAME = "jarvis"
TOOL_NAMES = ("create_task", "list_tasks", "show_task")

CREATE_TASK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "Krótki tytuł zadania w jednej linii."},
        "goal": {"type": "string", "description": "Cel: co ma powstać i po co."},
        "criteria": {
            "type": "string",
            "description": "Kryteria ukończenia jako lista Markdown (- [ ] ...).",
        },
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
SHOW_TASK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"task_id": {"type": "string", "description": "Identyfikator, np. T-0001."}},
    "required": ["task_id"],
}


def build_tools(store: TaskStore) -> list[SdkMcpTool[Any]]:
    """Zwróć narzędzia `create_task`, `list_tasks`, `show_task` działające na `store`."""

    @tool("create_task", "Utwórz zadanie dla Fridaya z celem i kryteriami.", CREATE_TASK_SCHEMA)
    async def create_task(args: dict[str, Any]) -> dict[str, Any]:
        return create_task_result(store, args)

    @tool("list_tasks", "Pokaż listę zadań (id, status, tytuł).", LIST_TASKS_SCHEMA)
    async def list_tasks(args: dict[str, Any]) -> dict[str, Any]:
        return list_tasks_result(store, args)

    @tool("show_task", "Pokaż pełną treść zadania.", SHOW_TASK_SCHEMA)
    async def show_task(args: dict[str, Any]) -> dict[str, Any]:
        return show_task_result(store, args)

    return [create_task, list_tasks, show_task]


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


def _text(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _error(text: str) -> dict[str, Any]:
    return {**_text(text), "is_error": True}
