"""Testy hooków uprawnień: recenzent tylko do odczytu, Friday tylko w katalogu roboczym."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import ClaudeAgentOptions

from jarvis.friday import build_friday_options, load_friday_prompt
from jarvis.review import build_reviewer_options, load_reviewer_prompt
from jarvis.toolguard import ENV_PROMPT_RULE, ENV_RULES


def decide(options: ClaudeAgentOptions, tool: str, cwd: Path, **tool_input: Any) -> str | None:
    """Decyzja hooków z opcji sesji dla wywołania narzędzia (`None` = brak sprzeciwu)."""
    assert options.hooks is not None
    for matcher in options.hooks["PreToolUse"]:
        assert matcher.on_failure == "block"
        if tool not in (matcher.matcher or "").split("|"):
            continue
        for hook in matcher.hooks:
            data: Any = {
                "hook_event_name": "PreToolUse",
                "tool_name": tool,
                "tool_input": tool_input,
                "cwd": str(cwd),
            }
            output: Any = asyncio.run(hook(data, "t-1", {"signal": None}))
            if output:
                specific = output["hookSpecificOutput"]
                assert specific["hookEventName"] == "PreToolUse"
                assert specific["permissionDecisionReason"]
                return specific["permissionDecision"]
    return None


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    (path / "src").mkdir(parents=True)
    return path


# --- recenzent ---


@pytest.mark.parametrize(
    "command",
    [
        "uv run ruff check .",
        "uv run ruff format --check .",
        "uv run pytest",
        "uv run pytest tests/test_a.py -q",
        "git status --porcelain",
        "git diff",
        "git diff HEAD -- src/a.py",
        "git log --oneline -5",
    ],
)
def test_reviewer_may_run_read_only_commands(workdir: Path, command: str) -> None:
    options = build_reviewer_options(workdir, "prompt")
    assert decide(options, "Bash", workdir, command=command) is None


@pytest.mark.parametrize(
    "command",
    [
        "uv run ruff check . --fix",
        "uv run ruff check --fix .",
        "uv run ruff check . --unsafe-fixes --fix",
        "uv run ruff format .",
        "uv run ruff clean",
        "git diff --output=a.py",
        "git diff --output a.py",
        "git diff --outpu=a.py",
        "git diff '--output=a.py'",
        "git diff --out\\put=a.py",
        "git diff HEAD --output=a.py -- src",
        "git log -p --output=a.py",
        "git diff --{output,x}=a.py",
        "git diff $OPCJE",
        "git diff *",
        "git diff > a.py",
        "git diff | tee a.py",
        "git diff && rm a.py",
        "git status; rm a.py",
        "git status\nrm a.py",
        "git -c core.pager=x diff",
        "git commit -m x",
        "rm a.py",
        "git diff 'niedomknięty",
        "",
    ],
)
def test_reviewer_other_commands_are_denied(workdir: Path, command: str) -> None:
    options = build_reviewer_options(workdir, "prompt")
    assert decide(options, "Bash", workdir, command=command) == "deny"


def test_reviewer_ruff_rules_are_exact(workdir: Path) -> None:
    allowed = build_reviewer_options(workdir, "prompt").allowed_tools
    assert [rule for rule in allowed if "ruff" in rule] == [
        "Bash(uv run ruff check .)",
        "Bash(uv run ruff format --check .)",
    ]


# --- Friday ---


@pytest.mark.parametrize("tool", ["Edit", "Write"])
def test_friday_may_write_inside_workdir(workdir: Path, tool: str) -> None:
    options = build_friday_options(workdir, "prompt")
    for path in (str(workdir / "src" / "nowy" / "a.py"), "src/a.py", "src/../a.py"):
        assert decide(options, tool, workdir, file_path=path) is None, path


@pytest.mark.parametrize("tool", ["Edit", "Write"])
def test_friday_write_outside_workdir_is_denied(workdir: Path, tool: str) -> None:
    options = build_friday_options(workdir, "prompt")
    outside = (
        str(workdir.parent / "a.py"),
        str(workdir.parent / "repo-kopia" / "a.py"),  # wspólny początek nazwy
        str(workdir / ".." / "a.py"),
        "../a.py",
        "~/a.py",
    )
    for path in outside:
        assert decide(options, tool, workdir, file_path=path) == "deny", path


def test_friday_write_without_path_is_denied(workdir: Path) -> None:
    assert decide(build_friday_options(workdir, "prompt"), "Write", workdir, content="x") == "deny"


def test_friday_relative_path_counts_from_session_cwd(workdir: Path) -> None:
    options = build_friday_options(workdir, "prompt")
    assert decide(options, "Write", workdir / "src", file_path="../a.py") is None
    assert decide(options, "Write", workdir.parent, file_path="a.py") == "deny"


def test_friday_write_through_link_is_denied(workdir: Path) -> None:
    outside = workdir.parent / "poza"
    outside.mkdir()
    link = workdir / "link"
    if os.name == "nt":  # złącze katalogów nie wymaga uprawnień administratora
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)], check=True, capture_output=True
        )
    else:
        link.symlink_to(outside, target_is_directory=True)
    options = build_friday_options(workdir, "prompt")
    assert decide(options, "Write", workdir, file_path=str(link / "a.py")) == "deny"


# --- .env niedostępny dla obu agentów ---

BUILDERS = [build_friday_options, build_reviewer_options]
ENV_NAMES = [".env", ".env.local", ".env.example.local", ".ENV", ".env.", ".env::$DATA"]


@pytest.mark.parametrize("build", BUILDERS)
@pytest.mark.parametrize("tool", ["Read", "Edit", "Write"])
@pytest.mark.parametrize("name", ENV_NAMES)
def test_env_file_is_denied(workdir: Path, build: Any, tool: str, name: str) -> None:
    options = build(workdir, "prompt")
    for path in (name, f"src/../{name}", str(workdir / name), str(workdir / "src" / name)):
        assert decide(options, tool, workdir, file_path=path) == "deny", path


@pytest.mark.parametrize("build", BUILDERS)
@pytest.mark.parametrize(
    "tool_input",
    [
        {"path": ".env"},
        {"path": "src/.env.local"},
        {"glob": ".env"},
        {"glob": "**/.env*"},
        {"glob": ".*"},
        {"glob": "*"},
        {"glob": "*.py .en?"},
        {"glob": "*.py,.env"},
        {"glob": "{.env,*.py}"},
        {"glob": "*.{py,local}"},
        {"glob": ".[e]nv"},
        {"glob": ".[^x]nv"},
        {"glob": ".e\\nv"},
        {"glob": "*.production"},
    ],
)
def test_env_grep_is_denied(workdir: Path, build: Any, tool_input: dict[str, str]) -> None:
    options = build(workdir, "prompt")
    assert decide(options, "Grep", workdir, pattern="TOKEN", **tool_input) == "deny"


@pytest.mark.parametrize("build", BUILDERS)
def test_env_glob_is_denied(workdir: Path, build: Any) -> None:
    options = build(workdir, "prompt")
    for pattern in (".env", "**/.env*", "{.env,a.py}", ".env.local"):
        assert decide(options, "Glob", workdir, pattern=pattern) == "deny", pattern


@pytest.mark.parametrize("build", BUILDERS)
@pytest.mark.parametrize(
    "command",
    [
        "cat .env",
        "cat ./.env",
        "cat .ENV",
        "cat .env.local",
        "cat .env.example .env",
        "cat '.env'",
        'cat .e"n"v',
        "cat .e\\nv",
        'cat "C:\\repo\\.env"',
        "cat .e*",
        "cat .??*",
        "cat src/.[e]nv",
        "cat .{env,x}",
        "cat .env*",
        "cat <.env",
        "grep '' -f.env",
        "grep -r TOKEN .",
        "grep -inR TOKEN .",
        "grep -d recurse TOKEN .",
        "grep --recurs TOKEN .",
        "diff -rN . src",
        "git grep --untracked --no-exclude-standard TOKEN",
        "rg -uu TOKEN",
        "git diff --no-index src .",
        "uv run pytest .env",
        "uv run ruff check --config=.env .",
        "echo A=1 >> .env",
    ],
)
def test_env_bash_is_denied(workdir: Path, build: Any, command: str) -> None:
    assert decide(build(workdir, "prompt"), "Bash", workdir, command=command) == "deny"


@pytest.mark.parametrize("build", BUILDERS)
def test_env_example_and_ordinary_calls_are_allowed(workdir: Path, build: Any) -> None:
    options = build(workdir, "prompt")
    calls: list[tuple[str, dict[str, str]]] = [
        ("Read", {"file_path": ".env.example"}),
        ("Read", {"file_path": str(workdir / "src" / "env.py")}),
        ("Read", {"file_path": ".envrc"}),
        ("Grep", {"pattern": "TOKEN", "path": ".env.example"}),
        ("Grep", {"pattern": "TOKEN", "glob": ".env.example"}),
        ("Grep", {"pattern": r"\.env"}),
        ("Grep", {"pattern": "x", "path": "src", "glob": "*.{py,md}"}),
        ("Grep", {"pattern": "x", "glob": "!.env"}),
        ("Glob", {"pattern": "**/*"}),
        ("Glob", {"pattern": ".env.example"}),
        ("Bash", {"command": "git diff -- .env.example"}),
        ("Bash", {"command": "git diff HEAD -- src/a.py"}),
        ("Bash", {"command": "uv run pytest -k environ -rs"}),
    ]
    for tool, tool_input in calls:
        assert decide(options, tool, workdir, **tool_input) is None, (tool, tool_input)


def test_friday_may_use_env_example(workdir: Path) -> None:
    options = build_friday_options(workdir, "prompt")
    for tool in ("Edit", "Write"):
        assert decide(options, tool, workdir, file_path=".env.example") is None
    for command in (
        "cat .env.example",
        "ls *",
        "grep TOKEN src/a.py",
        "echo process.env",
        "git diff --dirstat -R",
    ):
        assert decide(options, "Bash", workdir, command=command) is None, command


def test_env_through_link_is_denied(workdir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Dowiązanie do pliku wymaga na Windows uprawnień, więc udaje je `resolve`.
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: self.with_name(".env"))
    options = build_friday_options(workdir, "prompt")
    assert decide(options, "Read", workdir, file_path="a.txt") == "deny"


@pytest.mark.parametrize("build", BUILDERS)
def test_env_rules_are_in_disallowed_tools(workdir: Path, build: Any) -> None:
    rules = build(workdir, "prompt").disallowed_tools
    assert set(ENV_RULES) <= set(rules)
    for tool in ("Read", "Edit"):  # `!` działa tylko na reguły podane wcześniej
        assert rules.index(f"{tool}(.env.*)") < rules.index(f"{tool}(!.env.example)")


def test_prompts_forbid_reading_env(tmp_path: Path) -> None:
    assert ENV_PROMPT_RULE in load_friday_prompt(tmp_path)
    assert ENV_PROMPT_RULE in load_reviewer_prompt(tmp_path)
