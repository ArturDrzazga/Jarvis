"""Testy hooków uprawnień: recenzent tylko do odczytu, Friday tylko w katalogu roboczym."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import ClaudeAgentOptions

from jarvis.friday import build_friday_options
from jarvis.review import build_reviewer_options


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
