"""Testy strażnika subskrypcji (`jarvis.guard`)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from jarvis.guard import API_KEY_MESSAGE, api_key_is_set, ensure_subscription_only

STARTUP_SCRIPT = "from jarvis.guard import ensure_subscription_only; ensure_subscription_only()"


def test_no_api_key_allows_start() -> None:
    ensure_subscription_only(environ={"PATH": "x"}, env_file=None)
    assert not api_key_is_set(environ={}, env_file=None)


def test_api_key_in_environ_exits_with_polish_message() -> None:
    with pytest.raises(SystemExit) as exc:
        ensure_subscription_only(environ={"ANTHROPIC_API_KEY": "sk-ant-test"}, env_file=None)
    assert exc.value.code == API_KEY_MESSAGE
    assert "Wykryto zmienną ANTHROPIC_API_KEY" in API_KEY_MESSAGE


def test_empty_api_key_counts_as_set() -> None:
    with pytest.raises(SystemExit):
        ensure_subscription_only(environ={"ANTHROPIC_API_KEY": ""}, env_file=None)


def test_api_key_in_env_file_exits(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("JARVIS_VAULT_DIR=/v\nANTHROPIC_API_KEY=sk-ant-test\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        ensure_subscription_only(environ={}, env_file=env_file)


def test_env_file_without_api_key_allows_start(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("JARVIS_VAULT_DIR=/v\n", encoding="utf-8")
    ensure_subscription_only(environ={}, env_file=env_file)


def _run_startup(**extra: str) -> subprocess.CompletedProcess[str]:
    """Uruchom strażnika w osobnym procesie z czystym (bez klucza) środowiskiem."""
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env.update(PYTHONIOENCODING="utf-8", **extra)
    return subprocess.run(
        [sys.executable, "-c", STARTUP_SCRIPT],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def test_process_exits_with_code_1_and_message_when_key_set() -> None:
    result = _run_startup(ANTHROPIC_API_KEY="sk-ant-test")
    assert result.returncode == 1
    assert API_KEY_MESSAGE in result.stderr


def test_process_starts_normally_without_key() -> None:
    result = _run_startup()
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
