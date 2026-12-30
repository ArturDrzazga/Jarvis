"""Testy warunków startu `run`: czyste drzewo, gałąź, jedno zadanie naraz, `.gitignore`."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from claude_agent_sdk import ClaudeAgentOptions, ResultMessage

from jarvis import api
from jarvis.api import TOKEN_HEADER, build_app, create_app
from jarvis.config import load_settings
from jarvis.conversations import ConversationLog
from jarvis.events import EventLog
from jarvis.friday import FridayRunner, RunRefusedError, load_friday_prompt
from jarvis.inbox import InboxStore
from jarvis.review import Reviewer, Verdict
from jarvis.tasks import Task, TaskStore
from jarvis.usage import UsageLog

NOW = datetime(2026, 12, 28, 12, 0)
TOKEN = "sekretny-token"
NO_REPORTS: Any = None  # raporty: test_reports.py
AUTH = {TOKEN_HEADER: TOKEN}


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8"
    )
    return done.stdout


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "gitrepo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "Test")
    git(path, "config", "user.email", "test@example.invalid")
    (path / ".gitignore").write_text(".env\n", encoding="utf-8")
    git(path, "add", ".gitignore")
    git(path, "commit", "-q", "-m", "start")
    return path


@pytest.fixture
def store(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path / "vault", clock=lambda: NOW)


@pytest.fixture
def inbox(tmp_path: Path) -> InboxStore:
    return InboxStore(tmp_path / "vault")


@pytest.fixture
def usage(tmp_path: Path) -> UsageLog:
    return UsageLog(tmp_path / "logs")


@pytest.fixture
def task_id(store: TaskStore) -> str:
    return store.create("Dodać funkcję", goal="Funkcja `add`.", criteria="- testy").id


def result(limited: bool = False) -> ResultMessage:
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


class EditingQuery:
    """Atrapa SDK: wykonuje `edit` (praca Fridaya na plikach) i zwraca wynik."""

    def __init__(self, edit: Callable[[], Any] = lambda: None, limited: bool = False) -> None:
        self.edit = edit
        self.limited = limited
        self.calls = 0

    async def __call__(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        self.calls += 1
        self.edit()
        yield result(self.limited)


class ApprovingReviewer(Reviewer):
    """Recenzent, który zawsze akceptuje."""

    def __init__(self) -> None:
        pass

    async def review(self, task: Task, round_no: int, deadline: float) -> Verdict:
        return Verdict("ok", True, "WERDYKT: APPROVED", "rev-1")


@pytest.fixture
def make_runner(
    store: TaskStore, usage: UsageLog, tmp_path: Path, repo: Path
) -> Callable[..., FridayRunner]:
    def make(query: Any, workdir: Path = repo, **kwargs: Any) -> FridayRunner:
        return FridayRunner(
            store,
            usage,
            workdir,
            tmp_path / "private",
            query_fn=query,
            timeout=5,
            reviewer=ApprovingReviewer(),
            **kwargs,
        )

    return make


def assert_refused(runner: FridayRunner, store: TaskStore, task_id: str, match: str) -> None:
    """`run` odmawia, a zadanie i jego log zostają bez zmian."""
    before = store.get(task_id)
    with pytest.raises(RunRefusedError, match=match):
        asyncio.run(runner.run(task_id))
    assert store.get(task_id) == before


# --- czyste drzewo i gałąź ---


def test_clean_repo_on_branch_runs_and_commits(make_runner, repo, task_id) -> None:
    query = EditingQuery(lambda: (repo / "a.py").write_text("x = 1\n", encoding="utf-8"))
    outcome = asyncio.run(make_runner(query).run(task_id))
    assert outcome.status == "done"
    assert git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["a.py"]


@pytest.mark.parametrize("name", ["nowy.txt", ".gitignore"])
def test_dirty_tree_is_refused(make_runner, store, repo, task_id, name) -> None:
    (repo / name).write_text("zmiana\n", encoding="utf-8")
    query = EditingQuery()
    assert_refused(make_runner(query), store, task_id, "niezacommitowane zmiany")
    assert query.calls == 0


def test_untracked_files_count_despite_git_config(make_runner, store, repo, task_id) -> None:
    git(repo, "config", "status.showUntrackedFiles", "no")
    (repo / "nowy.txt").write_text("x\n", encoding="utf-8")
    assert_refused(make_runner(EditingQuery()), store, task_id, "niezacommitowane zmiany")


def test_ignored_files_do_not_block(make_runner, repo, task_id) -> None:
    (repo / ".env").write_text("X=1\n", encoding="utf-8")
    assert asyncio.run(make_runner(EditingQuery()).run(task_id)).status == "done"


def test_other_branch_is_refused(make_runner, store, repo, task_id) -> None:
    git(repo, "checkout", "-q", "-b", "inna")
    query = EditingQuery()
    assert_refused(make_runner(query), store, task_id, "gałęzi inna, a Friday pracuje na main")
    assert query.calls == 0


def test_detached_head_is_refused(make_runner, store, repo, task_id) -> None:
    git(repo, "checkout", "-q", "--detach")
    assert_refused(make_runner(EditingQuery()), store, task_id, "odłączony HEAD")


def test_configured_branch_is_accepted(make_runner, repo, task_id) -> None:
    git(repo, "checkout", "-q", "-b", "praca")
    runner = make_runner(EditingQuery(), branch="praca")
    assert "na gałęzi `praca`" in runner.prompt
    assert asyncio.run(runner.run(task_id)).status == "done"


def test_folder_without_repo_is_refused(make_runner, store, tmp_path, task_id) -> None:
    folder = tmp_path / "zwykly"
    folder.mkdir()
    runner = make_runner(EditingQuery(), workdir=folder)
    assert_refused(runner, store, task_id, "Nie można sprawdzić repozytorium")


def test_prompt_names_main_by_default(tmp_path: Path) -> None:
    assert "na gałęzi `main`" in load_friday_prompt(tmp_path)


# --- wznowienie po limicie ---


def test_resume_after_limit_accepts_unfinished_work(make_runner, repo, task_id) -> None:
    unfinished = EditingQuery(
        lambda: (repo / "a.py").write_text("x = 1\n", encoding="utf-8"), limited=True
    )
    assert asyncio.run(make_runner(unfinished).run(task_id)).status == "blocked"

    assert asyncio.run(make_runner(EditingQuery()).run(task_id)).status == "done"
    assert git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["a.py"]


def test_resume_after_limit_still_checks_branch(make_runner, store, repo, task_id) -> None:
    asyncio.run(make_runner(EditingQuery(limited=True)).run(task_id))
    git(repo, "checkout", "-q", "-b", "inna")
    assert_refused(make_runner(EditingQuery()), store, task_id, "gałęzi inna")


# --- .gitignore ---


@pytest.mark.parametrize("name", [".gitignore", "pakiet/.gitignore", "pakiet/.GitIgnore"])
def test_gitignore_change_blocks_without_commit(make_runner, store, repo, task_id, name) -> None:
    def edit() -> None:
        (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).write_text("!.env\n", encoding="utf-8")

    outcome = asyncio.run(make_runner(EditingQuery(edit)).run(task_id))

    assert (outcome.status, outcome.outcome) == ("blocked", "commit_error")
    assert ".gitignore został zmieniony" in store.get(task_id).log
    assert git(repo, "log", "--format=%s").split() == ["start"]
    assert git(repo, "diff", "--cached", "--name-only") == ""


def test_gitignore_removal_blocks_without_commit(make_runner, repo, task_id) -> None:
    outcome = asyncio.run(
        make_runner(EditingQuery(lambda: (repo / ".gitignore").unlink())).run(task_id)
    )
    assert outcome.status == "blocked"
    assert git(repo, "log", "--format=%s").split() == ["start"]


# --- API: 409 ---


def post_run(app: Any, *task_ids: str) -> list[httpx.Response]:
    """Równoczesne `POST /tasks/{id}/run`, wysłane w podanej kolejności."""
    return post_paths(app, *(f"/tasks/{item}/run" for item in task_ids))


def last_run(app: Any) -> dict[str, Any]:
    """Wynik ostatniego zakończonego uruchomienia z `GET /runner`."""

    async def fetch() -> dict[str, Any]:
        async with http_client(app) as client:
            return (await client.get("/runner", headers=AUTH)).json()["finished"][-1]

    return asyncio.run(fetch())


def test_second_run_waits_until_first_ends(make_runner, store, inbox, usage, task_id) -> None:
    second = store.create("Drugie").id
    working = 0

    async def slow_query(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        nonlocal working
        working += 1
        assert working == 1  # nigdy dwa zadania naraz
        await asyncio.sleep(0.1)
        working -= 1
        yield result()

    app = create_app(
        object(),
        make_runner(slow_query),
        store,
        inbox,
        usage,
        EventLog(usage.path.parent),
        ConversationLog(usage.path.parent),
        NO_REPORTS,
        TOKEN,
    )
    responses = post_run(app, task_id, second)

    assert [response.status_code for response in responses] == [202, 202]
    assert [response.json()["position"] for response in responses] == [0, 1]
    assert [store.get(item).status for item in (task_id, second)] == ["done", "done"]


def test_runner_itself_refuses_second_task(make_runner, store, task_id) -> None:
    second = store.create("Drugie").id
    started = asyncio.Event()

    async def slow_query(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        started.set()
        await asyncio.sleep(0.1)
        yield result()

    async def scenario() -> None:
        runner = make_runner(slow_query)
        first = asyncio.create_task(runner.run(task_id))
        await started.wait()
        with pytest.raises(RunRefusedError, match=f"Friday pracuje już nad {task_id}"):
            await runner.run(second)
        await first

    asyncio.run(scenario())
    assert (store.get(task_id).status, store.get(second).status) == ("done", "todo")


def test_queued_task_is_refused_when_previous_left_changes(
    make_runner, store, inbox, usage, repo, task_id
) -> None:
    second = store.create("Drugie").id
    calls = 0

    async def unfinished(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        nonlocal calls
        calls += 1
        (repo / "praca.txt").write_text("x\n", encoding="utf-8")
        await asyncio.sleep(0.2)  # drugie zgłoszenie przychodzi w trakcie pracy
        yield result(limited=True)

    app = create_app(
        object(),
        make_runner(unfinished),
        store,
        inbox,
        usage,
        EventLog(usage.path.parent),
        ConversationLog(usage.path.parent),
        NO_REPORTS,
        TOKEN,
    )
    responses = post_run(app, task_id, second)

    assert [response.status_code for response in responses] == [202, 202]
    assert (store.get(task_id).status, store.get(second).status) == ("blocked", "todo")
    refused = last_run(app)
    assert (refused["task_id"], refused["status"], refused["outcome"]) == (second, None, "refused")
    assert "niezacommitowane zmiany" in refused["text"]
    assert calls == 1


def test_refused_run_releases_the_runner(make_runner, store, inbox, usage, repo, task_id) -> None:
    app = create_app(
        object(),
        make_runner(EditingQuery()),
        store,
        inbox,
        usage,
        EventLog(usage.path.parent),
        ConversationLog(usage.path.parent),
        NO_REPORTS,
        TOKEN,
    )
    (repo / "nowy.txt").write_text("x\n", encoding="utf-8")
    [refused] = post_run(app, task_id)
    assert refused.status_code == 409
    assert "niezacommitowane zmiany" in refused.json()["detail"]

    (repo / "nowy.txt").unlink()
    assert post_run(app, task_id)[0].status_code == 202
    assert store.get(task_id).status == "done"


def test_build_app_passes_branch_to_runner(monkeypatch, tmp_path, repo) -> None:
    built: list[Any] = []
    monkeypatch.setattr(api, "create_app", lambda *args: built.extend(args))
    build_app(
        load_settings(
            {
                "JARVIS_VAULT_DIR": str(tmp_path / "vault"),
                "JARVIS_LOG_DIR": str(tmp_path / "logs"),
                "JARVIS_PRIVATE_DIR": str(tmp_path / "private"),
                "FRIDAY_WORKDIR": str(repo),
                "FRIDAY_BRANCH": "praca",
                "JARVIS_LOCAL_TOKEN": TOKEN,
            },
            env_file=None,
        )
    )
    runner, store = built[1:3]
    assert_refused(runner, store, store.create("Zadanie").id, "Friday pracuje na praca")


# --- API: zatwierdzenie propozycji `run` ---


def http_client(app: Any) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def post_paths(app: Any, *paths: str) -> list[httpx.Response]:
    """Równoczesne żądania POST w podanej kolejności; czeka też na koniec pracy w tle."""

    async def send() -> list[httpx.Response]:
        async with http_client(app) as client, asyncio.timeout(20):
            posts = (client.post(path, headers=AUTH) for path in paths)
            responses = list(await asyncio.gather(*posts))
            while True:
                state = (await client.get("/runner", headers=AUTH)).json()
                if state["current"] is None and not state["queue"]:
                    return responses
                await asyncio.sleep(0.01)

    return asyncio.run(send())


def test_approved_run_respects_start_conditions(
    make_runner, store, inbox, usage, repo, task_id
) -> None:
    query = EditingQuery()
    app = create_app(
        object(),
        make_runner(query),
        store,
        inbox,
        usage,
        EventLog(usage.path.parent),
        ConversationLog(usage.path.parent),
        NO_REPORTS,
        TOKEN,
    )
    inbox.create("run", task_id)
    (repo / "nowy.txt").write_text("x\n", encoding="utf-8")
    [refused] = post_paths(app, "/inbox/P-0001/approve")
    assert refused.status_code == 409
    assert "niezacommitowane zmiany" in refused.json()["detail"]
    assert (inbox.get("P-0001").status, store.get(task_id).status) == ("pending", "todo")
    assert query.calls == 0

    (repo / "nowy.txt").unlink()
    [accepted] = post_paths(app, "/inbox/P-0001/approve")
    assert accepted.json()["run"]["position"] == 0
    assert (inbox.get("P-0001").status, store.get(task_id).status) == ("approved", "done")


def test_run_proposal_is_approved_when_queued(make_runner, store, inbox, usage, task_id) -> None:
    second = store.create("Drugie").id
    seen: list[str] = []

    async def slow_query(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        seen.append(inbox.get(f"P-000{len(seen) + 1}").status)  # propozycja tego zadania
        await asyncio.sleep(0.2)
        yield result()

    app = create_app(
        object(),
        make_runner(slow_query),
        store,
        inbox,
        usage,
        EventLog(usage.path.parent),
        ConversationLog(usage.path.parent),
        NO_REPORTS,
        TOKEN,
    )
    inbox.create("run", task_id)
    inbox.create("run", second)
    first, repeated, rejected, queued = post_paths(
        app,
        "/inbox/P-0001/approve",
        "/inbox/P-0001/approve",
        "/inbox/P-0001/reject",
        "/inbox/P-0002/approve",
    )

    assert seen == ["approved", "approved"]
    assert first.json()["run"]["position"] == 0
    assert (repeated.status_code, rejected.status_code) == (409, 409)
    assert "ma już decyzję" in repeated.json()["detail"]
    assert (queued.status_code, queued.json()["run"]["position"]) == (200, 1)
    assert [store.get(item).status for item in (task_id, second)] == ["done", "done"]


def test_proposal_of_task_already_in_queue_stays_pending(
    make_runner, store, inbox, usage, task_id
) -> None:
    app = create_app(
        object(),
        make_runner(EditingQuery()),
        store,
        inbox,
        usage,
        EventLog(usage.path.parent),
        ConversationLog(usage.path.parent),
        NO_REPORTS,
        TOKEN,
    )
    inbox.create("run", task_id)
    _, duplicate = post_paths(app, f"/tasks/{task_id}/run", "/inbox/P-0001/approve")
    assert duplicate.status_code == 409
    assert inbox.get("P-0001").status == "pending"


def test_simultaneous_approvals_create_one_task(make_runner, store, inbox, usage) -> None:
    app = create_app(
        object(),
        make_runner(EditingQuery()),
        store,
        inbox,
        usage,
        EventLog(usage.path.parent),
        ConversationLog(usage.path.parent),
        NO_REPORTS,
        TOKEN,
    )
    inbox.create("task", "# Tytuł\n\n## Cel\n\nCel.\n\n## Kryteria ukończenia\n\n- testy")
    responses = post_paths(app, *["/inbox/P-0001/approve"] * 5)
    assert sorted(response.status_code for response in responses) == [200, 409, 409, 409, 409]
    assert len(store.list()) == 1


DELEGATE = "# Tytuł\n\nAgent: friday\n\n## Cel\n\nCel.\n\n## Kryteria ukończenia\n\n- testy"


def test_approved_delegation_respects_start_conditions(
    make_runner, store, inbox, usage, repo
) -> None:
    """Odmowa nie zostawia zadania, a ponowne kliknięcia nie tworzą drugiego."""
    query = EditingQuery()
    app = create_app(
        object(),
        make_runner(query),
        store,
        inbox,
        usage,
        EventLog(usage.path.parent),
        ConversationLog(usage.path.parent),
        NO_REPORTS,
        TOKEN,
    )
    inbox.create("delegate", DELEGATE)
    (repo / "nowy.txt").write_text("x\n", encoding="utf-8")
    [refused] = post_paths(app, "/inbox/P-0001/approve")
    assert refused.status_code == 409
    assert "niezacommitowane zmiany" in refused.json()["detail"]
    assert (inbox.get("P-0001").status, store.list(), query.calls) == ("pending", [], 0)

    (repo / "nowy.txt").unlink()
    responses = post_paths(app, *["/inbox/P-0001/approve"] * 3)
    assert sorted(response.status_code for response in responses) == [200, 409, 409]
    [task] = store.list()
    assert (inbox.get("P-0001").status, task.status) == ("approved", "done")
