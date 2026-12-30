"""Testy kolejki uruchomień z atrapą runnera (bez usługi i bez modelu)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest

from jarvis import runqueue
from jarvis.friday import RunRefusedError, RunResult
from jarvis.runqueue import FinishedRun, RunQueue
from jarvis.tasks import TaskNotFoundError


class FakeRunner:
    """Runner sterowany z testu: praca trwa do `finish`, `errors` rzuca `run`."""

    def __init__(self) -> None:
        self.checks: list[tuple[str, bool]] = []
        self.repo_checks = 0
        self.started: list[str] = []
        self.cancelled: list[str] = []
        self.refusal: Exception | None = None
        self.errors: dict[str, Exception] = {}
        self._gate = asyncio.Semaphore(0)

    def check(self, task_id: str, repo: bool = True) -> None:
        self.checks.append((task_id, repo))
        if self.refusal is not None:
            raise self.refusal

    def check_repo(self) -> None:
        self.repo_checks += 1
        if self.refusal is not None:
            raise self.refusal

    async def run(self, task_id: str) -> RunResult:
        self.started.append(task_id)
        if task_id in self.errors:
            raise self.errors[task_id]
        try:
            await self._gate.acquire()
        except asyncio.CancelledError:
            self.cancelled.append(task_id)
            raise
        return RunResult(task_id, "done", "ok", f"Wynik {task_id}")

    async def finish(self) -> None:
        """Zakończ jedno zadanie i pozwól kolejce ruszyć dalej."""
        self._gate.release()
        await settle()


async def settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


def play(scenario: Callable[[FakeRunner, RunQueue], Awaitable[None]]) -> None:
    async def main() -> None:
        runner = FakeRunner()
        await scenario(runner, RunQueue(runner))

    asyncio.run(main())


def ids(items: list[dict[str, object]]) -> list[object]:
    return [item["task_id"] for item in items]


def test_tasks_run_one_at_a_time_in_order() -> None:
    async def scenario(runner: FakeRunner, queue: RunQueue) -> None:
        accepted = [queue.submit(f"T-000{number}") for number in (1, 2, 3)]
        assert [item["position"] for item in accepted] == [0, 1, 2]
        assert runner.started == []  # `submit` nie czeka na pracę
        await settle()
        assert runner.started == ["T-0001"]
        assert ids(queue.state()["queue"]) == ["T-0002", "T-0003"]

        await runner.finish()
        assert runner.started == ["T-0001", "T-0002"]
        await runner.finish()
        await runner.finish()
        state = queue.state()
        assert (state["current"], state["queue"]) == (None, [])
        assert ids(state["finished"]) == ["T-0001", "T-0002", "T-0003"]
        assert [item["run_id"] for item in state["finished"]] == [
            item["run_id"] for item in accepted
        ]

    play(scenario)


def test_queue_starts_again_after_it_was_empty() -> None:
    async def scenario(runner: FakeRunner, queue: RunQueue) -> None:
        first = queue.submit("T-0001")
        await runner.finish()
        again = queue.submit("T-0001")
        await runner.finish()
        assert first["run_id"] != again["run_id"]
        assert runner.started == ["T-0001", "T-0001"]

    play(scenario)


def test_state_shows_duration_of_current_task() -> None:
    async def scenario() -> None:
        now = 100.0
        queue = RunQueue(FakeRunner(), clock=lambda: now)
        accepted = queue.submit("T-0001")
        await settle()
        now = 175.4
        assert queue.state()["current"] == {
            "run_id": accepted["run_id"],
            "task_id": "T-0001",
            "duration_s": 75,
        }
        await queue.close()

    asyncio.run(scenario())


def test_repo_is_checked_only_when_nothing_is_ahead() -> None:
    async def scenario(runner: FakeRunner, queue: RunQueue) -> None:
        queue.submit("T-0001")
        queue.submit("T-0002")
        assert runner.checks == [("T-0001", True), ("T-0002", False)]
        await queue.close()

    play(scenario)


def test_same_task_is_refused_while_running_or_waiting() -> None:
    async def scenario(runner: FakeRunner, queue: RunQueue) -> None:
        queue.submit("T-0001")
        queue.submit("T-0002")
        await settle()
        for task_id in ("T-0001", "T-0002"):
            with pytest.raises(RunRefusedError, match=f"{task_id} jest już w toku albo czeka"):
                queue.submit(task_id)
        await queue.close()

    play(scenario)


def test_refused_or_not_accepted_task_is_not_queued() -> None:
    async def scenario(runner: FakeRunner, queue: RunQueue) -> None:
        accepted: list[str] = []
        runner.refusal = TaskNotFoundError("brak")
        with pytest.raises(TaskNotFoundError):
            queue.submit("T-0001", lambda: accepted.append("T-0001"))
        assert accepted == []

        runner.refusal = None

        def broken() -> None:
            raise OSError("plik zablokowany")

        with pytest.raises(OSError, match="plik zablokowany"):
            queue.submit("T-0001", broken)
        await settle()
        assert runner.started == []

    play(scenario)


@pytest.mark.parametrize(
    ("error", "outcome"),
    [(RunRefusedError("Brudne repo."), "refused"), (RuntimeError("Brudne repo."), "error")],
)
def test_error_does_not_stop_the_queue(error: Exception, outcome: str) -> None:
    async def scenario(runner: FakeRunner, queue: RunQueue) -> None:
        runner.errors["T-0001"] = error
        queue.submit("T-0001")
        queue.submit("T-0002")
        await runner.finish()
        failed, done = queue.state()["finished"]
        assert (failed["status"], failed["outcome"]) == (None, outcome)
        assert "Brudne repo." in failed["text"]
        assert (done["task_id"], done["status"]) == ("T-0002", "done")

    play(scenario)


def test_close_cancels_current_and_drops_waiting(caplog: pytest.LogCaptureFixture) -> None:
    async def scenario(runner: FakeRunner, queue: RunQueue) -> None:
        queue.submit("T-0001")
        queue.submit("T-0002")
        await settle()
        await queue.close()
        assert (runner.started, runner.cancelled) == (["T-0001"], ["T-0001"])
        state = queue.state()
        assert (state["current"], state["queue"]) == (None, [])

    play(scenario)
    assert "T-0002 nie zostało uruchomione" in caplog.text


def test_close_without_work_does_nothing() -> None:
    async def scenario(runner: FakeRunner, queue: RunQueue) -> None:
        await queue.close()

    play(scenario)


def test_only_recent_results_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runqueue, "FINISHED_LIMIT", 2)

    async def scenario(runner: FakeRunner, queue: RunQueue) -> None:
        for number in (1, 2, 3):
            queue.submit(f"T-000{number}")
            await runner.finish()
        assert ids(queue.state()["finished"]) == ["T-0002", "T-0003"]

    play(scenario)


def test_every_result_is_reported_even_after_shutdown() -> None:
    async def scenario() -> None:
        runner = FakeRunner()
        runner.errors["T-0002"] = RunRefusedError("Brudne repo.")
        reported: list[FinishedRun] = []
        queue = RunQueue(runner, on_finish=reported.append)
        for number in (1, 2, 3, 4):
            queue.submit(f"T-000{number}")
        await runner.finish()
        await queue.close()
        assert [(run.task_id, run.outcome) for run in reported] == [
            ("T-0001", "ok"),
            ("T-0002", "refused"),
            ("T-0003", "interrupted"),
            ("T-0004", "refused"),
        ]

    asyncio.run(scenario())


def test_broken_report_does_not_stop_the_queue(caplog: pytest.LogCaptureFixture) -> None:
    def broken(run: FinishedRun) -> None:
        raise ValueError("zła notatka")

    async def scenario() -> None:
        runner = FakeRunner()
        queue = RunQueue(runner, on_finish=broken)
        queue.submit("T-0001")
        queue.submit("T-0002")
        await runner.finish()
        await runner.finish()
        assert ids(queue.state()["finished"]) == ["T-0001", "T-0002"]

    asyncio.run(scenario())
    assert "Nie udało się zgłosić wyniku T-0001" in caplog.text


# --- nowe zadanie prosto do kolejki ---


def test_new_task_is_created_and_queued() -> None:
    async def scenario(runner: FakeRunner, queue: RunQueue) -> None:
        first = queue.submit_new(lambda: "T-0001")
        assert (first["task_id"], first["position"]) == ("T-0001", 0)
        second = queue.submit_new(lambda: "T-0002")
        assert (second["task_id"], second["position"]) == ("T-0002", 1)
        assert runner.repo_checks == 1  # w trakcie pracy repozytorium sprawdza dopiero `run`
        await settle()
        await runner.finish()
        await runner.finish()
        assert runner.started == ["T-0001", "T-0002"]

    play(scenario)


def test_new_task_is_not_created_when_repo_is_not_ready() -> None:
    async def scenario(runner: FakeRunner, queue: RunQueue) -> None:
        created: list[str] = []

        def create() -> str:
            created.append("T-0001")
            return "T-0001"

        runner.refusal = RunRefusedError("brudne repo")
        with pytest.raises(RunRefusedError):
            queue.submit_new(create)
        await settle()
        assert (created, runner.started, queue.state()["queue"]) == ([], [], [])

    play(scenario)
