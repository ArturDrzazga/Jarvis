"""Hooki `PreToolUse` dla sesji Fridaya i recenzenta: odmowa przed regułami uprawnień SDK."""

from __future__ import annotations

import re
import shlex
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from claude_agent_sdk.types import HookCallback, HookContext, HookInput, HookJSONOutput, HookMatcher

WRITE_TOOLS = ("Edit", "Write", "NotebookEdit")
PATH_KEYS = ("file_path", "notebook_path")
ENV_TOOLS = ("Read", *WRITE_TOOLS, "Grep", "Glob", "Bash")

# Reguły `disallowed_tools`: druga warstwa obok hooka. `Read` obejmuje też Grep i Glob (także
# szukanie w całym katalogu), `Edit` także Write. `!` wyjmuje plik z reguł podanych wcześniej.
ENV_RULES = (
    "Read(.env)",
    "Read(.env.*)",
    "Read(!.env.example)",
    "Edit(.env)",
    "Edit(.env.*)",
    "Edit(!.env.example)",
    "Bash(* .env)",
    "Bash(* .env *)",
)
ENV_PROMPT_RULE = (
    "- Nie czytasz, nie przeszukujesz i nie zmieniasz `.env` ani plików `.env.*`, także przez "
    "Bash, testy i skrypty. Wolno czytać tylko `.env.example`."
)
ENV_EXAMPLE = ".env.example"
# Nazwy, na których sprawdzane są wzorce z `*`, `?` i `[]`.
ENV_SAMPLES = (".env", ".env.local", ".env.production", ".env.development", ".env.test")
# `.env` jako początek nazwy pliku (także sklejony z krótką opcją: `-f.env`), ale nie
# `process.env`, `.envrc` ani samo `.env.example`.
ENV_MENTION = re.compile(
    r"(?:(?<!\w)|(?<=\s-\w))\.env(?!\w)(?!\.example(?![\w.*?\[{-]))", re.IGNORECASE
)
BRACES = re.compile(r"\{([^{}]*)\}")
TREE_COMMANDS = ("grep", "egrep", "fgrep", "diff")
# Długie opcje można skracać, więc sprawdzany jest ich początek; `-d` to `grep -d recurse`.
RECURSIVE_OPTION = re.compile(r"-[a-zA-Z]*[rRd]|--(?:rec|deref|di)")
# `git diff --no-index` oraz `git grep` poza plikami śledzonymi przez gita.
GIT_UNTRACKED_OPTIONS = ("--no-i", "--no-ex", "--unt")

RUFF_COMMANDS = ("uv run ruff check .", "uv run ruff format --check .")
PYTEST_COMMAND = ("uv", "run", "pytest")
GIT_READ_COMMANDS = (("git", "status"), ("git", "diff"), ("git", "log"))
# Znaki powłoki, które łączą komendy, przekierowują wyjście albo rozwijają się w inne argumenty.
SHELL_CHARS = frozenset(";&|<>$`{}*?[]\n\r")
# `git` przyjmuje skróty długich opcji, więc odrzucany jest cały początek `--output`.
GIT_OUTPUT_PREFIX = "--ou"

OUTSIDE_TEXT = "Zapis poza katalogiem roboczym {workdir} jest zabroniony: {path}"
ENV_TEXT = (
    "Dostęp do `.env` i `.env.*` jest zabroniony (wolno czytać `.env.example`). Szukaj "
    "narzędziem Grep z węższym `glob`, np. `*.py`; w Bash bez `rg`, `grep -r` i `--no-index`."
)
NO_PATH_TEXT = "Zapis bez ścieżki pliku jest zabroniony."
REVIEWER_BASH_TEXT = (
    "Recenzent może uruchomić tylko pojedynczą komendę: `uv run pytest`, "
    "`uv run ruff check .`, `uv run ruff format --check .`, `git status`, `git diff` "
    "albo `git log` (bez `--output`, potoków, przekierowań i znaków `*?[]{}$`)."
)


def is_env_name(name: str) -> bool:
    """Czy nazwa pliku to `.env` albo `.env.*` (poza `.env.example`).

    Windows ignoruje wielkość liter, końcowe kropki i spacje, a po `:` podaje strumień pliku.
    """
    name = name.split(":")[0].rstrip(". ").casefold()
    return name == ".env" or (name.startswith(".env.") and name != ENV_EXAMPLE)


def is_env_path(path: str, cwd: str | Path) -> bool:
    """Czy `path` wskazuje chroniony plik `.env`, wprost albo przez dowiązanie."""
    if is_env_name(re.split(r"[\\/]", path)[-1]):
        return True
    try:
        return is_env_name((Path(cwd) / path).resolve().name)
    except (OSError, ValueError, RuntimeError):
        return True


def expand_braces(text: str) -> list[str]:
    """Rozwiń `{a,b}` we wzorcu na osobne wzorce."""
    found = BRACES.search(text)
    if found is None:
        return [text]
    head, tail = text[: found.start()], text[found.end() :]
    return [
        item for option in found[1].split(",") for item in expand_braces(f"{head}{option}{tail}")
    ]


def is_env_glob(pattern: str) -> bool:
    """Czy ostatni człon wzorca nazw pasuje do chronionego pliku `.env`."""
    # `\` bywa separatorem albo cytowaniem znaku (`.e\nv`), a `[^x]` znaczy tyle co `[!x]`.
    variants = (pattern.replace("[^", "[!"), pattern.replace("[^", "[!").replace("\\", ""))
    names = [
        re.split(r"[\\/]", item)[-1].casefold()
        for variant in variants
        for item in expand_braces(variant)
    ]
    return any(
        is_env_name(name) or any(fnmatchcase(sample, name) for sample in ENV_SAMPLES)
        for name in names
    )


def grep_reads_env(glob: str) -> bool:
    """Czy `glob` Grepa obejmuje `.env`; taki wzorzec wygrywa w ripgrep z `.gitignore`."""
    # Spacja i przecinek poza klamrami rozdzielają wzorce; `!` na początku to wykluczenie.
    patterns = re.split(r"[\s,]+(?![^{]*\})", glob)
    return any(is_env_glob(item) for item in patterns if item and not item.startswith("!"))


def bash_reads_env(command: str) -> bool:
    """Czy komenda Bash odwołuje się do `.env` albo czyta całe katalogi razem z nim.

    To analiza tekstu, nie powłoki: kod uruchomiony przez `pytest` nadal może czytać pliki.
    """
    unquoted = re.sub(r"[\"'\\]", "", command)
    if any(
        ENV_MENTION.search(item) for text in (command, unquoted) for item in expand_braces(text)
    ):
        return True
    words = re.split(r"[\s;&|<>()=]+", unquoted)
    # Powłoka dopasowuje pliki z kropką tylko do wzorca, który sam zaczyna się od kropki.
    if any(re.split(r"/", word)[-1].startswith(".") and is_env_glob(word) for word in words):
        return True
    if "rg" in words or (
        "git" in words and any(w.startswith(GIT_UNTRACKED_OPTIONS) for w in words)
    ):
        return True
    # `git diff` i `git grep` bez opcji powyżej czytają tylko pliki śledzone.
    commands = {
        word for before, word in zip(["", *words[:-1]], words, strict=True) if before != "git"
    }
    return bool(commands.intersection(TREE_COMMANDS)) and any(
        RECURSIVE_OPTION.match(word) for word in words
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


def touches_env(tool: str, tool_input: dict[str, Any], cwd: str | Path) -> bool:
    """Czy wywołanie narzędzia sięga do `.env` lub `.env.*` (poza `.env.example`)."""
    if tool == "Bash":
        return bash_reads_env(tool_input.get("command", ""))
    paths = [tool_input[key] for key in (*PATH_KEYS, "path") if tool_input.get(key)]
    if any(is_env_path(path, cwd) for path in paths):
        return True
    if tool == "Grep":
        return grep_reads_env(tool_input.get("glob") or "")
    # Glob podaje same nazwy, więc szerokie wzorce (`**/*`) są dozwolone.
    return tool == "Glob" and any(
        ENV_MENTION.search(item) for item in expand_braces(tool_input.get("pattern", ""))
    )


def env_guard(workdir: Path) -> HookCallback:
    """Hook odrzucający odczyt i zmianę `.env` każdym narzędziem z `ENV_TOOLS`."""

    async def hook(
        hook_input: HookInput, tool_use_id: str | None, context: HookContext
    ) -> HookJSONOutput:
        data: dict[str, Any] = dict(hook_input)
        if touches_env(data["tool_name"], data["tool_input"], data.get("cwd") or workdir):
            return deny(ENV_TEXT)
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


def env_matcher(workdir: Path) -> HookMatcher:
    """Wspólny dla obu agentów hook chroniący `.env`."""
    return HookMatcher(matcher="|".join(ENV_TOOLS), hooks=[env_guard(workdir)], on_failure="block")


def friday_hooks(workdir: Path) -> list[HookMatcher]:
    """Hooki `PreToolUse` Fridaya; błąd hooka też blokuje wywołanie (`on_failure`)."""
    matcher = "|".join(WRITE_TOOLS)
    return [
        env_matcher(workdir),
        HookMatcher(matcher=matcher, hooks=[write_guard(workdir)], on_failure="block"),
    ]


def reviewer_hooks(workdir: Path) -> list[HookMatcher]:
    """Hooki `PreToolUse` recenzenta; błąd hooka też blokuje wywołanie (`on_failure`)."""
    return [
        env_matcher(workdir),
        HookMatcher(matcher="Bash", hooks=[reviewer_bash_guard], on_failure="block"),
    ]
