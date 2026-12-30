"""Testy porzuconych zadań: restart usługi, przerwanie runnera, odblokowanie, stare blokady."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import ClaudeAgentOptions, ResultMessage

from jarvis.friday import LIMIT_ENTRY, UNKNOWN, FridayRunner, LimitPause, limit_pause
from jarvis.review import Reviewer, Verdict
from jarvis.tasks import InvalidTransitionError, Task, TaskClaimError, TaskStore
from jarvis.usage import UsageLog

NOW = datetime(2026, 12, 28, 12, 0)
RESTART = "przerwane: restart usługi"


@pytest.fixture
def store(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path / "vault", clock=lambda: NOW)


@pytest.fixture
def task_id(store: TaskStore) -> str:
    return store.create("Dodać funkcję").id


def move_to(store: TaskStore, task_id: str, *statuses: str) -> None:
    for status in statuses:
        store.update_status(task_id, status)


# --- start usługi ---


@pytest.mark.parametrize("path", [["in_progress"], ["in_progress", "review"]])
def test_recovery_blocks_unfinished_task(store, task_id, path) -> None:
    move_to(store, task_id, *path)

    assert store.recover_abandoned() == [task_id]

    task = store.get(task_id)
    assert task.status == "blocked"
    assert [line.split(" — ")[1] for line in task.log.splitlines()[-2:]] == [
        RESTART,
        f"status: {path[-1]} → blocked",
    ]


@pytest.mark.parametrize("path", [[], ["blocked"], ["in_progress", "review", "done"]])
def test_recovery_leaves_other_tasks(store, task_id, path) -> None:
    move_to(store, task_id, *path)
    before = store.get(task_id)
    assert store.recover_abandoned() == []
    assert store.get(task_id) == before


def test_recovery_without_vault_folder(store) -> None:
    assert store.recover_abandoned() == []


@pytest.mark.parametrize("content", [b"uszkodzona", b"\xff\xfe\xff"])
def test_recovery_skips_broken_note_with_warning(store, caplog, content) -> None:
    broken, good = store.create("Pierwsze").id, store.create("Drugie").id
    store.claim(good)
    (store.active_dir / f"{broken}.md").write_bytes(content)

    with caplog.at_level(logging.WARNING, logger="jarvis"):
        assert store.recover_abandoned() == [good]

    assert broken in caplog.text


@pytest.mark.parametrize(("minutes", "remains"), [(61, False), (59, True)])
def test_recovery_removes_only_old_locks(store, task_id, minutes, remains) -> None:
    lock = store.active_dir / f".{task_id}.lock"
    lock.touch()
    moment = (NOW - timedelta(minutes=minutes)).timestamp()
    os.utime(lock, (moment, moment))

    store.recover_abandoned()

    assert lock.exists() is remains
    if not remains:
        assert store.claim(task_id).status == "in_progress"


# --- przerwanie runnera ---


class HangingQuery:
    """Atrapa SDK, która sygnalizuje start i czeka bez końca."""

    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def __call__(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        self.started.set()
        await asyncio.Event().wait()
        yield None


async def done_query(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
    yield ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=1,
        session_id="friday-1",
        result="Zrobione.",
    )


class HangingReviewer(Reviewer):
    """Recenzent, który sygnalizuje start i czeka bez końca."""

    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def review(self, task: Task, round_no: int, deadline: float) -> Verdict:
        self.started.set()
        await asyncio.Event().wait()
        raise AssertionError("nieosiągalne")


@pytest.fixture
def make_runner(store: TaskStore, tmp_path: Path) -> Callable[..., FridayRunner]:
    def make(query: Any, reviewer: Reviewer | None = None) -> FridayRunner:
        return FridayRunner(
            store,
            UsageLog(tmp_path / "logs"),
            tmp_path / "repo",
            tmp_path / "private",
            query_fn=query,
            timeout=5,
            reviewer=reviewer,
            check_fn=lambda *args: None,  # warunki startu: test_run_conditions.py
        )

    return make


def cancel_when_started(runner: FridayRunner, task_id: str, started: asyncio.Event) -> None:
    """Uruchom zadanie i anuluj je, gdy atrapa zacznie pracę; `CancelledError` ma wylecieć."""

    async def scenario() -> None:
        job = asyncio.create_task(runner.run(task_id))
        await started.wait()
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job

    asyncio.run(scenario())


def assert_interrupted(store: TaskStore, task_id: str, previous: str) -> None:
    task = store.get(task_id)
    assert task.status == "blocked"
    assert "Friday: przerwane:" in task.log.splitlines()[-2]
    assert task.log.splitlines()[-1].endswith(f"status: {previous} → blocked")


def test_cancel_during_work_blocks_task(make_runner, store, task_id) -> None:
    query = HangingQuery()
    cancel_when_started(make_runner(query), task_id, query.started)
    assert_interrupted(store, task_id, "in_progress")


def test_cancel_during_review_blocks_task(make_runner, store, task_id) -> None:
    reviewer = HangingReviewer()
    cancel_when_started(make_runner(done_query, reviewer), task_id, reviewer.started)
    assert_interrupted(store, task_id, "review")


def test_keyboard_interrupt_blocks_task_and_propagates(make_runner, store, task_id) -> None:
    async def interrupted(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        raise KeyboardInterrupt
        yield

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(make_runner(interrupted).run(task_id))
    assert_interrupted(store, task_id, "in_progress")


def test_interrupt_right_after_claim_blocks_task(make_runner, store, task_id, monkeypatch) -> None:
    append_log = store.append_log

    def interrupted_start(item: str, text: str) -> Task:
        if text.startswith("Friday: start"):
            raise KeyboardInterrupt
        return append_log(item, text)

    monkeypatch.setattr(store, "append_log", interrupted_start)
    with pytest.raises(KeyboardInterrupt):
        asyncio.run(make_runner(done_query).run(task_id))
    assert_interrupted(store, task_id, "in_progress")


def test_failed_block_does_not_hide_interrupt(make_runner, store, task_id, monkeypatch) -> None:
    def broken(item: str, entry: str) -> bool:
        raise OSError("dysk")

    monkeypatch.setattr(store, "block_unfinished", broken)
    query = HangingQuery()
    cancel_when_started(make_runner(query), task_id, query.started)


def test_block_unfinished_leaves_done_task(store, task_id) -> None:
    move_to(store, task_id, "in_progress", "review", "done")
    before = store.get(task_id)
    assert store.block_unfinished(task_id, "przerwane") is False
    assert store.get(task_id) == before


# --- odblokowanie ---


def test_unblock_allows_next_claim(store, task_id) -> None:
    store.claim(task_id)
    store.recover_abandoned()

    task = store.unblock(task_id)

    assert task.status == "todo"
    assert task.log.splitlines()[-1].endswith("status: blocked → todo")
    assert store.claim(task_id).status == "in_progress"


@pytest.mark.parametrize(
    "path", [[], ["in_progress"], ["in_progress", "review"], ["in_progress", "review", "done"]]
)
def test_unblock_requires_blocked(store, task_id, path) -> None:
    move_to(store, task_id, *path)
    before = store.get(task_id)
    with pytest.raises(InvalidTransitionError, match="wymagany 'blocked'"):
        store.unblock(task_id)
    assert store.get(task_id) == before


def test_unblock_respects_claim_lock(store, task_id) -> None:
    store.update_status(task_id, "blocked")
    (store.active_dir / f".{task_id}.lock").touch()
    with pytest.raises(TaskClaimError, match="zajmowane"):
        store.unblock(task_id)
    assert store.get(task_id).status == "blocked"


def test_unblock_cancels_limit_resume(store, task_id) -> None:
    entry = LIMIT_ENTRY.format(session="s-1", resets=UNKNOWN, tree=UNKNOWN)
    store.append_log(task_id, entry)
    store.update_status(task_id, "blocked")
    assert limit_pause(store.get(task_id)) == LimitPause("s-1")

    store.unblock(task_id)
    store.update_status(task_id, "blocked")

    assert limit_pause(store.get(task_id)) is None
