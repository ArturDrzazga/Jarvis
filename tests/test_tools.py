"""Testy narzędzi Jarvisa (bez modelu)."""

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from jarvis.agents import AGENTS
from jarvis.decisions import DecisionLog
from jarvis.inbox import InboxStore, parse_delegation, parse_run_target, parse_task_draft
from jarvis.memory import Memory
from jarvis.preferences import JarvisPreferences
from jarvis.profile import ProfileReader
from jarvis.tasks import TaskStore
from jarvis.tools import DELEGATE_DESCRIPTION, DELEGATE_SCHEMA, TOOL_NAMES, build_tools

NOW = datetime(2026, 12, 16, 10, 30)


@pytest.fixture
def store(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path, clock=lambda: NOW)


@pytest.fixture
def inbox(tmp_path: Path) -> InboxStore:
    return InboxStore(tmp_path, clock=lambda: NOW)


def call(store: TaskStore, name: str, args: dict[str, Any]) -> dict[str, Any]:
    vault = store.active_dir.parents[1]
    memory = Memory(vault, clock=lambda: NOW)
    decisions = DecisionLog(vault, clock=lambda: NOW)
    built = build_tools(
        store,
        InboxStore(vault),
        ProfileReader(vault),
        memory,
        decisions,
        JarvisPreferences(vault, decisions),
    )
    tools = {t.name: t for t in built}
    return asyncio.run(tools[name].handler(args))


def add_decision_template(vault: Path) -> None:
    path = vault / "90 Szablony" / "decyzja.md"
    path.parent.mkdir()
    path.write_text(
        "---\ndate: x\n---\n\n## Polecenie\n\n## Decyzja\n\n## Uzasadnienie\n", encoding="utf-8"
    )


def text(result: dict[str, Any]) -> str:
    return result["content"][0]["text"]


def test_tool_names() -> None:
    unused = Path("unused")
    tools = build_tools(
        TaskStore(unused),
        InboxStore(unused),
        ProfileReader(unused),
        Memory(unused),
        DecisionLog(unused),
        JarvisPreferences(unused, DecisionLog(unused)),
    )
    assert tuple(t.name for t in tools) == TOOL_NAMES
    assert TOOL_NAMES == (
        "delegate",
        "propose_task",
        "propose_run",
        "create_task",
        "list_tasks",
        "show_task",
        "read_profile",
        "remember",
        "recall",
        "record_decision",
        "update_preference",
    )


def test_delegate_creates_only_proposal(store: TaskStore, inbox: InboxStore) -> None:
    args = {"agent": "friday", "title": "Eksport", "goal": "PDF.", "criteria": "- [ ] test"}
    result = call(store, "delegate", args)
    assert "is_error" not in result
    assert "P-0001: zlecenie dla friday (Eksport)" in text(result)
    assert store.list() == []
    [proposal] = inbox.list()
    assert (proposal.type, proposal.status) == ("delegate", "pending")
    delegation = parse_delegation(proposal.content)
    assert (delegation.agent, delegation.draft.title) == ("friday", "Eksport")
    assert (delegation.draft.goal, delegation.draft.criteria) == ("PDF.", "- [ ] test")


@pytest.mark.parametrize(
    "change",
    [{"agent": "zenon"}, {"agent": None}, {"title": "A\nB"}, {"goal": ""}, {"criteria": " "}],
)
def test_delegate_invalid_values(
    store: TaskStore, inbox: InboxStore, change: dict[str, Any]
) -> None:
    args = {"agent": "friday", "title": "A", "goal": "g", "criteria": "c", **change}
    assert call(store, "delegate", args)["is_error"] is True
    assert inbox.list() == []


def test_delegate_tells_model_about_every_agent() -> None:
    assert DELEGATE_SCHEMA["properties"]["agent"]["enum"] == list(AGENTS) == ["friday"]
    for agent in AGENTS.values():
        assert f"- {agent.name}: {agent.description}" in DELEGATE_DESCRIPTION


def test_propose_task_creates_only_proposal(store: TaskStore, inbox: InboxStore) -> None:
    args = {"title": "Dodaj test", "goal": "Pokrycie.\r\nDrugi wiersz.", "criteria": "- [ ] test"}
    result = call(store, "propose_task", args)
    assert "is_error" not in result
    assert "P-0001: Dodaj test" in text(result)
    assert store.list() == []
    proposal = inbox.get("P-0001")
    assert (proposal.type, proposal.status) == ("task", "pending")
    draft = parse_task_draft(proposal.content)
    assert (draft.title, draft.goal, draft.criteria, draft.notes) == (
        "Dodaj test",
        "Pokrycie.\nDrugi wiersz.",
        "- [ ] test",
        "",
    )


@pytest.mark.parametrize(
    "args",
    [
        {"title": "", "goal": "g", "criteria": "c"},
        {"title": "A", "goal": " ", "criteria": "c"},
        {"title": "A", "goal": "g"},
        {"title": "A", "goal": None, "criteria": "c"},
        {"title": "A\nB", "goal": "g", "criteria": "c"},
        {"title": "A\rB", "goal": "g", "criteria": "c"},
        {"title": "A", "goal": "g\n\n## Kontekst\nx", "criteria": "c"},
        {"title": "A", "goal": "g\n\n## Notatki\nx", "criteria": "c"},
        {"title": "A", "goal": "g", "criteria": "c\n## Log wykonania\nx"},
    ],
)
def test_propose_task_invalid_values(
    store: TaskStore, inbox: InboxStore, args: dict[str, Any]
) -> None:
    result = call(store, "propose_task", args)
    assert result["is_error"] is True
    assert inbox.list() == []


@pytest.mark.parametrize("status", ["todo", "blocked"])
def test_propose_run_does_not_run(store: TaskStore, inbox: InboxStore, status: str) -> None:
    store.create("Pierwsze", goal="g", criteria="c")
    if status != "todo":
        store.update_status("T-0001", status)
    before = store.get("T-0001")
    result = call(store, "propose_run", {"task_id": "T-0001"})
    assert "is_error" not in result
    assert "P-0001" in text(result)
    proposal = inbox.get("P-0001")
    assert (proposal.type, proposal.status) == ("run", "pending")
    assert proposal.content == "T-0001 — Pierwsze"
    assert parse_run_target(proposal.content) == "T-0001"
    assert store.get("T-0001") == before


@pytest.mark.parametrize("task_id", ["T-0009", "../x", ""])
def test_propose_run_missing_task(store: TaskStore, inbox: InboxStore, task_id: str) -> None:
    result = call(store, "propose_run", {"task_id": task_id})
    assert result["is_error"] is True
    assert text(result) == f"Nie ma zadania {task_id}."
    assert inbox.list() == []


@pytest.mark.parametrize("steps", [["in_progress"], ["in_progress", "review", "done"]])
def test_propose_run_refuses_status(store: TaskStore, inbox: InboxStore, steps: list[str]) -> None:
    store.create("Pierwsze", goal="g", criteria="c")
    for status in steps:
        store.update_status("T-0001", status)
    result = call(store, "propose_run", {"task_id": "T-0001"})
    assert result["is_error"] is True
    assert steps[-1] in text(result)
    assert inbox.list() == []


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


def test_read_profile(store: TaskStore, tmp_path: Path) -> None:
    folder = tmp_path / "10 Profil"
    folder.mkdir()
    (folder / "O mnie.md").write_text("Lubię góry.", encoding="utf-8")
    result = call(store, "read_profile", {})
    assert "is_error" not in result
    assert text(result) == "### O mnie.md\n\nLubię góry."


def test_read_profile_without_notes(store: TaskStore, tmp_path: Path) -> None:
    result = call(store, "read_profile", {})
    assert "is_error" not in result
    assert "Profil jest pusty" in text(result)
    assert not (tmp_path / "10 Profil").exists()


def test_no_tool_writes_to_profile(store: TaskStore, tmp_path: Path) -> None:
    folder = tmp_path / "10 Profil"
    folder.mkdir()
    note = folder / "Preferencje.md"
    note.write_text("Mów krótko.", encoding="utf-8")
    before = note.stat().st_mtime_ns
    args = {"title": "../../10 Profil/X", "goal": "g", "criteria": "c", "task_id": "T-0001"}
    args |= {"text": "../../10 Profil/X", "query": "krótko"}
    args |= {"request": "../../10 Profil/X", "decision": "../../10 Profil/X"}
    args |= {"preference": "../../10 Profil/X", "agent": "friday"}
    add_decision_template(tmp_path)
    for name in ("create_task", *TOOL_NAMES):
        assert "is_error" not in call(store, name, args)
    assert list(folder.rglob("*")) == [note]
    assert note.read_text(encoding="utf-8") == "Mów krótko."
    assert note.stat().st_mtime_ns == before


def test_remember_and_recall(store: TaskStore, tmp_path: Path) -> None:
    result = call(store, "remember", {"text": "Lubię góry."})
    assert "is_error" not in result
    assert text(result) == "Zapisano w pamięci: 2026-12-16: Lubię góry."
    result = call(store, "recall", {"query": "góry"})
    assert "is_error" not in result
    assert text(result).startswith("### 50 Agenci/Jarvis/pamiec.md\n\n")
    assert "- 2026-12-16: Lubię góry." in text(result)


@pytest.mark.parametrize("args", [{}, {"text": " \n"}, {"text": "x" * 1001}])
def test_remember_invalid_text(store: TaskStore, tmp_path: Path, args: dict[str, Any]) -> None:
    assert call(store, "remember", args)["is_error"] is True
    assert not (tmp_path / "50 Agenci").exists()


def test_remember_reports_failed_write(store: TaskStore, tmp_path: Path) -> None:
    (tmp_path / "50 Agenci").write_text("plik zamiast folderu", encoding="utf-8")
    result = call(store, "remember", {"text": "Lubię góry."})
    assert result["is_error"] is True
    assert "Nie udało się zapisać" in text(result)


def test_recall_without_words_or_matches(store: TaskStore) -> None:
    assert call(store, "recall", {"query": "?!"})["is_error"] is True
    result = call(store, "recall", {"query": "góry"})
    assert "is_error" not in result
    assert "Nic nie znaleziono" in text(result)


DECISION_ARGS = {"title": "Baza", "request": "Bierzemy SQLite.", "decision": "Używamy SQLite."}


def test_record_decision(store: TaskStore, tmp_path: Path) -> None:
    add_decision_template(tmp_path)
    result = call(store, "record_decision", DECISION_ARGS | {"reason": "Jest prosta."})
    assert "is_error" not in result
    assert text(result) == "Zapisano decyzję: 2026-12-16 Baza.md"
    note = (tmp_path / "40 Decyzje" / "2026-12-16 Baza.md").read_text(encoding="utf-8")
    assert "## Polecenie\n\n> Bierzemy SQLite.\n\n## Decyzja\n\nUżywamy SQLite." in note
    assert "## Uzasadnienie\n\nJest prosta." in note
    assert "Używamy SQLite." in text(call(store, "recall", {"query": "SQLite"}))


@pytest.mark.parametrize("missing", ["title", "request", "decision"])
def test_record_decision_requires_fields(store: TaskStore, tmp_path: Path, missing: str) -> None:
    add_decision_template(tmp_path)
    assert call(store, "record_decision", DECISION_ARGS | {missing: " "})["is_error"] is True
    assert not (tmp_path / "40 Decyzje").exists()


def test_record_decision_reports_file_errors(store: TaskStore, tmp_path: Path) -> None:
    result = call(store, "record_decision", DECISION_ARGS)
    assert result["is_error"] is True
    assert "brak szablonu 90 Szablony/decyzja.md" in text(result)
    add_decision_template(tmp_path)
    (tmp_path / "40 Decyzje").write_text("plik zamiast folderu", encoding="utf-8")
    result = call(store, "record_decision", DECISION_ARGS)
    assert result["is_error"] is True
    assert "Nie udało się zapisać decyzji" in text(result)


def test_update_preference_adds_changes_and_removes(store: TaskStore, tmp_path: Path) -> None:
    add_decision_template(tmp_path)
    path = tmp_path / "50 Agenci" / "Jarvis" / "preferencje.md"
    result = call(store, "update_preference", {"request": "Bądź zwięzły.", "preference": "Krótko."})
    assert "is_error" not in result
    assert "Dodano preferencję: „Krótko.”" in text(result)
    args = {"request": "Jednak dłużej.", "preference": "Długo.", "replaces": "Krótko."}
    assert "is_error" not in call(store, "update_preference", args)
    assert path.read_text(encoding="utf-8") == "# Preferencje Jarvisa\n\n- Długo.\n"
    args = {"request": "Usuń to.", "replaces": "Długo."}
    assert "is_error" not in call(store, "update_preference", args)
    assert "Długo" not in path.read_text(encoding="utf-8")
    assert len(list((tmp_path / "40 Decyzje").iterdir())) == 3


def test_update_preference_reports_errors(store: TaskStore, tmp_path: Path) -> None:
    args = {"request": "Bądź zwięzły.", "preference": "Krótko."}
    result = call(store, "update_preference", args)
    assert result["is_error"] is True
    assert "brak szablonu decyzji 90 Szablony/decyzja.md" in text(result)
    add_decision_template(tmp_path)
    assert call(store, "update_preference", args | {"request": " "})["is_error"] is True
    assert call(store, "update_preference", {"request": "Zmień."})["is_error"] is True
    (tmp_path / "40 Decyzje").write_text("plik zamiast folderu", encoding="utf-8")
    result = call(store, "update_preference", args)
    assert result["is_error"] is True
    assert "Nie udało się zmienić preferencji" in text(result)
    assert not (tmp_path / "50 Agenci" / "Jarvis" / "preferencje.md").exists()
