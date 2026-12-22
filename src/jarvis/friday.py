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
DEFAULT_TIMEOUT = 3600.0  # sekundy na całą sesję Fridaya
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
TIMEOUT_TEXT = "Friday nie skończył w ciągu {seconds} s. Sesję przerwano."
NO_RESULT_TEXT = "Sesja Fridaya zakończyła się bez wyniku."
UNEXPECTED_TEXT = "Nieoczekiwany błąd runnera: {error}"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunResult:
    """Wynik pracy Fridaya nad zadaniem.

    `status` to nowy status zadania (`review` po sukcesie, `blocked` po błędzie),
    `outcome`: `ok`, `rate_limit`, `model_error` albo `timeout`.
    """

    task_id: str
    status: str
    outcome: str
    text: str
    session_id: str | None = None


def load_friday_prompt(private_dir: Path) -> str:
    """Prompt Fridaya z `private/prompts/friday.md` (lub domyślny) z dopisanymi zasadami."""
    path = private_dir / PROMPT_FILE
    text = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
    return f"{text or DEFAULT_PROMPT}\n\n{RULES}"


def build_friday_options(workdir: Path, prompt: str) -> ClaudeAgentOptions:
    """Opcje sesji: katalog roboczy, ustawienia projektu, narzędzia plikowe i bezpieczny Bash."""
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
    )


def task_prompt(task: Task) -> str:
    """Treść zadania przekazywana Fridayowi."""
    return (
        f"# Zadanie {task.id}: {task.title}\n\n"
        f"## Cel\n{task.goal or '(brak)'}\n\n"
        f"## Kryteria ukończenia\n{task.criteria or '(brak)'}\n\n"
        f"## Notatki\n{task.notes or '(brak)'}\n"
    )


def one_line(text: str, limit: int = LOG_SUMMARY_LIMIT) -> str:
    """Tekst w jednej linii (wpis logu), skrócony do `limit` znaków."""
    flat = " ".join(text.split()) or "(brak treści)"
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


class FridayRunner:
    """Uruchamia Fridaya dla zadania: `claim` → sesja SDK → wpis w logu i nowy status.

    `query_fn` domyślnie to `claude_agent_sdk.query` (w testach atrapa).
    """

    def __init__(
        self,
        store: TaskStore,
        usage: UsageLog,
        workdir: Path,
        private_dir: Path,
        query_fn: QueryFn = query,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self.store = store
        self.usage = usage
        self.workdir = workdir
        self.prompt = load_friday_prompt(private_dir)
        self.timeout = timeout
        self._query = query_fn

    async def run(self, task_id: str) -> RunResult:
        """Wykonaj zadanie. Brak zadania lub nie-`todo` → wyjątek z `TaskStore.claim`."""
        task = self.store.claim(task_id)
        self.store.append_log(task_id, f"Friday: start w {self.workdir}")
        turn = Turn(None)
        outcome = OUTCOME_FAILURE
        started = time.perf_counter()
        try:
            reply = await self._session(turn, task)
            outcome = reply.outcome
            return self._finish(task_id, reply)
        except Exception as error:
            self._block(task_id, UNEXPECTED_TEXT.format(error=error))
            raise
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000)
            self.usage.record(
                COMPONENT, duration_ms, outcome, session_id=turn.session_id, task_id=task_id
            )

    async def _session(self, turn: Turn, task: Task) -> Reply:
        """Sesja SDK z limitem czasu; błędy SDK, sieci i timeout dają odpowiedź z `outcome`."""
        options = build_friday_options(self.workdir, self.prompt)
        try:
            async with asyncio.timeout(self.timeout):
                async for item in self._query(prompt=task_prompt(task), options=options):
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
