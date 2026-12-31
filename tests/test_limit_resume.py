"""Testy automatycznego wznawiania po limicie: przestawiany zegar, prawdziwe repo, atrapa SDK."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import ClaudeAgentOptions, RateLimitEvent, RateLimitInfo, ResultMessage

from jarvis import limit_resume
from jarvis.api import create_app
from jarvis.conversations import ConversationLog
from jarvis.engine import Turn
from jarvis.events import EventLog
from jarvis.friday import FridayRunner, RunRefusedError, limit_pause
from jarvis.inbox import InboxStore
from jarvis.limit_resume import LimitResumer
from jarvis.review import CLEAN_TREE, CommitError, Reviewer, Verdict, tree_state
from jarvis.runqueue import FinishedRun, RunQueue
from jarvis.tasks import Task, TaskStore
from jarvis.usage import UsageLog

NOW = datetime(2026, 12, 30, 12, 0)
RESET = NOW + timedelta(hours=2)
DUE = RESET + timedelta(minutes=1)


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8"
    )
    return done.stdout


def limit_event(resets_at: datetime | None, status: Any = "rejected") -> RateLimitEvent:
    moment = int(resets_at.timestamp()) if resets_at else None
    info = RateLimitInfo(status=status, resets_at=moment)
    return RateLimitEvent(rate_limit_info=info, uuid="u-1", session_id="friday-1")


def result(limited: bool) -> ResultMessage:
    return ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=limited,
        num_turns=1,
        session_id="friday-1",
        result="API Error: 429" if limited else "Zrobione.",
        api_error_status=429 if limited else None,
    )


class StubReviewer(Reviewer):
    """Recenzent, który akceptuje albo zwraca podany werdykt."""

    def __init__(self) -> None:
        self.verdict = Verdict("ok", True, "WERDYKT: APPROVED", "rev-1")

    async def review(self, task: Task, round_no: int, deadline: float) -> Verdict:
        return self.verdict


class Service:
    """Kolejka, runner i wznawianie na tymczasowym repo; `restart` udaje restart usługi."""

    def __init__(self, tmp_path: Path) -> None:
        self.now = NOW
        self.logs = tmp_path / "logs"
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.name", "Test")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "start")
        self.store = TaskStore(tmp_path / "vault", clock=self.clock)
        self.reviewer = StubReviewer()
        self.limited = True
        self.resets: datetime | None = RESET
        self.write: str | None = None  # plik, który „zmienia” Friday
        self.sessions: list[str | None] = []
        self.working = 0
        self.runner = FridayRunner(
            self.store,
            UsageLog(self.logs),
            self.repo,
            tmp_path / "private",
            query_fn=self.query,
            reviewer=self.reviewer,
        )
        self.restart()

    def clock(self) -> datetime:
        return self.now

    def restart(self) -> None:
        self.events = EventLog(self.logs, clock=self.clock)
        self.queue = RunQueue(self.runner, on_finish=self.finished)
        self.resumer = LimitResumer(self.store, self.queue, self.events, clock=self.clock)
        self.resumer.load()

    def finished(self, run: FinishedRun) -> None:
        self.events.record_run(self.store, run.task_id, run.outcome, run.text)
        self.resumer.observe(run)

    async def query(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        self.working += 1
        assert self.working == 1  # nigdy dwa zadania naraz
        self.sessions.append(options.resume)
        limited, resets = self.limited, self.resets
        if self.write:
            (self.repo / self.write).write_text("x = 1\n", encoding="utf-8")
        await asyncio.sleep(0.01)
        self.working -= 1
        if limited:
            yield limit_event(resets)
        yield result(limited)

    def new_task(self) -> str:
        return self.store.create("Dodać funkcję").id

    def status(self, task_id: str) -> str:
        return self.store.get(task_id).status

    async def idle(self) -> None:
        async with asyncio.timeout(10):
            while self.queue.busy:
                await asyncio.sleep(0.005)

    async def pause(self, *task_ids: str) -> None:
        """Uruchom zadania i pozwól, żeby każde wstrzymał limit."""
        for task_id in task_ids:
            self.queue.submit(task_id)
            await self.idle()
            assert self.status(task_id) == "blocked"
        self.sessions.clear()

    async def tick(self) -> None:
        self.resumer.run_due()
        await self.idle()


def play(tmp_path: Path, scenario: Callable[[Service], Awaitable[None]]) -> None:
    async def main() -> None:
        await scenario(Service(tmp_path))

    asyncio.run(main())


# --- czas wznowienia ---


def test_resumes_after_reset_and_not_before(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        task_id = service.new_task()
        service.write = "a.py"
        await service.pause(task_id)
        service.limited, service.write = False, None

        service.now = DUE - timedelta(seconds=1)
        await service.tick()
        assert service.sessions == []

        service.now = DUE
        await service.tick()
        assert service.sessions == ["friday-1"]
        assert service.status(task_id) == "done"
        assert git(service.repo, "show", "--name-only", "--format=", "HEAD").split() == ["a.py"]

        await service.tick()
        assert len(service.sessions) == 1

    play(tmp_path, scenario)


def test_reviewer_limit_is_resumed_too(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        task_id = service.new_task()
        approved = service.reviewer.verdict
        moment = int(RESET.timestamp())
        service.reviewer.verdict = Verdict("rate_limit", False, "Limit.", None, moment)
        service.limited = False
        await service.pause(task_id)
        service.reviewer.verdict = approved

        service.now = DUE
        await service.tick()
        assert service.status(task_id) == "done"

    play(tmp_path, scenario)


def test_unknown_reset_waits_for_service_start(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        task_id = service.new_task()
        service.resets = None
        await service.pause(task_id)
        service.limited = False

        service.now += timedelta(days=1)
        await service.tick()
        assert service.sessions == []

        service.restart()
        await service.tick()
        assert service.sessions == ["friday-1"]
        assert service.status(task_id) == "done"

    play(tmp_path, scenario)


def test_unknown_reset_is_tried_once_per_start(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        service.resets = None
        await service.pause(service.new_task())
        service.restart()
        await service.tick()
        await service.tick()
        assert len(service.sessions) == 1

    play(tmp_path, scenario)


def test_known_reset_is_respected_after_restart(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        task_id = service.new_task()
        await service.pause(task_id)
        service.limited = False
        service.restart()
        await service.tick()
        assert service.sessions == []

        service.now = DUE
        await service.tick()
        assert service.status(task_id) == "done"

    play(tmp_path, scenario)


def test_past_reset_does_not_cause_a_tight_loop(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        service.resets = NOW - timedelta(hours=1)
        await service.pause(service.new_task())
        await service.tick()
        assert service.sessions == []

        service.now += limit_resume.MIN_PAUSE
        await service.tick()
        await service.tick()
        assert len(service.sessions) == 1

    play(tmp_path, scenario)


# --- kolejność i brak równoległości ---


def test_tasks_resume_one_after_another(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        first, second = service.new_task(), service.new_task()
        await service.pause(first, second)
        service.limited = False
        service.now = DUE

        service.resumer.run_due()
        service.resumer.run_due()  # w trakcie pracy niczego nie dodaje
        assert [item["task_id"] for item in service.queue.state()["queue"]] == [first]
        await service.idle()
        assert (service.status(first), service.status(second)) == ("done", "blocked")

        await service.tick()
        assert service.status(second) == "done"

    play(tmp_path, scenario)


def test_waits_while_user_task_is_running(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        paused, other = service.new_task(), service.new_task()
        await service.pause(paused)
        service.limited = False
        service.now = DUE
        service.queue.submit(other)
        service.resumer.run_due()
        await service.idle()
        assert (service.status(other), service.status(paused)) == ("done", "blocked")

        await service.tick()
        assert service.status(paused) == "done"

    play(tmp_path, scenario)


# --- decyzje użytkownika ---


@pytest.mark.parametrize("action", ["unblock", "note", "delete"])
def test_task_changed_by_user_is_not_resumed(tmp_path, action) -> None:
    async def scenario(service: Service) -> None:
        task_id = service.new_task()
        await service.pause(task_id)
        if action == "unblock":
            service.store.unblock(task_id)
        elif action == "note":
            service.store.append_log(task_id, "wstrzymane do decyzji")
        else:
            (service.store.active_dir / f"{task_id}.md").unlink()
        service.now = DUE
        await service.tick()
        assert service.sessions == []

    play(tmp_path, scenario)


@pytest.mark.parametrize("action", ["unblock", "note"])
@pytest.mark.parametrize("moment", [1, 2])  # kontrola repo w kolejce i tuż przed zajęciem zadania
def test_change_during_repo_check_cancels_resume(tmp_path, monkeypatch, moment, action) -> None:
    async def scenario(service: Service) -> None:
        task_id = service.new_task()
        await service.pause(task_id)
        service.limited = False
        service.now = DUE
        checks = 0

        def check(*args: Any) -> None:
            nonlocal checks
            checks += 1
            if checks == moment and action == "unblock":
                service.store.unblock(task_id)
            elif checks == moment:
                service.store.append_log(task_id, "wstrzymane do decyzji")

        monkeypatch.setattr(service.runner, "_check_fn", check)
        await service.tick()
        await service.tick()

        assert checks >= moment
        assert service.sessions == []
        assert service.status(task_id) == ("todo" if action == "unblock" else "blocked")
        assert service.queue.state()["finished"][-1]["outcome"] == "refused"

        if action == "unblock":  # ręczne uruchomienie nadal działa, od nowa
            service.queue.submit(task_id)
            await service.idle()
            assert (service.sessions, service.status(task_id)) == ([None], "done")

    play(tmp_path, scenario)


def test_new_limit_without_time_replaces_refused_resume(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        task_id = service.new_task()
        service.resets = None
        await service.pause(task_id)
        service.restart()
        foreign = service.repo / "cudze.py"
        foreign.write_text("y = 2\n", encoding="utf-8")
        await service.tick()  # odmowa, zadanie dalej czeka
        foreign.unlink()

        await service.pause(task_id)  # ręczne `run` i znów limit bez czasu
        await service.tick()
        assert service.sessions == []

    play(tmp_path, scenario)


# --- cudze zmiany w repozytorium ---


def test_foreign_changes_stop_resume_until_removed(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        task_id = service.new_task()
        await service.pause(task_id)
        service.limited = False
        service.now = DUE
        foreign = service.repo / "cudze.py"
        foreign.write_text("y = 2\n", encoding="utf-8")
        before = service.events.last_id

        await service.tick()
        await service.tick()
        assert service.sessions == []
        (event,) = service.events.after(before)  # zgłoszone raz
        assert (event["task_id"], event["outcome"]) == (task_id, "refused")
        assert "Nie wznowiono po limicie" in event["summary"]

        foreign.unlink()
        await service.tick()
        assert service.status(task_id) == "done"

    play(tmp_path, scenario)


def test_task_with_own_changes_goes_before_blocked_one(tmp_path) -> None:
    """Pierwsze zadanie ma czyste drzewo z chwili limitu, a w repo leży praca drugiego."""

    async def scenario(service: Service) -> None:
        first, second = service.new_task(), service.new_task()
        await service.pause(first)
        service.write = "a.py"
        await service.pause(second)
        service.limited, service.write = False, None
        service.now = DUE
        before = service.events.last_id

        await service.tick()
        assert (service.status(first), service.status(second)) == ("blocked", "done")
        await service.tick()
        assert service.status(first) == "done"
        assert {event["outcome"] for event in service.events.after(before)} == {"ok"}

    play(tmp_path, scenario)


def test_queued_resume_refuses_changes_left_by_previous_task(tmp_path) -> None:
    """Przypadek z `docs/tech-debt.md`: wznowienie czeka za zadaniem, które zostawia zmiany."""

    async def scenario(service: Service) -> None:
        paused, other = service.new_task(), service.new_task()
        await service.pause(paused)
        service.limited, service.write = False, "cudze.py"
        service.reviewer.verdict = Verdict("model_error", False, "Błąd.", None)
        service.queue.submit(other)
        service.queue.submit(paused)
        await service.idle()

        assert service.sessions == [None]
        assert service.queue.state()["finished"][-1]["outcome"] == "refused"
        assert limit_pause(service.store.get(paused)) is not None
        assert git(service.repo, "log", "--format=%s").split() == ["start"]

    play(tmp_path, scenario)


def test_edit_of_unfinished_work_is_refused(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        task_id = service.new_task()
        service.write = "a.py"
        await service.pause(task_id)
        (service.repo / "a.py").write_text("x = 2\n", encoding="utf-8")
        with pytest.raises(RunRefusedError, match="inne zmiany niż w chwili"):
            service.runner.check(task_id)

    play(tmp_path, scenario)


def test_old_entry_without_details_requires_clean_tree(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        task_id = service.new_task()
        entry = "Friday: wstrzymano, powód: limit; sesja: s-1; ponowne `jarvis run` wznowi pracę"
        service.store.append_log(task_id, entry)
        service.store.update_status(task_id, "blocked")
        pause = limit_pause(service.store.get(task_id))
        assert pause is not None
        assert (pause.session, pause.resets_at, pause.tree) == ("s-1", None, None)

        service.runner.check(task_id)
        (service.repo / "a.py").write_text("x\n", encoding="utf-8")
        with pytest.raises(RunRefusedError):
            service.runner.check(task_id)

    play(tmp_path, scenario)


def test_tree_state_depends_on_paths_and_content(tmp_path) -> None:
    repo = Service(tmp_path).repo
    assert tree_state(repo) == CLEAN_TREE
    file = repo / "zażółć plik.txt"
    file.write_bytes(b"\xff\x00")
    first = tree_state(repo)
    assert first == tree_state(repo) != CLEAN_TREE
    git(repo, "add", "-A")
    assert tree_state(repo) == first  # samo `git add` niczego nie zmienia
    file.write_bytes(b"\xff\x01")
    assert tree_state(repo) != first
    git(repo, "commit", "-q", "-m", "plik")
    file.unlink()
    assert tree_state(repo) not in (first, CLEAN_TREE)
    with pytest.raises(CommitError):
        tree_state(tmp_path / "brak")


# --- czas z SDK i działanie w usłudze ---


def test_reset_of_rejected_limit_is_not_overwritten() -> None:
    turn = Turn(None)
    turn.observe(limit_event(NOW, "allowed_warning"))
    turn.observe(limit_event(RESET))
    turn.observe(limit_event(NOW, "allowed"))
    turn.observe(result(limited=True))
    assert turn.reply().resets_at == int(RESET.timestamp())


def test_service_resumes_paused_task_on_start(tmp_path) -> None:
    async def scenario(service: Service) -> None:
        task_id = service.new_task()
        service.resets = None
        await service.pause(task_id)
        service.limited = False
        unused: Any = object()
        app = create_app(
            unused,
            service.runner,
            service.store,
            InboxStore(tmp_path / "vault"),
            UsageLog(service.logs),
            service.events,
            ConversationLog(service.logs),
            unused,
            "t",
        )
        async with app.router.lifespan_context(app), asyncio.timeout(10):
            while service.status(task_id) != "done":
                await asyncio.sleep(0.01)
        assert service.sessions == ["friday-1"]

    play(tmp_path, scenario)


def test_watch_survives_errors(tmp_path, monkeypatch, caplog) -> None:
    monkeypatch.setattr(limit_resume, "CHECK_INTERVAL_S", 0)

    async def scenario(service: Service) -> None:
        calls = 0
        done = asyncio.Event()

        def broken() -> None:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError("dysk")
            done.set()

        monkeypatch.setattr(service.resumer, "run_due", broken)
        watcher = asyncio.create_task(service.resumer.watch())
        async with asyncio.timeout(10):
            await done.wait()
        watcher.cancel()

    play(tmp_path, scenario)
    assert "Błąd wznawiania po limicie: OSError: dysk" in caplog.text
