"""Strażnik subskrypcji: Jarvis nie startuje, gdy ustawiony jest klucz płatnego API."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values

from jarvis.config import DEFAULT_ENV_FILE

API_KEY_VAR = "ANTHROPIC_API_KEY"

API_KEY_MESSAGE = (
    f"Wykryto zmienną {API_KEY_VAR}. Jarvis działa wyłącznie na subskrypcji Claude "
    "(logowanie przez Claude Agent SDK), bez płatnego API. Usuń tę zmienną ze "
    "środowiska i z pliku .env, a potem uruchom Jarvisa ponownie."
)


def api_key_is_set(
    environ: Mapping[str, str] | None = None,
    env_file: Path | None = DEFAULT_ENV_FILE,
) -> bool:
    """Sprawdź, czy `ANTHROPIC_API_KEY` występuje w środowisku lub w pliku `.env`.

    Obecność zmiennej (nawet z pustą wartością) liczy się jako ustawienie.
    `environ` domyślnie to `os.environ`; `env_file=None` pomija plik `.env`.
    """
    env = environ if environ is not None else os.environ
    if API_KEY_VAR in env:
        return True
    return env_file is not None and env_file.is_file() and API_KEY_VAR in dotenv_values(env_file)


def ensure_subscription_only(
    environ: Mapping[str, str] | None = None,
    env_file: Path | None = DEFAULT_ENV_FILE,
) -> None:
    """Wywoływane przy starcie: zakończ program z komunikatem, gdy klucz API jest ustawiony.

    Rzuca `SystemExit` z komunikatem po polsku (kod wyjścia 1, tekst na stderr).
    """
    if api_key_is_set(environ, env_file):
        raise SystemExit(API_KEY_MESSAGE)
