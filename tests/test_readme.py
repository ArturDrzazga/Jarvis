"""README: każda opisana komenda `jarvis` istnieje i ma `--help`."""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
import typer
from typer.core import TyperGroup
from typer.testing import CliRunner

from jarvis import cli

README = Path(__file__).resolve().parents[1] / "README.md"
CODE_BLOCK = re.compile(r"```(?:bash|sh)?\n(.*?)```", re.DOTALL)
COMMAND_WORD = re.compile(r"^[a-z][a-z-]*$")


def _readme_commands() -> list[list[str]]:
    """Return argument lists of `jarvis` commands from README code blocks (without `uv run`)."""
    commands = []
    for block in CODE_BLOCK.findall(README.read_text(encoding="utf-8")):
        for line in block.splitlines():
            line = line.split("#", 1)[0].strip()
            words = shlex.split(line)
            if words[:2] == ["uv", "run"]:
                words = words[2:]
            if words[:1] == ["jarvis"]:
                commands.append(words[1:])
    return commands


def _command_path(args: list[str]) -> list[str]:
    """Leading subcommand names, e.g. `task show T-0001` -> `["task", "show"]`."""
    path = []
    for word in args:
        if not COMMAND_WORD.match(word):
            break
        path.append(word)
    return path


def _known_options(path: list[str]) -> set[str]:
    """Option names (e.g. `--status`) of the CLI command at `path`."""
    command = typer.main.get_command(cli.app)
    for name in path:
        assert isinstance(command, TyperGroup), f"`{name}` nie jest podkomendą"
        sub = command.commands.get(name)
        assert sub is not None, f"brak komendy `jarvis {' '.join(path)}`"
        command = sub
    return {opt for param in command.params for opt in param.opts}


README_COMMANDS = _readme_commands()


def test_readme_lists_commands() -> None:
    assert len(README_COMMANDS) >= 8


def test_readme_covers_every_cli_command() -> None:
    documented = {" ".join(_command_path(args)) for args in README_COMMANDS}
    root = typer.main.get_command(cli.app)
    assert isinstance(root, TyperGroup)
    for name, command in root.commands.items():
        if isinstance(command, TyperGroup):
            for sub in command.commands:
                assert f"{name} {sub}" in documented
        else:
            assert name in documented


@pytest.mark.parametrize("args", README_COMMANDS, ids=" ".join)
def test_readme_command_has_help(args: list[str]) -> None:
    path = _command_path(args)
    result = CliRunner().invoke(cli.app, [*path, "--help"])
    assert result.exit_code == 0, result.output
    assert "Usage" in result.output


@pytest.mark.parametrize("args", README_COMMANDS, ids=" ".join)
def test_readme_command_options_exist(args: list[str]) -> None:
    known = _known_options(_command_path(args))
    for word in args:
        if word.startswith("--"):
            assert word in known, f"`{word}` nie istnieje w `jarvis {' '.join(args)}`"
