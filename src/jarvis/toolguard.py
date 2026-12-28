"""Hooki `PreToolUse` dla sesji Fridaya i recenzenta: odmowa przed regułami uprawnień SDK."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

from claude_agent_sdk.types import HookCallback, HookContext, HookInput, HookJSONOutput, HookMatcher

WRITE_TOOLS = ("Edit", "Write", "NotebookEdit")
PATH_KEYS = ("file_path", "notebook_path")

RUFF_COMMANDS = ("uv run ruff check .", "uv run ruff format --check .")
PYTEST_COMMAND = ("uv", "run", "pytest")
GIT_READ_COMMANDS = (("git", "status"), ("git", "diff"), ("git", "log"))
# Znaki powłoki, które łączą komendy, przekierowują wyjście albo rozwijają się w inne argumenty.
SHELL_CHARS = frozenset(";&|<>$`{}*?[]\n\r")
# `git` przyjmuje skróty długich opcji, więc odrzucany jest cały początek `--output`.
GIT_OUTPUT_PREFIX = "--ou"

OUTSIDE_TEXT = "Zapis poza katalogiem roboczym {workdir} jest zabroniony: {path}"
NO_PATH_TEXT = "Zapis bez ścieżki pliku jest zabroniony."
REVIEWER_BASH_TEXT = (
    "Recenzent może uruchomić tylko pojedynczą komendę: `uv run pytest`, "
    "`uv run ruff check .`, `uv run ruff format --check .`, `git status`, `git diff` "
    "albo `git log` (bez `--output`, potoków, przekierowań i znaków `*?[]{}$`)."
)


def is_inside(workdir: Path, path: str, cwd: str | None = None) -> bool:
    """Czy `path` po rozwinięciu `..` i dowiązań leży w `workdir`.

    Ścieżka względna liczy się od `cwd` sesji. `~` jest odrzucane, bo CLI może rozwinąć je do
    katalogu domowego.
    """
    if path.startswith("~"):
        return False
    try:
        target = (Path(cwd or workdir) / path).resolve()
        return target.is_relative_to(workdir.resolve())
    except (OSError, ValueError, RuntimeError):
        return False


def is_reviewer_command(command: str) -> bool:
    """Czy komenda Bash jest jedną z dozwolonych form tylko do odczytu."""
    command = command.strip()
    if SHELL_CHARS.intersection(command):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if " ".join(words) in RUFF_COMMANDS or tuple(words[:3]) == PYTEST_COMMAND:
        return True
    return tuple(words[:2]) in GIT_READ_COMMANDS and not any(
        word.startswith(GIT_OUTPUT_PREFIX) for word in words[2:]
    )


def deny(reason: str) -> HookJSONOutput:
    """Odpowiedź hooka odrzucająca wywołanie narzędzia; `reason` widzi model."""
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def write_guard(workdir: Path) -> HookCallback:
    """Hook odrzucający Edit i Write poza `workdir`."""

    async def hook(
        hook_input: HookInput, tool_use_id: str | None, context: HookContext
    ) -> HookJSONOutput:
        data: dict[str, Any] = dict(hook_input)
        if data["tool_name"] not in WRITE_TOOLS:
            return {}
        paths = [data["tool_input"][key] for key in PATH_KEYS if data["tool_input"].get(key)]
        if not paths:
            return deny(NO_PATH_TEXT)
        for path in paths:
            if not is_inside(workdir, path, data.get("cwd")):
                return deny(OUTSIDE_TEXT.format(workdir=workdir, path=path))
        return {}

    return hook


async def reviewer_bash_guard(
    hook_input: HookInput, tool_use_id: str | None, context: HookContext
) -> HookJSONOutput:
    """Hook przepuszczający w Bash tylko komendy z `is_reviewer_command`."""
    data: dict[str, Any] = dict(hook_input)
    if data["tool_name"] != "Bash" or is_reviewer_command(data["tool_input"].get("command", "")):
        return {}
    return deny(REVIEWER_BASH_TEXT)


def friday_hooks(workdir: Path) -> list[HookMatcher]:
    """Hooki `PreToolUse` Fridaya; błąd hooka też blokuje wywołanie (`on_failure`)."""
    matcher = "|".join(WRITE_TOOLS)
    return [HookMatcher(matcher=matcher, hooks=[write_guard(workdir)], on_failure="block")]


def reviewer_hooks() -> list[HookMatcher]:
    """Hooki `PreToolUse` recenzenta; błąd hooka też blokuje wywołanie (`on_failure`)."""
    return [HookMatcher(matcher="Bash", hooks=[reviewer_bash_guard], on_failure="block")]
