"""Strażnik subskrypcji: Jarvis nie startuje, gdy środowisko kieruje Claude na płatną drogę."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path

from dotenv import dotenv_values

from jarvis.config import DEFAULT_ENV_FILE

# Zmienne, które w Claude Code mają pierwszeństwo przed logowaniem subskrypcją.
PAID_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
)
CLOUD_PREFIX = "CLAUDE_CODE_USE_"
API_KEY_HELPER = "apiKeyHelper"


def paid_vars_message(names: Sequence[str]) -> str:
    """Komunikat o odmowie startu; zawiera tylko nazwy zmiennych, nigdy wartości."""
    return (
        f"Wykryto zmienną {', '.join(names)}. Jarvis działa wyłącznie na subskrypcji Claude "
        "(logowanie przez Claude Agent SDK), bez płatnego API. Usuń ją ze środowiska "
        "i z pliku .env, a potem uruchom Jarvisa ponownie."
    )


def find_paid_vars(
    environ: Mapping[str, str] | None = None,
    env_file: Path | None = DEFAULT_ENV_FILE,
) -> list[str]:
    """Nazwy zmiennych z `PAID_VARS` obecnych w środowisku lub w pliku `.env`.

    Obecność zmiennej (nawet z pustą wartością lub `0`) liczy się jako ustawienie.
    `environ` domyślnie to `os.environ`; `env_file=None` pomija plik `.env`.
    """
    present = set(environ if environ is not None else os.environ)
    if env_file is not None and env_file.is_file():
        present.update(dotenv_values(env_file))
    return [name for name in PAID_VARS if name in present]


def ensure_subscription_only(
    environ: Mapping[str, str] | None = None,
    env_file: Path | None = DEFAULT_ENV_FILE,
) -> None:
    """Wywoływane przy starcie: zakończ program, gdy ustawiona jest zmienna z `PAID_VARS`.

    Rzuca `SystemExit` z komunikatem po polsku (kod wyjścia 1, tekst na stderr).
    """
    if names := find_paid_vars(environ, env_file):
        raise SystemExit(paid_vars_message(names))


def claude_settings_file() -> Path:
    """Ustawienia użytkownika Claude Code (`~/.claude/settings.json`)."""
    return Path.home() / ".claude" / "settings.json"


def claude_settings_warnings(settings_file: Path | None = None) -> list[str]:
    """Ostrzeżenia o płatnych drogach w ustawieniach Claude Code: `apiKeyHelper` i blok `env`.

    Nie blokują startu. Wartości ustawień nie trafiają do tekstu. Brak pliku jest w porządku,
    a pliku, którego nie da się odczytać, dotyczy osobne ostrzeżenie.
    `settings_file` domyślnie to `claude_settings_file()`.
    """
    path = settings_file if settings_file is not None else claude_settings_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return [f"Nie udało się odczytać {path}, więc nie sprawdzono {API_KEY_HELPER} ani env."]
    if not isinstance(data, dict):
        return []
    warnings = []
    if API_KEY_HELPER in data:
        warnings.append(
            f"W {path} jest ustawienie {API_KEY_HELPER}. Claude Code może przez nie użyć klucza "
            "płatnego API zamiast subskrypcji. Jeśli go nie potrzebujesz, usuń je."
        )
    if names := _paid_env_names(data.get("env")):
        warnings.append(
            f"W {path}, w bloku env, jest: {', '.join(names)}. Claude Code może przez to użyć "
            "płatnej usługi zamiast subskrypcji. Jeśli tego nie potrzebujesz, usuń te wpisy."
        )
    return warnings


def _paid_env_names(env: object) -> list[str]:
    """Nazwy z bloku `env`, które mogą ominąć subskrypcję (także każde `CLAUDE_CODE_USE_*`)."""
    if not isinstance(env, dict):
        return []
    return [name for name in env if name in PAID_VARS or name.startswith(CLOUD_PREFIX)]
