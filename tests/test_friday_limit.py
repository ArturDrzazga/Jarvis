"""Testy limitu w trakcie zadania: `blocked` z powodem `limit` i wznowienie przez ponowne `run`."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import ClaudeAgentOptions, CLIConnectionError, ResultMessage

from jarvis.friday import FridayRunner, RunResult, limit_pause
from jarvis.review import Reviewer, Verdict
from jarvis.tasks import Task, TaskClaimError, TaskStore
from jarvis.usage import UsageLog

NOW = datetime(2026, 12, 22, 12, 0)
APPROVE = "WERDYKT: APPROVED\nZADANIE: T-0001"


def result(text: str, session_id: str = "friday-1") -> ResultMessage:
    return ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=1,
        session_id=session_id,
        result=text,
    )


def limited(session_id: str = "friday-1") -> ResultMessage:
    """Wynik sesji przerwanej przez limit (HTTP 429)."""
    return ResultMessage(
        subtype="error_during_execution",
        duration_ms=1,
        duration_api_ms=1,
        is_error=True,
        num_turns=1,
        session_id=session_id,
        result="API Error: 429",
        api_error_status=429,
    )


class SequenceQuery:
    """Atrapa `query`: kolejne wywołania dostają kolejne skrypty (wiadomości lub wyjątek)."""

    def __init__(self, *scripts: list[Any] | BaseException) -> None:
        self.scripts = list(scripts)
        self.calls: list[tuple[str, ClaudeAgentOptions]] = []

    async def __call__(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        self.calls.append((prompt, options))
        script = self.scripts.pop(0)
        if isinstance(script, BaseException):
            raise script
        for message in script:
            yield message


class FakeReviewer(Reviewer):
    """Recenzent zwracający zaplanowane werdykty."""

    def __init__(self, *verdicts: Verdict) -> None:
        self.verdicts = list(verdicts)

    async def review(self, task: Task, round_no: int, deadline: float) -> Verdict:
        return self.verdicts.pop(0)


@pytest.fixture
def store(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path / "vault", clock=lambda: NOW)


@pytest.fixture
def usage(tmp_path: Path) -> UsageLog:
    return UsageLog(tmp_path / "logs")


@pytest.fixture
def task_id(store: TaskStore) -> str:
    return store.create("Dodać funkcję", goal="Funkcja `add`.", criteria="- testy").id


def make_runner(
    store: TaskStore,
    usage: UsageLog,
    tmp_path: Path,
    query: SequenceQuery,
    reviewer: Reviewer | None = None,
) -> FridayRunner:
    return FridayRunner(
        store,
        usage,
        tmp_path / "repo",
        tmp_path / "private",
        query_fn=query,
        timeout=5,
        reviewer=reviewer,
        commit_fn=lambda workdir, message: "abc1234",
        check_fn=lambda *args: None,  # warunki startu: test_run_conditions.py
    )


def run(runner: FridayRunner, task_id: str) -> RunResult:
    return asyncio.run(runner.run(task_id))


def test_limit_blocks_task_with_reason_limit(store, usage, tmp_path, task_id) -> None:
    outcome = run(make_runner(store, usage, tmp_path, SequenceQuery([limited()])), task_id)

    task = store.get(task_id)
    assert (outcome.status, outcome.outcome) == ("blocked", "rate_limit")
    assert task.status == "blocked"
    assert "Friday: wstrzymano, powód: limit; sesja: friday-1;" in task.log
    assert task.log.splitlines()[-1].endswith("status: in_progress → blocked")
    assert limit_pause(task) == (True, "friday-1")


def test_rerun_after_limit_resumes_session_and_finishes(store, usage, tmp_path, task_id) -> None:
    run(make_runner(store, usage, tmp_path, SequenceQuery([limited()])), task_id)

    query = SequenceQuery([result("Dokończyłem.")])
    outcome = run(make_runner(store, usage, tmp_path, query), task_id)

    task = store.get(task_id)
    assert (outcome.status, outcome.outcome) == ("review", "ok")
    assert task.status == "review"
    prompt, options = query.calls[0]
    assert options.resume == "friday-1"
    assert "Kontynuuj od miejsca przerwania" in prompt
    assert "Funkcja `add`." in prompt
    log = task.log
    assert "status: blocked → todo" in log
    assert "Friday: wznowienie po limicie (sesja: friday-1)" in log
    assert log.index("status: blocked → todo") < log.index("Friday: Dokończyłem.")
    assert limit_pause(task) == (False, None)


def test_rerun_after_reviewer_limit_resumes_and_commits(store, usage, tmp_path, task_id) -> None:
    reviewer = FakeReviewer(Verdict("rate_limit", False, "Limit wyczerpany.", None))
    first = make_runner(store, usage, tmp_path, SequenceQuery([result("Zrobione.")]), reviewer)
    assert run(first, task_id).status == "blocked"
    assert limit_pause(store.get(task_id)) == (True, "friday-1")

    reviewer = FakeReviewer(Verdict("ok", True, APPROVE, "rev-1"))
    query = SequenceQuery([result("Wszystko gotowe.")])
    outcome = run(make_runner(store, usage, tmp_path, query, reviewer), task_id)

    assert (outcome.status, outcome.outcome) == ("done", "ok")
    assert query.calls[0][1].resume == "friday-1"


def test_limit_without_session_restarts_fresh(store, usage, tmp_path, task_id) -> None:
    run(make_runner(store, usage, tmp_path, SequenceQuery([limited(session_id="")])), task_id)
    task = store.get(task_id)
    assert "sesja: -;" in task.log
    assert limit_pause(task) == (True, None)

    query = SequenceQuery([result("Zrobione.")])
    outcome = run(make_runner(store, usage, tmp_path, query), task_id)

    assert outcome.status == "review"
    assert query.calls[0][1].resume is None


def test_limit_again_after_resume_blocks_again(store, usage, tmp_path, task_id) -> None:
    run(make_runner(store, usage, tmp_path, SequenceQuery([limited()])), task_id)
    outcome = run(make_runner(store, usage, tmp_path, SequenceQuery([limited()])), task_id)

    assert (outcome.status, outcome.outcome) == ("blocked", "rate_limit")
    assert limit_pause(store.get(task_id)) == (True, "friday-1")


def test_other_error_block_is_not_resumed(store, usage, tmp_path, task_id) -> None:
    error = SequenceQuery(CLIConnectionError("brak sieci"))
    assert run(make_runner(store, usage, tmp_path, error), task_id).outcome == "model_error"
    assert limit_pause(store.get(task_id)) == (False, None)

    query = SequenceQuery([result("Nie powinno się wykonać.")])
    with pytest.raises(TaskClaimError):
        run(make_runner(store, usage, tmp_path, query), task_id)
    assert query.calls == []
    assert store.get(task_id).status == "blocked"


def test_later_log_entry_cancels_limit_pause(store, usage, tmp_path, task_id) -> None:
    run(make_runner(store, usage, tmp_path, SequenceQuery([limited()])), task_id)
    store.append_log(task_id, "Artur: wstrzymane do decyzji")

    assert limit_pause(store.get(task_id)) == (False, None)


def test_limit_pause_ignores_tasks_not_blocked(store, task_id) -> None:
    store.append_log(task_id, "Friday: wstrzymano, powód: limit; sesja: s-1; ponowne")
    assert limit_pause(store.get(task_id)) == (False, None)


def test_claim_resume_blocked_flag(store, task_id) -> None:
    store.update_status(task_id, "blocked")
    with pytest.raises(TaskClaimError):
        store.claim(task_id)

    task = store.claim(task_id, resume_blocked=True)
    assert task.status == "in_progress"
    assert "status: blocked → todo" in task.log
