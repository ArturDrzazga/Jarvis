"""Runner Fridaya: zadanie z vaulta → sesja Agent SDK w katalogu roboczym → wynik w logu zadania."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKError, query
from claude_agent_sdk.types import SystemPromptPreset

from jarvis.engine import OUTCOME_FAILURE, OUTCOME_MODEL_ERROR, OUTCOME_OK, QueryFn, Reply, Turn
from jarvis.review import CommitError, CommitFn, Reviewer, git_commit
from jarvis.tasks import Task, TaskStore
from jarvis.usage import UsageLog

COMPONENT = "friday"
PROMPT_FILE = Path("prompts") / "friday.md"
DEFAULT_PROMPT = "Jesteś Friday, agent programistyczny. Realizujesz jedno zadanie z vaulta Jarvisa."
RULES = (
    "Zasady, których nie wolno złamać:\n"
    "- Pracujesz w bieżącym repozytorium na gałęzi `main`; nie tworzysz innych gałęzi.\n"
    "- Nie commitujesz, nie robisz `git push` ani operacji przepisujących historię "
    "(`reset --hard`, `rebase`, `commit --amend`).\n"
    "- Na końcu napisz krótkie podsumowanie zmian po polsku."
)
DEFAULT_TIMEOUT = 3600.0  # sekundy na całą pracę nad zadaniem (Friday i recenzent)
MAX_REVIEW_ROUNDS = 3
LOG_SUMMARY_LIMIT = 300

FRIDAY_TOOLS = ("Read", "Glob", "Grep", "Edit", "Write", "Bash")
ALLOWED_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Edit",
    "Write",
    "Bash(uv run pytest:*)",
    "Bash(uv run ruff:*)",
    "Bash(git status:*)",
    "Bash(git diff:*)",
    "Bash(git log:*)",
)
FORBIDDEN_TOOLS = (
    "Bash(git push:*)",
    "Bash(git commit:*)",
    "Bash(git reset:*)",
    "Bash(git rebase:*)",
    "Bash(git checkout:*)",
    "Bash(git switch:*)",
    "Bash(git branch:*)",
    "Bash(git tag:*)",
    "Bash(git clean:*)",
    "Bash(git filter-branch:*)",
)

OUTCOME_TIMEOUT = "timeout"
OUTCOME_REJECTED = "changes_requested"
OUTCOME_COMMIT_ERROR = "commit_error"
TIMEOUT_TEXT = "Friday nie skończył w ciągu {seconds} s. Sesję przerwano."
REJECTED_TEXT = "recenzent odrzucił zmiany {rounds} razy"
NO_RESULT_TEXT = "Sesja Fridaya zakończyła się bez wyniku."
UNEXPECTED_TEXT = "Nieoczekiwany błąd runnera: {error}"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunResult:
    """Wynik pracy Fridaya nad zadaniem.

    `status` to nowy status zadania: `done` po akceptacji recenzenta i commicie, `review` po
    sukcesie bez recenzenta, `blocked` po błędzie lub odrzuceniach. `outcome`: `ok`,
    `rate_limit`, `model_error`, `timeout`, `changes_requested` albo `commit_error`.
    `rounds` to liczba rund recenzji (0 bez recenzenta).
    """

    task_id: str
    status: str
    outcome: str
    text: str
    session_id: str | None = None
    rounds: int = 0


def load_friday_prompt(private_dir: Path) -> str:
    """Prompt Fridaya z `private/prompts/friday.md` (lub domyślny) z dopisanymi zasadami."""
    path = private_dir / PROMPT_FILE
    text = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    return f"{text or DEFAULT_PROMPT}\n\n{RULES}"


def build_friday_options(
    workdir: Path, prompt: str, resume: str | None = None
) -> ClaudeAgentOptions:
    """Opcje sesji: katalog roboczy, ustawienia projektu, narzędzia plikowe i bezpieczny Bash.

    `resume` wznawia wcześniejszą sesję Fridaya (poprawki po recenzji).
    """
    system_prompt: SystemPromptPreset = {
        "type": "preset",
        "preset": "claude_code",
        "append": prompt,
    }
    return ClaudeAgentOptions(
        cwd=str(workdir),
        system_prompt=system_prompt,
        setting_sources=["project"],
        tools=list(FRIDAY_TOOLS),
        allowed_tools=list(ALLOWED_TOOLS),
        disallowed_tools=list(FORBIDDEN_TOOLS),
        permission_mode="dontAsk",
        strict_mcp_config=True,
        resume=resume,
    )


def task_prompt(task: Task) -> str:
    """Treść zadania przekazywana Fridayowi."""
    return (
        f"# Zadanie {task.id}: {task.title}\n\n"
        f"## Cel\n{task.goal or '(brak)'}\n\n"
        f"## Kryteria ukończenia\n{task.criteria or '(brak)'}\n\n"
        f"## Notatki\n{task.notes or '(brak)'}\n"
    )


def fix_prompt(task: Task, review: str, round_no: int) -> str:
    """Prośba o poprawkę po odrzuceniu przez recenzenta, z uwagami i treścią zadania."""
    return (
        f"Recenzent odrzucił zmiany (runda {round_no}). Popraw je według uwag, "
        f"nie commituj.\n\n## Uwagi recenzenta\n{review}\n\n{task_prompt(task)}"
    )


def one_line(text: str, limit: int = LOG_SUMMARY_LIMIT) -> str:
    """Tekst w jednej linii (wpis logu), skrócony do `limit` znaków."""
    flat = " ".join(text.split()) or "(brak treści)"
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


class FridayRunner:
    """Uruchamia Fridaya dla zadania: `claim` → sesja SDK → recenzja i poprawki → commit.

    Bez `reviewer` praca kończy się statusem `review`. Z recenzentem: `APPROVED` → commit
    (`commit_fn`) i `done`; `CHANGES_REQUESTED` → poprawka Fridaya, maks. `MAX_REVIEW_ROUNDS`
    rund, potem `blocked`. `timeout` obejmuje całą pracę. `query_fn` w testach to atrapa.
    """

    def __init__(
        self,
        store: TaskStore,
        usage: UsageLog,
        workdir: Path,
        private_dir: Path,
        query_fn: QueryFn = query,
        timeout: float = DEFAULT_TIMEOUT,
        reviewer: Reviewer | None = None,
        commit_fn: CommitFn = git_commit,
    ) -> None:
        self.store = store
        self.usage = usage
        self.workdir = workdir
        self.prompt = load_friday_prompt(private_dir)
        self.timeout = timeout
        self.reviewer = reviewer
        self._query = query_fn
        self._commit_fn = commit_fn

    async def run(self, task_id: str) -> RunResult:
        """Wykonaj zadanie. Brak zadania lub nie-`todo` → wyjątek z `TaskStore.claim`."""
        task = self.store.claim(task_id)
        self.store.append_log(task_id, f"Friday: start w {self.workdir}")
        deadline = asyncio.get_running_loop().time() + self.timeout
        try:
            reply = await self._work(task_id, task_prompt(task), None, deadline)
            result = self._finish(task_id, reply)
            if result.status != "review" or self.reviewer is None:
                return result
            return await self._review_loop(task, self.reviewer, reply, deadline)
        except Exception as error:
            self._block_quietly(task_id, UNEXPECTED_TEXT.format(error=error))
            raise

    async def _work(self, task_id: str, prompt: str, resume: str | None, deadline: float) -> Reply:
        """Jedna sesja Fridaya z wpisem w liczniku wywołań."""
        turn = Turn(resume)
        outcome = OUTCOME_FAILURE
        started = time.perf_counter()
        try:
            reply = await self._session(turn, prompt, resume, deadline)
            outcome = reply.outcome
            return reply
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000)
            self.usage.record(
                COMPONENT, duration_ms, outcome, session_id=turn.session_id, task_id=task_id
            )

    async def _session(self, turn: Turn, prompt: str, resume: str | None, deadline: float) -> Reply:
        """Sesja SDK do `deadline`; błędy SDK, sieci i timeout dają odpowiedź z `outcome`."""
        options = build_friday_options(self.workdir, self.prompt, resume)
        try:
            async with asyncio.timeout_at(deadline):
                async for item in self._query(prompt=prompt, options=options):
                    turn.observe(item)
        except TimeoutError:
            text = TIMEOUT_TEXT.format(seconds=round(self.timeout))
            return Reply(turn.session_id, text, OUTCOME_TIMEOUT)
        except (ClaudeSDKError, OSError) as error:
            logger.warning("Błąd sesji Fridaya: %s: %s", type(error).__name__, error)
            turn.observe_error(error)
        try:
            return turn.reply()
        except RuntimeError:
            return Reply(turn.session_id, NO_RESULT_TEXT, OUTCOME_MODEL_ERROR)

    async def _review_loop(
        self, task: Task, reviewer: Reviewer, reply: Reply, deadline: float
    ) -> RunResult:
        """Rundy recenzji i poprawek; zadanie zostaje w `review` aż do `done` albo `blocked`."""
        last_review = ""
        for round_no in range(1, MAX_REVIEW_ROUNDS + 1):
            verdict = await reviewer.review(task, round_no, deadline)
            if verdict.outcome != OUTCOME_OK:
                reason = f"recenzent: {verdict.outcome} — {verdict.text}"
                return self._stop(task.id, reason, verdict.outcome, verdict.text, reply, round_no)
            label = "APPROVED" if verdict.approved else "CHANGES_REQUESTED"
            self.store.append_log(
                task.id,
                f"Recenzent (runda {round_no}/{MAX_REVIEW_ROUNDS}): {label} — "
                f"{one_line(verdict.text)}",
            )
            if verdict.approved:
                return self._commit(task, reply, round_no)
            last_review = verdict.text
            if round_no == MAX_REVIEW_ROUNDS:
                break
            prompt = fix_prompt(task, verdict.text, round_no)
            reply = await self._work(task.id, prompt, reply.session_id, deadline)
            if reply.outcome != OUTCOME_OK:
                reason = f"{reply.outcome} — {reply.text}"
                return self._stop(task.id, reason, reply.outcome, reply.text, reply, round_no)
            self.store.append_log(task.id, f"Friday (poprawka {round_no}): {one_line(reply.text)}")
        reason = REJECTED_TEXT.format(rounds=MAX_REVIEW_ROUNDS)
        return self._stop(task.id, reason, OUTCOME_REJECTED, last_review, reply, MAX_REVIEW_ROUNDS)

    def _commit(self, task: Task, reply: Reply, rounds: int) -> RunResult:
        """Commit zmian po `APPROVED` i status `done`; błąd commita → `blocked`."""
        message = f"[{task.id}] {one_line(task.title)}"
        try:
            commit = self._commit_fn(self.workdir, message)
        except CommitError as error:
            reason = f"commit: {error}"
            return self._stop(task.id, reason, OUTCOME_COMMIT_ERROR, str(error), reply, rounds)
        self.store.append_log(task.id, f"commit: {commit} {message}")
        status = self.store.update_status(task.id, "done").status
        return RunResult(task.id, status, OUTCOME_OK, reply.text, reply.session_id, rounds)

    def _stop(
        self, task_id: str, reason: str, outcome: str, text: str, reply: Reply, rounds: int
    ) -> RunResult:
        """Zablokuj zadanie w trakcie recenzji i zwróć wynik."""
        status = self._block(task_id, reason)
        return RunResult(task_id, status, outcome, text, reply.session_id, rounds)

    def _finish(self, task_id: str, reply: Reply) -> RunResult:
        """Zapisz wynik w logu; sukces → `review`, błąd → `blocked`."""
        if reply.outcome == OUTCOME_OK:
            self.store.append_log(task_id, f"Friday: {one_line(reply.text)}")
            status = self.store.update_status(task_id, "review").status
        else:
            status = self._block(task_id, f"{reply.outcome} — {reply.text}")
        return RunResult(task_id, status, reply.outcome, reply.text, reply.session_id)

    def _block(self, task_id: str, reason: str) -> str:
        """Wpis o błędzie i status `blocked`."""
        self.store.append_log(task_id, f"Friday: błąd: {one_line(reason)}")
        return self.store.update_status(task_id, "blocked").status

    def _block_quietly(self, task_id: str, reason: str) -> None:
        """`_block` po nieoczekiwanym wyjątku; własny błąd tylko loguje, by nie przykryć tamtego."""
        try:
            self._block(task_id, reason)
        except Exception:
            logger.exception("Nie udało się zablokować zadania %s", task_id)
