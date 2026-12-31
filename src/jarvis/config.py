"""Konfiguracja Jarvisa ze zmiennych środowiskowych i pliku `.env`."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, time
from pathlib import Path

from dotenv import dotenv_values

REPO_DIR = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = REPO_DIR / ".env"

ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost"})
LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})

DEFAULT_PRIVATE_DIR = "./private"
DEFAULT_LOG_DIR = "./logs"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_FRIDAY_BRANCH = "main"
DEFAULT_STT_DEVICE = "auto"
DEFAULT_VAD_SILENCE_MS = 800
DEFAULT_TTS_VOICE = "pl_PL-mc_speech-medium"
DEFAULT_WAKE_ENGINE = "whisper"
DEFAULT_WAKE_STT_MODEL = "base"
DEFAULT_WAKE_WORDS = ("jarvis", "dżarwis", "dżarvis", "jarwis")
DEFAULT_WAKE_THRESHOLD = 0.5
DEFAULT_AWAKE_TIMEOUT_S = 60
DEFAULT_VOICE_MAX_SENTENCES = 2
DEFAULT_EXPAND_WORDS = ("tak", "rozwiń", "dalej")
DEFAULT_SLEEP_WORDS = ("kończymy",)
DEFAULT_SESSION_IDLE_MIN = 30
DEFAULT_DAILY_REPORT_TIME = "21:00"
STT_DEVICES = frozenset({"cpu", "cuda", "auto"})
# Typy z CTranslate2, które obsługuje tylko GPU, i te, które działają także na CPU.
STT_GPU_COMPUTE_TYPES = frozenset({"float16", "int8_float16", "bfloat16", "int8_bfloat16"})
STT_COMPUTE_TYPES = STT_GPU_COMPUTE_TYPES | {"int8", "int8_float32", "int16", "float32"}
WAKE_ENGINES = frozenset({"whisper", "openwakeword"})
# Tylko aliasy objęte subskrypcją: `fable` i warianty `[1m]` mogą zużywać płatne kredyty.
CHAT_MODELS = ("haiku", "sonnet", "opus")
SECRET_NAME = re.compile(r"TOKEN|KEY|SECRET|PASS|HASLO|CREDENTIAL", re.IGNORECASE)
MIN_SECRET_LENGTH = 4  # krótsza wartość ukrywałaby zwykłe słowa
MIN_ENV_VALUE_LENGTH = 12  # tak samo dla pozostałych wartości, np. `small` albo `8765`


class ConfigError(ValueError):
    """Błąd konfiguracji z komunikatem dla użytkownika (po polsku)."""


@dataclass(frozen=True)
class Settings:
    """Ustawienia Jarvisa po walidacji."""

    vault_dir: Path
    private_dir: Path
    log_dir: Path
    host: str
    port: int
    local_token: str | None
    friday_workdir: Path
    friday_branch: str
    log_level: str
    chat_model: str | None
    stt_model: str | None
    stt_device: str
    stt_compute_type: str | None
    tts_voice: str
    vad_silence_ms: int
    wake_engine: str
    wake_stt_model: str
    wake_words: tuple[str, ...]
    wake_threshold: float
    awake_timeout_s: int
    voice_max_sentences: int
    expand_words: tuple[str, ...]
    sleep_words: tuple[str, ...]
    session_idle_min: int
    daily_report_time: time
    telegram_bot_token: str | None = field(repr=False)
    telegram_allowed_user_id: int | None
    telegram_voice_reply: bool
    secret_values: frozenset[str] = field(repr=False)


def load_settings(
    environ: Mapping[str, str] | None = None,
    env_file: Path | None = DEFAULT_ENV_FILE,
) -> Settings:
    """Wczytaj ustawienia z `env_file` i `environ` (środowisko ma pierwszeństwo).

    `environ` domyślnie to `os.environ`; `env_file=None` pomija plik `.env`.
    Ścieżki względne są liczone od katalogu repo.
    """
    values = _merge(environ if environ is not None else os.environ, env_file)
    vault = values.get("JARVIS_VAULT_DIR")
    if not vault:
        raise ConfigError(
            "Brak zmiennej JARVIS_VAULT_DIR. Ustaw ją w pliku .env "
            "(ścieżka do vaulta Obsidiana, wzór w .env.example)."
        )
    return Settings(
        vault_dir=_path(vault),
        private_dir=_private_dir(values),
        log_dir=_path(values.get("JARVIS_LOG_DIR") or DEFAULT_LOG_DIR),
        host=_host(values.get("JARVIS_HOST") or DEFAULT_HOST),
        port=_port(values.get("JARVIS_PORT")),
        local_token=values.get("JARVIS_LOCAL_TOKEN") or None,
        friday_workdir=_path(values.get("FRIDAY_WORKDIR") or str(REPO_DIR)),
        friday_branch=values.get("FRIDAY_BRANCH") or DEFAULT_FRIDAY_BRANCH,
        log_level=_log_level(values.get("JARVIS_LOG_LEVEL") or DEFAULT_LOG_LEVEL),
        chat_model=_chat_model(values.get("JARVIS_CHAT_MODEL")),
        stt_model=values.get("JARVIS_STT_MODEL") or None,
        stt_device=_stt_device(values.get("JARVIS_STT_DEVICE") or DEFAULT_STT_DEVICE),
        stt_compute_type=_stt_compute_type(values.get("JARVIS_STT_COMPUTE_TYPE")),
        tts_voice=_tts_voice(values),
        vad_silence_ms=_vad_silence_ms(values.get("JARVIS_VAD_SILENCE_MS")),
        wake_engine=_wake_engine(values.get("JARVIS_WAKE_ENGINE") or DEFAULT_WAKE_ENGINE),
        wake_stt_model=values.get("JARVIS_WAKE_STT_MODEL") or DEFAULT_WAKE_STT_MODEL,
        wake_words=_words(values, "JARVIS_WAKE_WORDS", DEFAULT_WAKE_WORDS),
        wake_threshold=_wake_threshold(values.get("JARVIS_WAKE_THRESHOLD")),
        awake_timeout_s=_awake_timeout_s(values.get("JARVIS_AWAKE_TIMEOUT_S")),
        voice_max_sentences=_voice_max_sentences(values.get("JARVIS_VOICE_MAX_SENTENCES")),
        expand_words=_words(values, "JARVIS_EXPAND_WORDS", DEFAULT_EXPAND_WORDS),
        sleep_words=_words(values, "JARVIS_SLEEP_WORDS", DEFAULT_SLEEP_WORDS),
        session_idle_min=_session_idle_min(values.get("JARVIS_SESSION_IDLE_MIN")),
        daily_report_time=_daily_report_time(values.get("JARVIS_DAILY_REPORT_TIME")),
        telegram_bot_token=values.get("TELEGRAM_BOT_TOKEN") or None,
        telegram_allowed_user_id=_telegram_user_id(values.get("TELEGRAM_ALLOWED_USER_ID")),
        telegram_voice_reply=_telegram_voice_reply(values.get("TELEGRAM_VOICE_REPLY")),
        secret_values=_secret_values(environ if environ is not None else os.environ, env_file),
    )


def load_private_dir(
    environ: Mapping[str, str] | None = None,
    env_file: Path | None = DEFAULT_ENV_FILE,
) -> Path:
    """Sam katalog prywatny, bez wymagania reszty konfiguracji (np. dla `jarvis say`)."""
    values = _merge(environ if environ is not None else os.environ, env_file)
    return _private_dir(values)


def load_session_idle_min(
    environ: Mapping[str, str] | None = None,
    env_file: Path | None = DEFAULT_ENV_FILE,
) -> int:
    """Sama przerwa kończąca rozmowę, bez wymagania reszty konfiguracji."""
    values = _merge(environ if environ is not None else os.environ, env_file)
    return _session_idle_min(values.get("JARVIS_SESSION_IDLE_MIN"))


def load_tts_voice(
    environ: Mapping[str, str] | None = None,
    env_file: Path | None = DEFAULT_ENV_FILE,
) -> str:
    """Sama nazwa głosu Piper, bez wymagania reszty konfiguracji (np. dla `jarvis say`)."""
    return _tts_voice(_merge(environ if environ is not None else os.environ, env_file))


def _tts_voice(values: Mapping[str, str]) -> str:
    """Nazwa głosu z `JARVIS_TTS_VOICE` albo domyślna."""
    return values.get("JARVIS_TTS_VOICE") or DEFAULT_TTS_VOICE


def _private_dir(values: Mapping[str, str]) -> Path:
    """Katalog prywatny z `JARVIS_PRIVATE_DIR` albo domyślny."""
    return _path(values.get("JARVIS_PRIVATE_DIR") or DEFAULT_PRIVATE_DIR)


def _secret_values(environ: Mapping[str, str], env_file: Path | None) -> frozenset[str]:
    """Wartości, których nie wolno wysłać poza komputer: sekrety i dłuższe wpisy z `.env`.

    Ze środowiska brane są tylko zmienne o nazwie sekretu, bo reszta (np. `PATH`) to nie `.env`.
    """
    entries = [*_read_env_file(env_file).items()]
    entries += [(name, value) for name, value in environ.items() if SECRET_NAME.search(name)]
    return frozenset(
        value.strip()
        for name, value in entries
        if len(value.strip())
        >= (MIN_SECRET_LENGTH if SECRET_NAME.search(name) else MIN_ENV_VALUE_LENGTH)
    )


def _read_env_file(env_file: Path | None) -> dict[str, str]:
    """Zmienne z pliku `.env`, które mają wartość; brak pliku to pusty słownik."""
    if env_file is None or not env_file.is_file():
        return {}
    return {k: v for k, v in dotenv_values(env_file).items() if v is not None}


def _merge(environ: Mapping[str, str], env_file: Path | None) -> dict[str, str]:
    """Połącz wartości z pliku `.env` i środowiska; środowisko wygrywa."""
    merged = {**_read_env_file(env_file), **environ}
    return {k: v.strip() for k, v in merged.items()}


def _path(raw: str) -> Path:
    """Zamień tekst na ścieżkę bezwzględną (względną liczymy od repo)."""
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (REPO_DIR / path).resolve()


def _host(raw: str) -> str:
    """Dopuść wyłącznie adresy lokalne."""
    if raw not in ALLOWED_HOSTS:
        raise ConfigError(
            f"JARVIS_HOST={raw!r} jest niedozwolony. Jarvis nasłuchuje tylko na "
            "127.0.0.1 lub localhost."
        )
    return raw


def _port(raw: str | None) -> int:
    """Sparsuj numer portu (1–65535)."""
    if not raw:
        return DEFAULT_PORT
    try:
        port = int(raw)
    except ValueError:
        raise ConfigError(f"JARVIS_PORT={raw!r} nie jest liczbą.") from None
    if not 1 <= port <= 65535:
        raise ConfigError(f"JARVIS_PORT={port} jest poza zakresem 1–65535.")
    return port


def _vad_silence_ms(raw: str | None) -> int:
    """Sparsuj długość ciszy kończącej nagranie (dodatnia liczba milisekund)."""
    if not raw:
        return DEFAULT_VAD_SILENCE_MS
    try:
        silence_ms = int(raw)
    except ValueError:
        raise ConfigError(f"JARVIS_VAD_SILENCE_MS={raw!r} nie jest liczbą całkowitą.") from None
    if silence_ms <= 0:
        raise ConfigError(f"JARVIS_VAD_SILENCE_MS={silence_ms} musi być większe od zera.")
    return silence_ms


def _wake_engine(raw: str) -> str:
    """Sprawdź silnik budzenia w `voice --wake`."""
    engine = raw.lower()
    if engine not in WAKE_ENGINES:
        allowed = ", ".join(sorted(WAKE_ENGINES))
        raise ConfigError(f"JARVIS_WAKE_ENGINE={raw!r} jest nieznane. Dozwolone: {allowed}.")
    return engine


def _wake_threshold(raw: str | None) -> float:
    """Sparsuj próg wykrycia wake word (liczba większa od 0 i mniejsza od 1)."""
    if not raw:
        return DEFAULT_WAKE_THRESHOLD
    try:
        threshold = float(raw)
    except ValueError:
        raise ConfigError(f"JARVIS_WAKE_THRESHOLD={raw!r} nie jest liczbą.") from None
    if not 0 < threshold < 1:
        raise ConfigError(f"JARVIS_WAKE_THRESHOLD={raw} musi być między 0 a 1.")
    return threshold


def _awake_timeout_s(raw: str | None) -> int:
    """Sparsuj czas czuwania bez wypowiedzi w `voice --wake` (dodatnia liczba sekund)."""
    if not raw:
        return DEFAULT_AWAKE_TIMEOUT_S
    try:
        timeout_s = int(raw)
    except ValueError:
        raise ConfigError(f"JARVIS_AWAKE_TIMEOUT_S={raw!r} nie jest liczbą całkowitą.") from None
    if timeout_s <= 0:
        raise ConfigError(f"JARVIS_AWAKE_TIMEOUT_S={timeout_s} musi być większe od zera.")
    return timeout_s


def _voice_max_sentences(raw: str | None) -> int:
    """Sparsuj limit zdań mówionych bez pytania „Rozwinąć?” (dodatnia liczba całkowita)."""
    if not raw:
        return DEFAULT_VOICE_MAX_SENTENCES
    try:
        limit = int(raw)
    except ValueError:
        raise ConfigError(
            f"JARVIS_VOICE_MAX_SENTENCES={raw!r} nie jest liczbą całkowitą."
        ) from None
    if limit <= 0:
        raise ConfigError(f"JARVIS_VOICE_MAX_SENTENCES={limit} musi być większe od zera.")
    return limit


def _words(values: Mapping[str, str], name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    """Sparsuj listę słów rozdzielonych przecinkami ze zmiennej `name`."""
    raw = values.get(name)
    if not raw:
        return default
    words = tuple(word.strip() for word in raw.split(",") if re.search(r"\w", word))
    if not words:
        raise ConfigError(f"{name}={raw!r} nie zawiera żadnego słowa.")
    return words


def _session_idle_min(raw: str | None) -> int:
    """Sparsuj przerwę, po której zaczyna się nowa rozmowa (dodatnia liczba minut)."""
    if not raw:
        return DEFAULT_SESSION_IDLE_MIN
    try:
        idle_min = int(raw)
    except ValueError:
        raise ConfigError(f"JARVIS_SESSION_IDLE_MIN={raw!r} nie jest liczbą całkowitą.") from None
    if idle_min <= 0:
        raise ConfigError(f"JARVIS_SESSION_IDLE_MIN={idle_min} musi być większe od zera.")
    return idle_min


def _daily_report_time(raw: str | None) -> time:
    """Sparsuj godzinę raportu dziennego (`GG:MM`)."""
    try:
        return datetime.strptime(raw or DEFAULT_DAILY_REPORT_TIME, "%H:%M").time()
    except ValueError:
        raise ConfigError(
            f"JARVIS_DAILY_REPORT_TIME={raw!r} musi być godziną w formacie GG:MM, np. 21:00."
        ) from None


def _telegram_user_id(raw: str | None) -> int | None:
    """Sparsuj ID właściciela bota; komunikat nie zawiera wartości, bo to dane osobowe."""
    if not raw:
        return None
    if not (raw.isascii() and raw.isdigit()) or int(raw) == 0:
        raise ConfigError("TELEGRAM_ALLOWED_USER_ID musi być dodatnią liczbą całkowitą.")
    return int(raw)


def _telegram_voice_reply(raw: str | None) -> bool:
    """Sparsuj przełącznik odpowiedzi głosem w Telegramie (`true` albo `false`)."""
    value = (raw or "false").lower()
    if value not in ("true", "false"):
        raise ConfigError(f"TELEGRAM_VOICE_REPLY={raw!r} musi mieć wartość true albo false.")
    return value == "true"


def _log_level(raw: str) -> str:
    """Sprawdź poziom logowania."""
    level = raw.upper()
    if level not in LOG_LEVELS:
        allowed = ", ".join(sorted(LOG_LEVELS))
        raise ConfigError(f"JARVIS_LOG_LEVEL={raw!r} jest nieznany. Dozwolone: {allowed}.")
    return level


def _chat_model(raw: str | None) -> str | None:
    """Sprawdź model rozmowy; pusty oznacza domyślny model SDK (`None`)."""
    if not raw:
        return None
    model = raw.lower()
    if model not in CHAT_MODELS:
        raise ConfigError(
            f"JARVIS_CHAT_MODEL={raw!r} jest niedozwolony. Dozwolone: {', '.join(CHAT_MODELS)} "
            "albo puste (model domyślny). Inne modele mogą zużywać płatne kredyty."
        )
    return model


def _stt_device(raw: str) -> str:
    """Sprawdź urządzenie dla STT (faster-whisper)."""
    device = raw.lower()
    if device not in STT_DEVICES:
        allowed = ", ".join(sorted(STT_DEVICES))
        raise ConfigError(f"JARVIS_STT_DEVICE={raw!r} jest nieznane. Dozwolone: {allowed}.")
    return device


def _stt_compute_type(raw: str | None) -> str | None:
    """Sprawdź typ obliczeń STT; pusty oznacza dobór do urządzenia (`None`)."""
    if not raw:
        return None
    compute_type = raw.lower()
    if compute_type not in STT_COMPUTE_TYPES:
        allowed = ", ".join(sorted(STT_COMPUTE_TYPES))
        raise ConfigError(
            f"JARVIS_STT_COMPUTE_TYPE={raw!r} jest nieznany. Dozwolone: {allowed} "
            "albo puste (dobór automatyczny)."
        )
    return compute_type
