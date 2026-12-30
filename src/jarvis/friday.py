"""Runner Fridaya: zadanie z vaulta → sesja Agent SDK w katalogu roboczym → wynik w logu zadania."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKError, query
from claude_agent_sdk.types import SystemPromptPreset

from jarvis.engine import (
    OUTCOME_FAILURE,
    OUTCOME_MODEL_ERROR,
    OUTCOME_OK,
    OUTCOME_RATE_LIMIT,
    QueryFn,
    Reply,
    Turn,
)
from jarvis.review import (
    CLEAN_TREE,
    CommitError,
    CommitFn,
    Reviewer,
    git_commit,
    run_git,
    tree_state,
)
from jarvis.tasks import Task, TaskClaimError, TaskStore
from jarvis.tasks.store import CHANGED_TEXT as TASK_CHANGED_TEXT
from jarvis.tasks.store import NOT_TODO_TEXT
from jarvis.toolguard import ENV_PROMPT_RULE, ENV_RULES, friday_hooks
from jarvis.usage import UsageLog

COMPONENT = "friday"
PROMPT_FILE = Path("prompts") / "friday.md"
DEFAULT_PROMPT = "Jesteś Friday, agent programistyczny. Realizujesz jedno zadanie z vaulta Jarvisa."
DEFAULT_BRANCH = "main"
RULES_TEMPLATE = (
    "Zasady, których nie wolno złamać:\n"
    "- Pracujesz w bieżącym repozytorium na gałęzi `{branch}`; nie tworzysz innych gałęzi.\n"
    "- Nie commitujesz, nie robisz `git push` ani operacji przepisujących historię "
    "(`reset --hard`, `rebase`, `commit --amend`).\n"
    f"{ENV_PROMPT_RULE}\n"
    "- Na końcu napisz krótkie podsumowanie zmian po polsku."
)
RULES = RULES_TEMPLATE.format(branch=DEFAULT_BRANCH)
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
    "Bash(uv run git:*)",
    "Bash(uv add:*)",
    "Bash(uv remove:*)",
    "Bash(uv pip:*)",
    *ENV_RULES,
)

OUTCOME_TIMEOUT = "timeout"
OUTCOME_REJECTED = "changes_requested"
OUTCOME_COMMIT_ERROR = "commit_error"
TIMEOUT_TEXT = "Friday nie skończył w ciągu {seconds} s. Sesję przerwano."
REJECTED_TEXT = "recenzent odrzucił zmiany {rounds} razy"
NO_RESULT_TEXT = "Sesja Fridaya zakończyła się bez wyniku."
INTERRUPTED_ENTRY = "Friday: przerwane: zatrzymano usługę lub anulowano zadanie"
UNEXPECTED_TEXT = "Nieoczekiwany błąd runnera: {error}"
LIMIT_MARK = "Friday: wstrzymano, powód: limit"
LIMIT_ENTRY = (
    LIMIT_MARK + "; sesja: {session}; odnowienie: {resets}; zmiany: {tree}; "
    "praca zostanie wznowiona automatycznie albo przez `jarvis run`"
)
NO_SESSION = "-"
UNKNOWN = "nieznane"  # czas odnowienia limitu albo stan zmian w repozytorium
RESET_FORMAT = "%Y-%m-%d %H:%M"
RESUME_ENTRY = "Friday: wznowienie po limicie (sesja: {session})"
LOG_ENTRY = re.compile(r"- \d{4}-\d{2}-\d{2} \d{2}:\d{2} — (.*)")
# Druga część jest opcjonalna: starsze wpisy mają tylko sesję.
LIMIT_DETAILS = re.compile(
    re.escape(LIMIT_MARK) + r"; sesja: (\S+);(?: odnowienie: ([^;]+); zmiany: ([^;]+);)?"
)

BUSY_TEXT = "Friday pracuje już nad {task_id}. Poczekaj, aż skończy."
NOT_READY_TEXT = "Nie można sprawdzić repozytorium {workdir}: {error}"
WRONG_BRANCH_TEXT = (
    "Repozytorium {workdir} jest na gałęzi {current}, a Friday pracuje na {branch} "
    "(FRIDAY_BRANCH). Przełącz gałąź i spróbuj ponownie."
)
DETACHED_HEAD = "(brak, odłączony HEAD)"
DIRTY_TEXT = (
    "Repozytorium {workdir} ma niezacommitowane zmiany. Zacommituj je albo odłóż "
    "(`git stash -u`) i spróbuj ponownie."
)
CHANGED_TEXT = (
    "Repozytorium {workdir} ma inne zmiany niż w chwili, gdy limit wstrzymał zadanie. "
    "Przywróć tamten stan albo zacommituj lub odłóż zmiany i spróbuj ponownie."
)

logger = logging.getLogger(__name__)


class RunRefusedError(Exception):
    """Friday nie może teraz zacząć zadania; komunikat dla użytkownika (po polsku)."""


@dataclass(frozen=True)
class LimitPause:
    """Wstrzymanie zadania przez limit, odczytane z jego logu.

    `session` to sesja Fridaya do wznowienia, `resets_at` czas odnowienia limitu (lokalny),
    a `tree` stan zmian w repozytorium z tamtej chwili (`tree_state`). `None`: nieznane.
    """

    session: str | None
    resets_at: datetime | None = None
    tree: str | None = None


CheckFn = Callable[[Path, str, LimitPause | None], None]


def check_workdir(workdir: Path, branch: str, pause: LimitPause | None) -> None:
    """Sprawdź gałąź i czyste drzewo robocze; inaczej `RunRefusedError`.

    Przy wznowieniu po limicie (`pause`) w drzewie może leżeć niedokończona praca Fridaya, ale
    tylko dokładnie taka, jaką zostawił. Cudze zmiany trafiłyby do jego commita.
    """
    try:
        current = run_git(workdir, "branch", "--show-current").strip()
        tree = tree_state(workdir)
    except CommitError as error:
        raise RunRefusedError(NOT_READY_TEXT.format(workdir=workdir, error=error)) from error
    if current != branch:
        raise RunRefusedError(
            WRONG_BRANCH_TEXT.format(
                workdir=workdir, current=current or DETACHED_HEAD, branch=branch
            )
        )
    if tree == CLEAN_TREE or (pause is not None and tree == pause.tree):
        return
    text = DIRTY_TEXT if pause is None else CHANGED_TEXT
    raise RunRefusedError(text.format(workdir=workdir))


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


def load_friday_prompt(private_dir: Path, branch: str = DEFAULT_BRANCH) -> str:
    """Prompt Fridaya z `private/prompts/friday.md` (lub domyślny) z dopisanymi zasadami."""
    path = private_dir / PROMPT_FILE
    text = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    return f"{text or DEFAULT_PROMPT}\n\n{RULES_TEMPLATE.format(branch=branch)}"


def build_friday_options(
    workdir: Path, prompt: str, resume: str | None = None
) -> ClaudeAgentOptions:
    """Opcje sesji: katalog roboczy, narzędzia plikowe i bezpieczny Bash.

    Bez ustawień z dysku (`setting_sources=[]`): uprawnienia z `.claude/settings*.json` repo nie
    poszerzają `ALLOWED_TOOLS`, a `CLAUDE.md` nie miesza przebiegu `/nastepne` z runnerem.

    Hook `friday_hooks` odrzuca Edit i Write poza `workdir` oraz dostęp do `.env`.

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
        setting_sources=[],
        tools=list(FRIDAY_TOOLS),
        allowed_tools=list(ALLOWED_TOOLS),
        disallowed_tools=list(FORBIDDEN_TOOLS),
        permission_mode="dontAsk",
        hooks={"PreToolUse": friday_hooks(workdir)},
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


def resume_prompt(task: Task) -> str:
    """Prośba o dokończenie zadania przerwanego przez limit."""
    return (
        "Limit wywołań przerwał pracę nad zadaniem. Kontynuuj od miejsca przerwania, "
        f"nie commituj.\n\n{task_prompt(task)}"
    )


def limit_pause(task: Task) -> LimitPause | None:
    """Szczegóły wstrzymania przez limit; `None`, gdy zadanie nie czeka na wznowienie.

    Rozstrzyga ostatni wpis logu inny niż zmiana statusu: musi to być znacznik limitu.
    """
    if task.status != "blocked":
        return None
    for line in reversed(task.log.splitlines()):
        entry = LOG_ENTRY.fullmatch(line.strip())
        if entry is None or entry.group(1).startswith("status: "):
            continue
        found = LIMIT_DETAILS.match(entry.group(1))
        if found is None:
            return None
        session, resets, tree = found.groups()
        return LimitPause(
            None if session == NO_SESSION else session,
            _reset_time(resets),
            None if tree == UNKNOWN else tree,
        )
    return None


def _reset_time(text: str | None) -> datetime | None:
    """Czas odnowienia z wpisu logu; nieznany albo zepsuty ręczną edycją → `None`."""
    try:
        return datetime.strptime(text or "", RESET_FORMAT)
    except ValueError:
        return None


def one_line(text: str, limit: int = LOG_SUMMARY_LIMIT) -> str:
    """Tekst w jednej linii (wpis logu), skrócony do `limit` znaków."""
    flat = " ".join(text.split()) or "(brak treści)"
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


class FridayRunner:
    """Uruchamia Fridaya dla zadania: `claim` → sesja SDK → recenzja i poprawki → commit.

    Bez `reviewer` praca kończy się statusem `review`. Z recenzentem: `APPROVED` → commit
    (`commit_fn`) i `done`; `CHANGES_REQUESTED` → poprawka Fridaya, maks. `MAX_REVIEW_ROUNDS`
    rund, potem `blocked`. Limit → `blocked` ze znacznikiem w logu; ponowne `run` wznawia
    sesję Fridaya. `timeout` obejmuje całą pracę. `query_fn` w testach to atrapa.

    Naraz działa jedno zadanie. Przed `claim` `check_fn` sprawdza repo i gałąź `branch`.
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
        branch: str = DEFAULT_BRANCH,
        check_fn: CheckFn = check_workdir,
    ) -> None:
        self.store = store
        self.usage = usage
        self.workdir = workdir
        self.prompt = load_friday_prompt(private_dir, branch)
        self.branch = branch
        self.timeout = timeout
        self.reviewer = reviewer
        self._query = query_fn
        self._commit_fn = commit_fn
        self._check_fn = check_fn
        self._current: str | None = None  # id zadania w toku

    def check(self, task_id: str, repo: bool = True) -> None:
        """Sprawdź, czy zadanie można uruchomić; niczego nie zmienia.

        Wyjątki jak w `run`. `repo=False` pomija gałąź i czystość drzewa (zadanie do kolejki).
        """
        task = self.store.get(task_id)
        pause = limit_pause(task)
        if task.status != "todo" and pause is None:
            raise TaskClaimError(NOT_TODO_TEXT.format(task_id=task_id, status=task.status))
        if repo:
            self._check_fn(self.workdir, self.branch, pause)

    def check_repo(self) -> None:
        """Sprawdź gałąź i czystość drzewa dla nowego zadania; inaczej `RunRefusedError`."""
        self._check_fn(self.workdir, self.branch, None)

    async def run(self, task_id: str) -> RunResult:
        """Wykonaj zadanie `todo` albo wznów zadanie wstrzymane przez limit.

        Brak zadania lub inny status → wyjątek z `TaskStore`. Inne zadanie w toku, zła gałąź
        lub brudne drzewo → `RunRefusedError`, a zadanie zostaje bez zmian.
        """
        return await self._exclusive(task_id)

    async def resume(self, task_id: str, pause: LimitPause) -> RunResult:
        """Wznów zadanie tylko wtedy, gdy nadal wstrzymuje je `pause`; poza tym jak `run`.

        Zadanie zmienione w międzyczasie (np. odblokowane) → `TaskClaimError`, bez zmian.
        """
        return await self._exclusive(task_id, pause)

    async def _exclusive(self, task_id: str, expected: LimitPause | None = None) -> RunResult:
        """Pilnuje, żeby naraz trwało jedno zadanie."""
        if self._current is not None:
            raise RunRefusedError(BUSY_TEXT.format(task_id=self._current))
        self._current = task_id
        try:
            return await self._run(task_id, expected)
        finally:
            self._current = None

    async def _run(self, task_id: str, expected: LimitPause | None) -> RunResult:
        """Warunki startu, `claim` i cała praca nad zadaniem."""
        pause = limit_pause(self.store.get(task_id))
        if expected is not None and pause != expected:
            raise TaskClaimError(TASK_CHANGED_TEXT.format(task_id=task_id))
        self._check_fn(self.workdir, self.branch, pause)
        task = self.store.claim(
            task_id,
            resume_blocked=pause is not None,
            unchanged=lambda current: limit_pause(current) == pause,
        )
        session = pause.session if pause else None
        try:
            if pause:
                self.store.append_log(task_id, RESUME_ENTRY.format(session=session or NO_SESSION))
            self.store.append_log(task_id, f"Friday: start w {self.workdir}")
            prompt = resume_prompt(task) if pause else task_prompt(task)
            deadline = asyncio.get_running_loop().time() + self.timeout
            reply = await self._work(task_id, prompt, session, deadline)
            result = self._finish(task_id, reply)
            if result.status != "review" or self.reviewer is None:
                return result
            return await self._review_loop(task, self.reviewer, reply, deadline)
        except (KeyboardInterrupt, asyncio.CancelledError):
            self._block_interrupted(task_id)
            raise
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
                resets_at = verdict.resets_at
                return self._stop(
                    task.id, reason, verdict.outcome, verdict.text, reply, round_no, resets_at
                )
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
                resets_at = reply.resets_at
                return self._stop(
                    task.id, reason, reply.outcome, reply.text, reply, round_no, resets_at
                )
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
        self,
        task_id: str,
        reason: str,
        outcome: str,
        text: str,
        reply: Reply,
        rounds: int,
        resets_at: int | None = None,
    ) -> RunResult:
        """Zablokuj zadanie w trakcie recenzji i zwróć wynik."""
        status = self._block(task_id, reason, outcome, reply.session_id, resets_at)
        return RunResult(task_id, status, outcome, text, reply.session_id, rounds)

    def _finish(self, task_id: str, reply: Reply) -> RunResult:
        """Zapisz wynik w logu; sukces → `review`, błąd → `blocked`."""
        if reply.outcome == OUTCOME_OK:
            self.store.append_log(task_id, f"Friday: {one_line(reply.text)}")
            status = self.store.update_status(task_id, "review").status
        else:
            reason = f"{reply.outcome} — {reply.text}"
            status = self._block(task_id, reason, reply.outcome, reply.session_id, reply.resets_at)
        return RunResult(task_id, status, reply.outcome, reply.text, reply.session_id)

    def _block(
        self,
        task_id: str,
        reason: str,
        outcome: str = "",
        session_id: str | None = None,
        resets_at: int | None = None,
    ) -> str:
        """Wpis o błędzie i status `blocked`; przy limicie także znacznik z danymi do wznowienia."""
        self.store.append_log(task_id, f"Friday: błąd: {one_line(reason)}")
        if outcome == OUTCOME_RATE_LIMIT:
            self.store.append_log(task_id, self._limit_entry(session_id, resets_at))
        return self.store.update_status(task_id, "blocked").status

    def _limit_entry(self, session_id: str | None, resets_at: int | None) -> str:
        """Znacznik limitu: sesja, czas odnowienia i stan niedokończonych zmian."""
        resets = UNKNOWN
        if resets_at is not None:
            resets = datetime.fromtimestamp(resets_at).strftime(RESET_FORMAT)
        try:
            tree = tree_state(self.workdir)
        except CommitError as error:
            logger.warning("Nie zapamiętano stanu repozytorium przy limicie: %s", error)
            tree = UNKNOWN
        return LIMIT_ENTRY.format(session=session_id or NO_SESSION, resets=resets, tree=tree)

    def _block_interrupted(self, task_id: str) -> None:
        """Zablokuj przerwane zadanie; już zakończone zostaje bez zmian, a własny błąd w logu."""
        try:
            self.store.block_unfinished(task_id, INTERRUPTED_ENTRY)
        except Exception:
            logger.exception("Nie udało się zablokować przerwanego zadania %s", task_id)

    def _block_quietly(self, task_id: str, reason: str) -> None:
        """`_block` po nieoczekiwanym wyjątku; własny błąd tylko loguje, by nie przykryć tamtego."""
        try:
            self._block(task_id, reason)
        except Exception:
            logger.exception("Nie udało się zablokować zadania %s", task_id)
