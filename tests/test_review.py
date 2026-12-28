"""Testy recenzenta i pętli recenzji Fridaya z zamockowanymi werdyktami (bez modelu)."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import ClaudeAgentOptions, CLIConnectionError, ResultMessage

from jarvis.friday import MAX_REVIEW_ROUNDS, FridayRunner, RunResult
from jarvis.review import (
    FORMAT_RULES,
    NO_CHANGES_TEXT,
    CommitError,
    Reviewer,
    Verdict,
    build_reviewer_options,
    git_commit,
    load_reviewer_prompt,
    parse_verdict,
    review_prompt,
)
from jarvis.tasks import Task, TaskStore
from jarvis.usage import UsageLog

NOW = datetime(2026, 12, 22, 12, 0)
APPROVE = "WERDYKT: APPROVED\nZADANIE: T-0001\nKRYTERIA:\n- testy: OK"
REJECT = "WERDYKT: CHANGES_REQUESTED\nDO POPRAWY: brak testu dla zera"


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


class SequenceQuery:
    """Atrapa `query`: kolejne wywołania dostają kolejne skrypty (wiadomości lub wyjątek)."""

    def __init__(self, *scripts: list[Any] | BaseException | str) -> None:
        self.scripts = list(scripts)
        self.calls: list[tuple[str, ClaudeAgentOptions]] = []

    async def __call__(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        self.calls.append((prompt, options))
        script = self.scripts.pop(0)
        if script == "hang":
            await asyncio.sleep(60)
        elif isinstance(script, BaseException):
            raise script
        else:
            for message in script:
                yield message


class FakeReviewer(Reviewer):
    """Recenzent zwracający zaplanowane werdykty."""

    def __init__(self, *verdicts: Verdict) -> None:
        self.verdicts = list(verdicts)
        self.rounds: list[int] = []

    async def review(self, task: Task, round_no: int, deadline: float) -> Verdict:
        self.rounds.append(round_no)
        return self.verdicts.pop(0)


class FakeCommit:
    """Atrapa commita: zapamiętuje wiadomość, zwraca skrót albo rzuca `CommitError`."""

    def __init__(self, error: str | None = None) -> None:
        self.error = error
        self.calls: list[tuple[Path, str]] = []

    def __call__(self, workdir: Path, message: str) -> str:
        self.calls.append((workdir, message))
        if self.error is not None:
            raise CommitError(self.error)
        return "abc1234"


def approved(text: str = APPROVE) -> Verdict:
    return Verdict("ok", True, text, "rev-1")


def rejected(text: str = REJECT) -> Verdict:
    return Verdict("ok", False, text, "rev-1")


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
    reviewer: Reviewer,
    commit: FakeCommit,
    timeout: float = 5,
) -> FridayRunner:
    return FridayRunner(
        store,
        usage,
        tmp_path / "repo",
        tmp_path / "private",
        query_fn=query,
        timeout=timeout,
        reviewer=reviewer,
        commit_fn=commit,
        check_fn=lambda *args: None,  # warunki startu: test_run_conditions.py
    )


def run(runner: FridayRunner, task_id: str) -> RunResult:
    return asyncio.run(runner.run(task_id))


# --- pętla: akceptacja ---


def test_approved_first_round_commits_and_marks_done(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery([result("Zrobione.")])
    reviewer = FakeReviewer(approved())
    commit = FakeCommit()
    outcome = run(make_runner(store, usage, tmp_path, query, reviewer, commit), task_id)

    assert outcome == RunResult(task_id, "done", "ok", "Zrobione.", "friday-1", 1)
    assert commit.calls == [(tmp_path / "repo", f"[{task_id}] Dodać funkcję")]
    task = store.get(task_id)
    assert task.status == "done"
    assert "Recenzent (runda 1/3): APPROVED — WERDYKT: APPROVED" in task.log
    assert f"commit: abc1234 [{task_id}] Dodać funkcję" in task.log
    assert "status: in_progress → review" in task.log
    assert task.log.splitlines()[-1].endswith("status: review → done")
    assert len(query.calls) == 1


def test_changes_then_approved_resumes_friday_with_review(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery([result("Wersja 1.")], [result("Poprawione.")])
    reviewer = FakeReviewer(rejected(), approved())
    commit = FakeCommit()
    outcome = run(make_runner(store, usage, tmp_path, query, reviewer, commit), task_id)

    assert (outcome.status, outcome.outcome, outcome.rounds) == ("done", "ok", 2)
    assert outcome.text == "Poprawione."
    assert reviewer.rounds == [1, 2]
    fix_prompt, fix_options = query.calls[1]
    assert "Recenzent odrzucił zmiany (runda 1)" in fix_prompt
    assert "brak testu dla zera" in fix_prompt
    assert f"# Zadanie {task_id}: Dodać funkcję" in fix_prompt
    assert fix_options.resume == "friday-1"
    assert query.calls[0][1].resume is None
    log = store.get(task_id).log
    assert "Recenzent (runda 1/3): CHANGES_REQUESTED" in log
    assert "Friday (poprawka 1): Poprawione." in log
    assert "Recenzent (runda 2/3): APPROVED" in log
    assert len(commit.calls) == 1


def test_usage_has_entry_per_friday_session(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery([result("A")], [result("B")])
    runner = make_runner(
        store, usage, tmp_path, query, FakeReviewer(rejected(), approved()), FakeCommit()
    )
    run(runner, task_id)
    entries = usage.read()
    assert [entry["component"] for entry in entries] == ["friday", "friday"]
    assert all(entry["task_id"] == task_id for entry in entries)


# --- pętla: odrzucenia i błędy ---


def test_three_rejections_block_task(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery([result("1")], [result("2")], [result("3")])
    reviewer = FakeReviewer(rejected(), rejected(), rejected("WERDYKT: CHANGES_REQUESTED\nostatni"))
    commit = FakeCommit()
    outcome = run(make_runner(store, usage, tmp_path, query, reviewer, commit), task_id)

    assert MAX_REVIEW_ROUNDS == 3
    assert (outcome.status, outcome.outcome, outcome.rounds) == ("blocked", "changes_requested", 3)
    assert "ostatni" in outcome.text
    assert reviewer.rounds == [1, 2, 3]
    assert len(query.calls) == 3  # praca + 2 poprawki, bez czwartej sesji
    assert commit.calls == []
    task = store.get(task_id)
    assert task.status == "blocked"
    assert "Recenzent (runda 3/3): CHANGES_REQUESTED" in task.log
    assert "Friday: błąd: recenzent odrzucił zmiany 3 razy" in task.log
    assert task.log.splitlines()[-1].endswith("status: review → blocked")


def test_reviewer_error_blocks_task(store, usage, tmp_path, task_id) -> None:
    reviewer = FakeReviewer(Verdict("rate_limit", False, "Limit wyczerpany.", None))
    commit = FakeCommit()
    query = SequenceQuery([result("Zrobione.")])
    outcome = run(make_runner(store, usage, tmp_path, query, reviewer, commit), task_id)

    assert (outcome.status, outcome.outcome, outcome.rounds) == ("blocked", "rate_limit", 1)
    assert commit.calls == []
    assert "Friday: błąd: recenzent: rate_limit — Limit wyczerpany." in store.get(task_id).log


def test_friday_fix_error_blocks_task(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery([result("Wersja 1.")], CLIConnectionError("brak sieci"))
    reviewer = FakeReviewer(rejected())
    outcome = run(make_runner(store, usage, tmp_path, query, reviewer, FakeCommit()), task_id)

    assert (outcome.status, outcome.outcome, outcome.rounds) == ("blocked", "model_error", 1)
    assert store.get(task_id).status == "blocked"
    assert usage.read()[-1]["outcome"] == "model_error"


def test_timeout_covers_review_loop(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery([result("Wersja 1.")], "hang")
    reviewer = FakeReviewer(rejected())
    runner = make_runner(store, usage, tmp_path, query, reviewer, FakeCommit(), timeout=0.2)
    outcome = run(runner, task_id)

    assert (outcome.status, outcome.outcome) == ("blocked", "timeout")
    assert "Friday: błąd: timeout" in store.get(task_id).log


def test_commit_error_blocks_task(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery([result("Zrobione.")])
    commit = FakeCommit(error="git commit: nic")
    outcome = run(
        make_runner(store, usage, tmp_path, query, FakeReviewer(approved()), commit), task_id
    )

    assert (outcome.status, outcome.outcome) == ("blocked", "commit_error")
    assert "Friday: błąd: commit: git commit: nic" in store.get(task_id).log


def test_friday_failure_skips_review(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery(CLIConnectionError("brak sieci"))
    reviewer = FakeReviewer(approved())
    commit = FakeCommit()
    outcome = run(make_runner(store, usage, tmp_path, query, reviewer, commit), task_id)

    assert (outcome.status, outcome.rounds) == ("blocked", 0)
    assert reviewer.rounds == []
    assert commit.calls == []


def test_unexpected_error_in_review_blocks_and_propagates(store, usage, tmp_path, task_id) -> None:
    class BrokenReviewer(FakeReviewer):
        async def review(self, task: Task, round_no: int, deadline: float) -> Verdict:
            raise ValueError("zepsuty recenzent")

    query = SequenceQuery([result("Zrobione.")])
    with pytest.raises(ValueError, match="zepsuty"):
        run(make_runner(store, usage, tmp_path, query, BrokenReviewer(), FakeCommit()), task_id)
    task = store.get(task_id)
    assert task.status == "blocked"
    assert "Nieoczekiwany błąd runnera: zepsuty recenzent" in task.log


# --- Reviewer z atrapą SDK ---


def make_reviewer(usage: UsageLog, tmp_path: Path, query: SequenceQuery) -> Reviewer:
    return Reviewer(usage, tmp_path / "repo", tmp_path / "private", query_fn=query)


def review(reviewer: Reviewer, task: Task, timeout: float = 5) -> Verdict:
    async def go() -> Verdict:
        deadline = asyncio.get_running_loop().time() + timeout
        return await reviewer.review(task, 2, deadline)

    return asyncio.run(go())


def test_reviewer_parses_approved(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery([result(APPROVE, "rev-9")])
    verdict = review(make_reviewer(usage, tmp_path, query), store.get(task_id))

    assert verdict == Verdict("ok", True, APPROVE, "rev-9")
    [(prompt, options)] = query.calls
    assert f"zadania {task_id}: Dodać funkcję (runda 2)" in prompt
    assert "- testy" in prompt
    assert options.cwd == str(tmp_path / "repo")
    [entry] = usage.read()
    assert (entry["component"], entry["task_id"], entry["outcome"]) == ("reviewer", task_id, "ok")


def test_reviewer_parses_changes_requested(store, usage, tmp_path, task_id) -> None:
    verdict = review(
        make_reviewer(usage, tmp_path, SequenceQuery([result(REJECT)])), store.get(task_id)
    )
    assert (verdict.outcome, verdict.approved) == ("ok", False)


def test_reviewer_without_verdict_is_not_approved(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery([result("Wygląda dobrze.")])
    verdict = review(make_reviewer(usage, tmp_path, query), store.get(task_id))
    assert (verdict.outcome, verdict.approved) == ("ok", False)


def test_reviewer_sdk_error(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery(CLIConnectionError("brak sieci"))
    verdict = review(make_reviewer(usage, tmp_path, query), store.get(task_id))
    assert (verdict.outcome, verdict.approved) == ("model_error", False)
    assert usage.read()[0]["outcome"] == "model_error"


def test_reviewer_no_result(store, usage, tmp_path, task_id) -> None:
    verdict = review(make_reviewer(usage, tmp_path, SequenceQuery([])), store.get(task_id))
    assert (verdict.outcome, verdict.approved) == ("model_error", False)


def test_reviewer_timeout(store, usage, tmp_path, task_id) -> None:
    query = SequenceQuery("hang")
    verdict = review(make_reviewer(usage, tmp_path, query), store.get(task_id), timeout=0.05)
    assert (verdict.outcome, verdict.approved) == ("timeout", False)
    assert usage.read()[0]["outcome"] == "timeout"


def test_reviewer_options_are_read_only(tmp_path: Path) -> None:
    options = build_reviewer_options(tmp_path, "prompt")
    assert options.setting_sources == []
    assert options.tools == ["Read", "Glob", "Grep", "Bash"]
    for tool in ("Edit", "Write"):
        assert tool not in options.allowed_tools
        assert tool in options.disallowed_tools
    bash = [tool for tool in options.allowed_tools if tool.startswith("Bash")]
    assert "Bash(uv run pytest:*)" in bash
    assert not any("commit" in tool or "push" in tool for tool in bash)
    assert options.permission_mode == "dontAsk"


def test_reviewer_prompt_keeps_format(tmp_path: Path) -> None:
    assert load_reviewer_prompt(tmp_path).endswith(FORMAT_RULES)
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "reviewer.md").write_text("Mój recenzent.\n", encoding="utf-8")
    assert load_reviewer_prompt(tmp_path) == f"Mój recenzent.\n\n{FORMAT_RULES}"


def test_review_prompt_marks_empty_criteria(store: TaskStore) -> None:
    assert "## Kryteria ukończenia\n(brak)" in review_prompt(store.create("Pusto"), 1)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("WERDYKT: APPROVED", True),
        ("**WERDYKT:** APPROVED\nreszta", True),
        ("Wstęp\nWERDYKT: APPROVED", True),
        ("WERDYKT: CHANGES_REQUESTED", False),
        ("APPROVED", False),
        ("", False),
    ],
)
def test_parse_verdict(text: str, expected: bool) -> None:
    assert parse_verdict(text) is expected


# --- commit przez git ---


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


def test_git_commit_commits_changes(repo: Path) -> None:
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    (repo / ".env").write_text("SEKRET=1\n", encoding="utf-8")
    short = git_commit(repo, "[T-0001] Dodać funkcję")

    assert short == git(repo, "rev-parse", "--short", "HEAD").strip()
    assert git(repo, "log", "-1", "--format=%s").strip() == "[T-0001] Dodać funkcję"
    assert git(repo, "show", "--name-only", "--format=", "HEAD").split() == ["a.py"]
    assert ".env" not in git(repo, "ls-files").split()


def test_git_commit_without_changes(repo: Path) -> None:
    assert git_commit(repo, "[T-0001] nic") == NO_CHANGES_TEXT
    assert git(repo, "log", "-1", "--format=%s").strip() == "start"


def test_git_commit_outside_repo_raises(tmp_path: Path) -> None:
    folder = tmp_path / "zwykly"
    folder.mkdir()
    with pytest.raises(CommitError, match="git status"):
        git_commit(folder, "[T-0001] x")
