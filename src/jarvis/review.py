"""Recenzent pracy Fridaya: sesja Agent SDK tylko do odczytu → werdykt; commit po akceptacji."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKError, query
from claude_agent_sdk.types import SystemPromptPreset

from jarvis.engine import OUTCOME_FAILURE, OUTCOME_MODEL_ERROR, OUTCOME_OK, QueryFn, Reply, Turn
from jarvis.tasks import Task
from jarvis.toolguard import ENV_PROMPT_RULE, ENV_RULES, RUFF_COMMANDS, reviewer_hooks
from jarvis.usage import UsageLog

COMPONENT = "reviewer"
PROMPT_FILE = Path("prompts") / "reviewer.md"
DEFAULT_PROMPT = (
    "Jesteś niezależnym recenzentem. Nie piszesz ani nie poprawiasz kodu. "
    "Oceniasz, czy niezacommitowane zmiany w repozytorium spełniają kryteria ukończenia zadania."
)
FORMAT_RULES = (
    "Sposób pracy:\n"
    "- Przejrzyj zmiany: `git status`, `git diff` i nowe, nieśledzone pliki.\n"
    "- Uruchom `uv run pytest` i `uv run ruff check .`.\n"
    "- Komendy uruchamiaj pojedynczo, bez potoków i przekierowań. Dozwolone są tylko: "
    "`uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `git status`, "
    "`git diff` i `git log`.\n"
    f"{ENV_PROMPT_RULE}\n"
    "- Sprawdź każde kryterium osobno.\n\n"
    "Pierwsza linia odpowiedzi musi brzmieć dokładnie `WERDYKT: APPROVED` albo "
    "`WERDYKT: CHANGES_REQUESTED`. Dalej po polsku: kryteria (OK/NIE z powodem) "
    "i konkretne punkty do poprawy. `APPROVED` tylko wtedy, gdy wszystkie kryteria są spełnione, "
    "a testy i lint przechodzą."
)
REVIEWER_TOOLS = ("Read", "Glob", "Grep", "Bash")
ALLOWED_TOOLS = (
    "Read",
    "Glob",
    "Grep",
    "Bash(uv run pytest:*)",
    *(f"Bash({command})" for command in RUFF_COMMANDS),
    "Bash(git status:*)",
    "Bash(git diff:*)",
    "Bash(git log:*)",
)
FORBIDDEN_TOOLS = ("Edit", "Write", "NotebookEdit", *ENV_RULES)

APPROVED = "APPROVED"
CHANGES_REQUESTED = "CHANGES_REQUESTED"
VERDICT_PATTERN = re.compile(r"^\W*WERDYKT\W*\s*(APPROVED|CHANGES_REQUESTED)\b", re.MULTILINE)

OUTCOME_TIMEOUT = "timeout"
TIMEOUT_TEXT = "Recenzent nie skończył przed upływem limitu czasu zadania."
NO_RESULT_TEXT = "Sesja recenzenta zakończyła się bez wyniku."
NO_CHANGES_TEXT = "brak zmian do commita"
CLEAN_TREE = "czyste"
TREE_HASH_CHARS = 16

logger = logging.getLogger(__name__)


class CommitError(Exception):
    """Nie udało się zrobić commita po akceptacji recenzenta."""


@dataclass(frozen=True)
class Verdict:
    """Wynik sesji recenzenta.

    `outcome` jak w silniku (`ok`, `rate_limit`, `model_error`, `timeout`); `approved` ma sens
    tylko przy `ok`. Odpowiedź bez rozpoznanego werdyktu liczy się jako `CHANGES_REQUESTED`.
    `resets_at` jak w `Reply`.
    """

    outcome: str
    approved: bool
    text: str
    session_id: str | None = None
    resets_at: int | None = None


CommitFn = Callable[[Path, str], str]

# Każdy `.gitignore` w repo; `icase`, bo na Windows `.GitIgnore` działa tak samo.
GITIGNORE_PATHSPEC = ":(top,glob,icase)**/.gitignore"
GITIGNORE_CHANGED_TEXT = (
    "plik .gitignore został zmieniony w trakcie zadania; bez commita, "
    "bo mogłyby do niego trafić pliki prywatne"
)


def load_reviewer_prompt(private_dir: Path) -> str:
    """Prompt recenzenta z `private/prompts/reviewer.md` (lub domyślny) z wymaganym formatem."""
    path = private_dir / PROMPT_FILE
    text = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    return f"{text or DEFAULT_PROMPT}\n\n{FORMAT_RULES}"


def build_reviewer_options(workdir: Path, prompt: str) -> ClaudeAgentOptions:
    """Opcje sesji recenzenta: odczyt plików, testy, lint i podgląd gita; bez edycji.

    Hook `reviewer_hooks` odrzuca każdą inną komendę Bash, także `--fix` i `--output`,
    oraz dostęp do `.env`.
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
        tools=list(REVIEWER_TOOLS),
        allowed_tools=list(ALLOWED_TOOLS),
        disallowed_tools=list(FORBIDDEN_TOOLS),
        permission_mode="dontAsk",
        hooks={"PreToolUse": reviewer_hooks(workdir)},
        strict_mcp_config=True,
    )


def review_prompt(task: Task, round_no: int) -> str:
    """Treść zadania dla recenzenta."""
    return (
        f"Oceń niezacommitowane zmiany dla zadania {task.id}: {task.title} (runda {round_no}).\n\n"
        f"## Cel\n{task.goal or '(brak)'}\n\n"
        f"## Kryteria ukończenia\n{task.criteria or '(brak)'}\n"
    )


def parse_verdict(text: str) -> bool:
    """`True` dla `WERDYKT: APPROVED`; brak werdyktu lub inny → `False`."""
    match = VERDICT_PATTERN.search(text)
    return match is not None and match.group(1) == APPROVED


def git_commit(workdir: Path, message: str) -> str:
    """`git add -A` i commit w `workdir`; zwraca skrót commita albo `NO_CHANGES_TEXT`.

    Pliki prywatne chroni `.gitignore` repozytorium, więc jego zmiana (także nowy plik w
    podkatalogu) → `CommitError` bez commita. Błąd gita → `CommitError`.
    """
    changed = run_git(
        workdir, "status", "--porcelain", "--untracked-files=all", "--", GITIGNORE_PATHSPEC
    )
    if changed.strip():
        raise CommitError(GITIGNORE_CHANGED_TEXT)
    if not run_git(workdir, "status", "--porcelain").strip():
        return NO_CHANGES_TEXT
    run_git(workdir, "add", "-A")
    run_git(workdir, "commit", "-m", message)
    return run_git(workdir, "rev-parse", "--short", "HEAD").strip()


def tree_state(workdir: Path) -> str:
    """Skrót niezacommitowanych zmian (ścieżki i treść plików) albo `CLEAN_TREE`.

    Ten sam skrót oznacza te same zmiany. Błąd gita lub odczytu pliku → `CommitError`.
    """
    options = ("--porcelain", "-z", "--no-renames", "--untracked-files=all")
    entries = [entry for entry in run_git(workdir, "status", *options).split("\0") if entry]
    if not entries:
        return CLEAN_TREE
    root = Path(run_git(workdir, "rev-parse", "--show-toplevel").strip())
    digest = hashlib.sha256()
    for name in sorted(entry[3:] for entry in entries):  # wpis: dwie litery stanu, spacja, ścieżka
        path = root / name
        try:
            content = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "-"
        except OSError as error:
            raise CommitError(f"nie można odczytać {name}: {error}") from error
        digest.update(f"{name}\0{content}\0".encode())
    return digest.hexdigest()[:TREE_HASH_CHARS]


def run_git(workdir: Path, *args: str) -> str:
    """Uruchom `git` w `workdir`; niezerowy kod → `CommitError` z komunikatem gita."""
    try:
        done = subprocess.run(
            ["git", *args], cwd=workdir, capture_output=True, text=True, encoding="utf-8"
        )
    except OSError as error:
        raise CommitError(f"nie można uruchomić git: {error}") from error
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()
        raise CommitError(f"git {args[0]}: {detail}")
    return done.stdout


class Reviewer:
    """Sesja recenzenta w katalogu roboczym Fridaya; `query_fn` w testach to atrapa."""

    def __init__(
        self, usage: UsageLog, workdir: Path, private_dir: Path, query_fn: QueryFn = query
    ) -> None:
        self.usage = usage
        self.workdir = workdir
        self.prompt = load_reviewer_prompt(private_dir)
        self._query = query_fn

    async def review(self, task: Task, round_no: int, deadline: float) -> Verdict:
        """Oceń zmiany; `deadline` to czas pętli zdarzeń, po którym sesja jest przerywana."""
        turn = Turn(None)
        outcome = OUTCOME_FAILURE
        started = time.perf_counter()
        try:
            reply = await self._session(turn, task, round_no, deadline)
            outcome = reply.outcome
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000)
            self.usage.record(
                COMPONENT, duration_ms, outcome, session_id=turn.session_id, task_id=task.id
            )
        approved = reply.outcome == OUTCOME_OK and parse_verdict(reply.text)
        return Verdict(reply.outcome, approved, reply.text, reply.session_id, reply.resets_at)

    async def _session(self, turn: Turn, task: Task, round_no: int, deadline: float) -> Reply:
        """Sesja SDK do `deadline`; błędy SDK, sieci i przekroczenie czasu dają `outcome`."""
        options = build_reviewer_options(self.workdir, self.prompt)
        prompt = review_prompt(task, round_no)
        try:
            async with asyncio.timeout_at(deadline):
                async for item in self._query(prompt=prompt, options=options):
                    turn.observe(item)
        except TimeoutError:
            return Reply(turn.session_id, TIMEOUT_TEXT, OUTCOME_TIMEOUT)
        except (ClaudeSDKError, OSError) as error:
            logger.warning("Błąd sesji recenzenta: %s: %s", type(error).__name__, error)
            turn.observe_error(error)
        try:
            return turn.reply()
        except RuntimeError:
            return Reply(turn.session_id, NO_RESULT_TEXT, OUTCOME_MODEL_ERROR)
