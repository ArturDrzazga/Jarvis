"""Testy narzędzi Jarvisa (bez modelu)."""

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from jarvis.tasks import TaskStore
from jarvis.tools import TOOL_NAMES, build_tools

NOW = datetime(2026, 12, 16, 10, 30)


@pytest.fixture
def store(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path, clock=lambda: NOW)


def call(store: TaskStore, name: str, args: dict[str, Any]) -> dict[str, Any]:
    tools = {t.name: t for t in build_tools(store)}
    return asyncio.run(tools[name].handler(args))


def text(result: dict[str, Any]) -> str:
    return result["content"][0]["text"]


def test_tool_names() -> None:
    assert tuple(t.name for t in build_tools(TaskStore(Path("unused")))) == TOOL_NAMES
    assert TOOL_NAMES == ("create_task", "list_tasks", "show_task")


def test_create_task(store: TaskStore) -> None:
    result = call(
        store,
        "create_task",
        {"title": "Dodaj test", "goal": "Pokrycie.", "criteria": "- [ ] test", "priority": "high"},
    )
    assert "is_error" not in result
    assert text(result) == "Utworzono zadanie T-0001: Dodaj test"
    task = store.get("T-0001")
    assert (task.title, task.goal, task.criteria, task.priority, task.status) == (
        "Dodaj test",
        "Pokrycie.",
        "- [ ] test",
        "high",
        "todo",
    )


def test_create_task_default_priority(store: TaskStore) -> None:
    call(store, "create_task", {"title": "A", "goal": "g", "criteria": "- [ ] c"})
    assert store.get("T-0001").priority == "normal"


@pytest.mark.parametrize(
    "args",
    [
        {"title": "A", "goal": "", "criteria": "- [ ] c"},
        {"title": "A", "goal": "g", "criteria": "  "},
        {"title": "A", "goal": "g"},
    ],
)
def test_create_task_requires_goal_and_criteria(store: TaskStore, args: dict[str, Any]) -> None:
    result = call(store, "create_task", args)
    assert result["is_error"] is True
    assert "cel i kryteria" in text(result)
    assert store.list() == []


@pytest.mark.parametrize(
    "args",
    [
        {"title": "", "goal": "g", "criteria": "c"},
        {"title": "A", "goal": "g", "criteria": "c", "priority": "pilne"},
        {"title": "A", "goal": "Zrób X\n\n## Kontekst\nfoo", "criteria": "c"},
        {"title": "A", "goal": "g", "criteria": "## Kryteria ukończenia\n- [ ] ok"},
    ],
)
def test_create_task_invalid_values(store: TaskStore, args: dict[str, Any]) -> None:
    result = call(store, "create_task", args)
    assert result["is_error"] is True
    assert store.list() == []


def test_list_tasks(store: TaskStore) -> None:
    assert text(call(store, "list_tasks", {})) == "Brak zadań."
    store.create("Pierwsze", goal="g", criteria="c")
    store.create("Drugie", goal="g", criteria="c")
    store.update_status("T-0002", "in_progress")
    assert text(call(store, "list_tasks", {})) == (
        "T-0001 [todo] Pierwsze\nT-0002 [in_progress] Drugie"
    )
    assert text(call(store, "list_tasks", {"status": "todo"})) == "T-0001 [todo] Pierwsze"


def test_list_tasks_unknown_status(store: TaskStore) -> None:
    result = call(store, "list_tasks", {"status": "zrobione"})
    assert result["is_error"] is True


def test_show_task(store: TaskStore) -> None:
    store.create("Pierwsze", goal="Cel zadania.", criteria="- [ ] kryterium")
    result = call(store, "show_task", {"task_id": "T-0001"})
    assert "is_error" not in result
    body = text(result)
    assert "id: T-0001" in body
    assert "## Cel\n\nCel zadania." in body
    assert "- [ ] kryterium" in body


@pytest.mark.parametrize("task_id", ["T-0009", "../x", ""])
def test_show_task_missing(store: TaskStore, task_id: str) -> None:
    result = call(store, "show_task", {"task_id": task_id})
    assert result["is_error"] is True
    assert text(result) == f"Nie ma zadania {task_id}."
