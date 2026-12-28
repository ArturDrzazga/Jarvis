"""Testy runnera Fridaya z atrapą SDK: sukces, błąd i timeout (bez modelu)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    CLIConnectionError,
    ResultMessage,
    TextBlock,
)

from jarvis.friday import (
    FORBIDDEN_TOOLS,
    NO_RESULT_TEXT,
    RULES,
    FridayRunner,
    RunResult,
    build_friday_options,
    load_friday_prompt,
    one_line,
    task_prompt,
)
from jarvis.tasks import TaskClaimError, TaskNotFoundError, TaskStore
from jarvis.usage import UsageLog

NOW = datetime(2026, 12, 22, 12, 0)


def result(text: str | None = "Dodałem funkcję i testy.", is_error: bool = False) -> ResultMessage:
    return ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=is_error,
        num_turns=3,
        session_id="friday-1",
        result=text,
    )


class ScriptedQuery:
    """Atrapa `query`: zapamiętuje wywołanie, zwraca wiadomości, opcjonalnie rzuca lub wisi."""

    def __init__(
        self, messages: list[Any], error: BaseException | None = None, hang: bool = False
    ) -> None:
        self.messages = messages
        self.error = error
        self.hang = hang
        self.calls: list[tuple[str, ClaudeAgentOptions]] = []

    async def __call__(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        self.calls.append((prompt, options))
        for message in self.messages:
            yield message
        if self.hang:
            await asyncio.sleep(60)
        if self.error is not None:
            raise self.error


@pytest.fixture
def store(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path / "vault", clock=lambda: NOW)


@pytest.fixture
def usage(tmp_path: Path) -> UsageLog:
    return UsageLog(tmp_path / "logs")


@pytest.fixture
def task_id(store: TaskStore) -> str:
    task = store.create(
        "Dodać funkcję",
        goal="Funkcja `add` w module.",
        criteria="- testy przechodzą",
        notes="Bez zależności.",
    )
    return task.id


def make_runner(
    store: TaskStore, usage: UsageLog, tmp_path: Path, query: ScriptedQuery, timeout: float = 5
) -> FridayRunner:
    return FridayRunner(
        store,
        usage,
        tmp_path / "repo",
        tmp_path / "private",
        query_fn=query,
        timeout=timeout,
        check_fn=lambda *args: None,  # warunki startu: test_run_conditions.py
    )


def run(runner: FridayRunner, task_id: str) -> RunResult:
    return asyncio.run(runner.run(task_id))


# --- sukces ---


def test_success_logs_result_and_moves_to_review(store, usage, tmp_path, task_id) -> None:
    query = ScriptedQuery([result()])
    outcome = run(make_runner(store, usage, tmp_path, query), task_id)

    assert outcome == RunResult(task_id, "review", "ok", "Dodałem funkcję i testy.", "friday-1")
    task = store.get(task_id)
    assert task.status == "review"
    assert "status: todo → in_progress" in task.log
    assert f"Friday: start w {tmp_path / 'repo'}" in task.log
    assert "— Friday: Dodałem funkcję i testy." in task.log
    assert task.log.splitlines()[-1].endswith("status: in_progress → review")


def test_success_sends_task_content_and_options(store, usage, tmp_path, task_id) -> None:
    query = ScriptedQuery([result()])
    run(make_runner(store, usage, tmp_path, query), task_id)

    [(prompt, options)] = query.calls
    assert f"# Zadanie {task_id}: Dodać funkcję" in prompt
    assert "Funkcja `add` w module." in prompt
    assert "- testy przechodzą" in prompt
    assert "Bez zależności." in prompt
    assert options.cwd == str(tmp_path / "repo")
    assert options.setting_sources == []


def test_success_records_usage(store, usage, tmp_path, task_id) -> None:
    run(make_runner(store, usage, tmp_path, ScriptedQuery([result()])), task_id)
    [entry] = usage.read()
    assert entry["component"] == "friday"
    assert entry["task_id"] == task_id
    assert entry["session_id"] == "friday-1"
    assert entry["outcome"] == "ok"


def test_multiline_result_is_one_log_line(store, usage, tmp_path, task_id) -> None:
    text = "Zrobione:\n\n- plik a\n- plik b"
    run(make_runner(store, usage, tmp_path, ScriptedQuery([result(text)])), task_id)
    assert "— Friday: Zrobione: - plik a - plik b" in store.get(task_id).log


# --- błąd ---


def test_sdk_error_blocks_task(store, usage, tmp_path, task_id) -> None:
    query = ScriptedQuery([], error=CLIConnectionError("brak połączenia"))
    outcome = run(make_runner(store, usage, tmp_path, query), task_id)

    assert outcome.status == "blocked"
    assert outcome.outcome == "model_error"
    task = store.get(task_id)
    assert task.status == "blocked"
    assert "Friday: błąd: model_error" in task.log
    assert usage.read()[0]["outcome"] == "model_error"


def test_error_result_blocks_task(store, usage, tmp_path, task_id) -> None:
    query = ScriptedQuery([result("API Error: 529", is_error=True)])
    outcome = run(make_runner(store, usage, tmp_path, query), task_id)
    assert (outcome.status, outcome.outcome) == ("blocked", "model_error")
    assert store.get(task_id).status == "blocked"


def test_assistant_error_blocks_task(store, usage, tmp_path, task_id) -> None:
    message = AssistantMessage(content=[TextBlock(text="x")], model="m", error="server_error")
    outcome = run(make_runner(store, usage, tmp_path, ScriptedQuery([message])), task_id)
    assert (outcome.status, outcome.outcome) == ("blocked", "model_error")


def test_no_result_blocks_task(store, usage, tmp_path, task_id) -> None:
    outcome = run(make_runner(store, usage, tmp_path, ScriptedQuery([])), task_id)
    assert (outcome.status, outcome.outcome, outcome.text) == (
        "blocked",
        "model_error",
        NO_RESULT_TEXT,
    )


def test_unexpected_error_blocks_task_and_propagates(store, usage, tmp_path, task_id) -> None:
    query = ScriptedQuery([], error=ValueError("coś dziwnego"))
    with pytest.raises(ValueError):
        run(make_runner(store, usage, tmp_path, query), task_id)
    task = store.get(task_id)
    assert task.status == "blocked"
    assert "Nieoczekiwany błąd runnera: coś dziwnego" in task.log
    assert usage.read()[0]["outcome"] == "failure"


# --- timeout ---


def test_timeout_blocks_task(store, usage, tmp_path, task_id) -> None:
    query = ScriptedQuery([], hang=True)
    outcome = run(make_runner(store, usage, tmp_path, query, timeout=0.05), task_id)

    assert (outcome.status, outcome.outcome) == ("blocked", "timeout")
    assert "przerwano" in outcome.text
    task = store.get(task_id)
    assert task.status == "blocked"
    assert "Friday: błąd: timeout" in task.log
    assert usage.read()[0]["outcome"] == "timeout"


# --- zajmowanie ---


def test_missing_task_raises_without_calling_sdk(store, usage, tmp_path) -> None:
    query = ScriptedQuery([result()])
    with pytest.raises(TaskNotFoundError):
        run(make_runner(store, usage, tmp_path, query), "T-0099")
    assert query.calls == []
    assert usage.read() == []


def test_task_not_todo_raises_without_calling_sdk(store, usage, tmp_path, task_id) -> None:
    store.claim(task_id)
    query = ScriptedQuery([result()])
    with pytest.raises(TaskClaimError):
        run(make_runner(store, usage, tmp_path, query), task_id)
    assert query.calls == []


# --- opcje i prompt ---


def test_options_forbid_push_and_history_rewrite(tmp_path: Path) -> None:
    options = build_friday_options(tmp_path, "prompt")
    for rule in ("Bash(git push:*)", "Bash(git reset:*)", "Bash(git rebase:*)"):
        assert rule in options.disallowed_tools
    assert options.disallowed_tools == list(FORBIDDEN_TOOLS)
    assert not any("push" in tool for tool in options.allowed_tools)
    assert options.permission_mode == "dontAsk"
    assert options.strict_mcp_config is True
    assert options.system_prompt == {"type": "preset", "preset": "claude_code", "append": "prompt"}


def test_options_ignore_project_settings_and_block_git_through_uv(tmp_path: Path) -> None:
    options = build_friday_options(tmp_path, "prompt")
    assert options.setting_sources == []
    for rule in ("Bash(uv run git:*)", "Bash(uv add:*)", "Bash(uv pip:*)"):
        assert rule in options.disallowed_tools
    assert not any(
        tool.startswith(("Bash(uv:", "Bash(uv run:", "Bash(git add"))
        for tool in options.allowed_tools
    )


def test_default_prompt_has_rules(tmp_path: Path) -> None:
    prompt = load_friday_prompt(tmp_path)
    assert prompt.endswith(RULES)
    assert "push" in RULES and "main" in RULES


def test_private_prompt_keeps_rules(tmp_path: Path) -> None:
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "friday.md").write_text("Mój prompt.\n", encoding="utf-8")
    assert load_friday_prompt(tmp_path) == f"Mój prompt.\n\n{RULES}"


def test_task_prompt_marks_empty_sections(store: TaskStore) -> None:
    task = store.create("Pusto")
    assert "## Kryteria ukończenia\n(brak)" in task_prompt(task)


def test_one_line_truncates() -> None:
    assert one_line("a " * 400, limit=10) == "a a a a a…"
    assert one_line("   ") == "(brak treści)"
