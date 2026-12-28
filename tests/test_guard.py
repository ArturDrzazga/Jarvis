"""Testy strażnika subskrypcji (`jarvis.guard`)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from jarvis.guard import (
    PAID_VARS,
    api_key_helper_warning,
    ensure_subscription_only,
    find_paid_vars,
    paid_vars_message,
)

STARTUP_SCRIPT = "from jarvis.guard import ensure_subscription_only; ensure_subscription_only()"
API_KEY_MESSAGE = paid_vars_message(["ANTHROPIC_API_KEY"])


def test_no_api_key_allows_start() -> None:
    ensure_subscription_only(environ={"PATH": "x"}, env_file=None)
    assert find_paid_vars(environ={}, env_file=None) == []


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


def test_paid_vars_list() -> None:
    assert set(PAID_VARS) == {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_VERTEX",
    }


@pytest.mark.parametrize("name", PAID_VARS)
@pytest.mark.parametrize("value", ["sekret-123", "0", ""])
def test_each_paid_var_in_environ_exits(name: str, value: str) -> None:
    with pytest.raises(SystemExit) as exc:
        ensure_subscription_only(environ={name: value}, env_file=None)
    assert exc.value.code == paid_vars_message([name])
    assert name in str(exc.value.code)
    assert "sekret-123" not in str(exc.value.code)


@pytest.mark.parametrize("name", PAID_VARS)
def test_each_paid_var_in_env_file_exits(name: str, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"JARVIS_VAULT_DIR=/v\n{name}=sekret-123\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        ensure_subscription_only(environ={}, env_file=env_file)
    assert exc.value.code == paid_vars_message([name])


def test_message_lists_all_found_vars(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("CLAUDE_CODE_USE_VERTEX=1\n", encoding="utf-8")
    environ = {"ANTHROPIC_AUTH_TOKEN": "x"}
    assert find_paid_vars(environ, env_file) == ["ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_VERTEX"]


def test_api_key_helper_gives_warning_without_value(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text('{"apiKeyHelper": "sekret.sh"}', encoding="utf-8")
    warning = api_key_helper_warning(path)
    assert warning is not None
    assert "jest ustawienie apiKeyHelper" in warning
    assert "sekret.sh" not in warning


@pytest.mark.parametrize("content", [None, "{}", '{"model": "opus"}', "[]"])
def test_no_api_key_helper_no_warning(content: str | None, tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    assert api_key_helper_warning(path) is None


@pytest.mark.parametrize("content", [b"{", b"\xff\xfe"])
def test_unreadable_settings_warn_instead_of_crash(content: bytes, tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_bytes(content)
    warning = api_key_helper_warning(path)
    assert warning is not None
    assert "Nie udało się odczytać" in warning


def test_default_settings_file_is_used(claude_settings: Path) -> None:
    assert api_key_helper_warning() is None
    claude_settings.write_text('{"apiKeyHelper": "x"}', encoding="utf-8")
    assert api_key_helper_warning() is not None


def _run_startup(**extra: str) -> subprocess.CompletedProcess[str]:
    """Uruchom strażnika w osobnym procesie z czystym (bez klucza) środowiskiem."""
    env = {k: v for k, v in os.environ.items() if k not in PAID_VARS}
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
