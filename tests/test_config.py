"""Testy konfiguracji (`jarvis.config`)."""

from datetime import time
from pathlib import Path

import pytest

from jarvis.config import (
    REPO_DIR,
    ConfigError,
    Settings,
    load_private_dir,
    load_session_idle_min,
    load_settings,
    load_tts_voice,
)


def _load(tmp_path: Path, **env: str) -> Settings:
    """Wczytaj ustawienia tylko z podanych zmiennych, bez pliku `.env`."""
    environ = {"JARVIS_VAULT_DIR": str(tmp_path / "vault"), **env}
    return load_settings(environ=environ, env_file=None)


def test_defaults(tmp_path: Path) -> None:
    settings = _load(tmp_path)
    assert settings.vault_dir == tmp_path / "vault"
    assert settings.private_dir == REPO_DIR / "private"
    assert settings.log_dir == REPO_DIR / "logs"
    assert settings.host == "127.0.0.1"
    assert settings.port == 8765
    assert settings.local_token is None
    assert settings.friday_workdir == REPO_DIR
    assert settings.friday_branch == "main"
    assert settings.log_level == "INFO"
    assert settings.chat_model is None
    assert settings.stt_model is None
    assert settings.stt_device == "auto"
    assert settings.stt_compute_type is None
    assert settings.tts_voice == "pl_PL-mc_speech-medium"
    assert settings.vad_silence_ms == 800
    assert settings.wake_engine == "whisper"
    assert settings.wake_stt_model == "base"
    assert settings.wake_words == ("jarvis", "dżarwis", "dżarvis", "jarwis")
    assert settings.wake_threshold == 0.5
    assert settings.session_idle_min == 30
    assert settings.awake_timeout_s == 60
    assert settings.voice_max_sentences == 2
    assert settings.expand_words == ("tak", "rozwiń", "dalej")
    assert settings.sleep_words == ("kończymy",)
    assert settings.telegram_bot_token is None
    assert settings.telegram_allowed_user_id is None
    assert settings.telegram_voice_reply is False


def test_overrides(tmp_path: Path) -> None:
    settings = _load(
        tmp_path,
        JARVIS_PRIVATE_DIR=str(tmp_path / "priv"),
        JARVIS_LOG_DIR=str(tmp_path / "logs"),
        JARVIS_HOST="localhost",
        JARVIS_PORT="9000",
        JARVIS_LOCAL_TOKEN="sekret",
        FRIDAY_WORKDIR=str(tmp_path / "work"),
        FRIDAY_BRANCH="praca",
        JARVIS_LOG_LEVEL="debug",
        JARVIS_CHAT_MODEL="haiku",
        JARVIS_STT_MODEL="medium",
        JARVIS_STT_DEVICE="CUDA",
        JARVIS_STT_COMPUTE_TYPE="INT8_float16",
        JARVIS_TTS_VOICE="pl_PL-gosia-medium",
        JARVIS_VAD_SILENCE_MS="1200",
        JARVIS_WAKE_ENGINE="OpenWakeWord",
        JARVIS_WAKE_STT_MODEL="tiny",
        JARVIS_WAKE_WORDS="komputer, hej jarvis,",
        JARVIS_WAKE_THRESHOLD="0.7",
        JARVIS_SESSION_IDLE_MIN="45",
        JARVIS_AWAKE_TIMEOUT_S="90",
        JARVIS_VOICE_MAX_SENTENCES="3",
        JARVIS_EXPAND_WORDS="tak, czytaj dalej,",
        JARVIS_SLEEP_WORDS="śpij, do widzenia,",
        JARVIS_DAILY_REPORT_TIME="7:45",
        TELEGRAM_BOT_TOKEN="123456:tajny",
        TELEGRAM_ALLOWED_USER_ID="42",
        TELEGRAM_VOICE_REPLY="True",
    )
    assert settings.private_dir == tmp_path / "priv"
    assert settings.log_dir == tmp_path / "logs"
    assert settings.host == "localhost"
    assert settings.port == 9000
    assert settings.local_token == "sekret"
    assert settings.friday_workdir == tmp_path / "work"
    assert settings.friday_branch == "praca"
    assert settings.log_level == "DEBUG"
    assert settings.chat_model == "haiku"
    assert settings.stt_model == "medium"
    assert settings.stt_device == "cuda"
    assert settings.stt_compute_type == "int8_float16"
    assert settings.tts_voice == "pl_PL-gosia-medium"
    assert settings.vad_silence_ms == 1200
    assert settings.wake_engine == "openwakeword"
    assert settings.wake_stt_model == "tiny"
    assert settings.wake_words == ("komputer", "hej jarvis")
    assert settings.wake_threshold == 0.7
    assert settings.session_idle_min == 45
    assert settings.awake_timeout_s == 90
    assert settings.voice_max_sentences == 3
    assert settings.expand_words == ("tak", "czytaj dalej")
    assert settings.sleep_words == ("śpij", "do widzenia")
    assert settings.daily_report_time == time(7, 45)
    assert settings.telegram_bot_token == "123456:tajny"
    assert settings.telegram_allowed_user_id == 42
    assert settings.telegram_voice_reply is True


def test_relative_paths_resolve_from_repo(tmp_path: Path) -> None:
    settings = _load(tmp_path, JARVIS_LOG_DIR="custom/logs")
    assert settings.log_dir == REPO_DIR / "custom" / "logs"


def test_empty_values_use_defaults(tmp_path: Path) -> None:
    settings = _load(
        tmp_path,
        JARVIS_PORT="",
        JARVIS_LOCAL_TOKEN="",
        FRIDAY_WORKDIR="",
        FRIDAY_BRANCH="",
        JARVIS_CHAT_MODEL="",
        JARVIS_STT_MODEL="",
        JARVIS_STT_DEVICE="",
        JARVIS_STT_COMPUTE_TYPE="",
        JARVIS_TTS_VOICE="",
        JARVIS_VAD_SILENCE_MS="",
        JARVIS_WAKE_THRESHOLD="",
        JARVIS_SESSION_IDLE_MIN="",
        JARVIS_DAILY_REPORT_TIME="",
    )
    assert settings.daily_report_time == time(21, 0)
    assert settings.port == 8765
    assert settings.vad_silence_ms == 800
    assert settings.wake_threshold == 0.5
    assert settings.session_idle_min == 30
    assert settings.stt_model is None
    assert settings.stt_device == "auto"
    assert settings.stt_compute_type is None
    assert settings.tts_voice == "pl_PL-mc_speech-medium"
    assert settings.chat_model is None
    assert settings.local_token is None
    assert settings.friday_workdir == REPO_DIR
    assert settings.friday_branch == "main"


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "example.com", "::"])
def test_non_local_host_rejected(tmp_path: Path, host: str) -> None:
    with pytest.raises(ConfigError, match="JARVIS_HOST"):
        _load(tmp_path, JARVIS_HOST=host)


def test_missing_vault_dir_gives_readable_error() -> None:
    with pytest.raises(ConfigError, match="Brak zmiennej JARVIS_VAULT_DIR"):
        load_settings(environ={}, env_file=None)


def test_blank_vault_dir_gives_readable_error() -> None:
    with pytest.raises(ConfigError, match="Brak zmiennej JARVIS_VAULT_DIR"):
        load_settings(environ={"JARVIS_VAULT_DIR": "  "}, env_file=None)


@pytest.mark.parametrize("port", ["abc", "0", "70000"])
def test_invalid_port_rejected(tmp_path: Path, port: str) -> None:
    with pytest.raises(ConfigError, match="JARVIS_PORT"):
        _load(tmp_path, JARVIS_PORT=port)


def test_invalid_log_level_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="JARVIS_LOG_LEVEL"):
        _load(tmp_path, JARVIS_LOG_LEVEL="loud")


def test_env_file_is_read_and_environ_wins(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"JARVIS_VAULT_DIR={tmp_path / 'vault'}\nJARVIS_PORT=9100\nJARVIS_LOG_LEVEL=WARNING\n",
        encoding="utf-8",
    )
    settings = load_settings(environ={"JARVIS_PORT": "9200"}, env_file=env_file)
    assert settings.vault_dir == tmp_path / "vault"
    assert settings.log_level == "WARNING"
    assert settings.port == 9200


def test_missing_env_file_is_ignored(tmp_path: Path) -> None:
    settings = load_settings(
        environ={"JARVIS_VAULT_DIR": str(tmp_path)}, env_file=tmp_path / "brak.env"
    )
    assert settings.vault_dir == tmp_path


def test_load_private_dir_does_not_need_vault(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"JARVIS_PRIVATE_DIR={(tmp_path / 'priv').as_posix()}\n", encoding="utf-8")
    assert load_private_dir({}, env_file) == tmp_path / "priv"
    assert load_private_dir({"JARVIS_PRIVATE_DIR": "./inny"}, env_file) == REPO_DIR / "inny"
    assert load_private_dir({}, None) == REPO_DIR / "private"


def test_env_example_lists_every_variable() -> None:
    text = (REPO_DIR / ".env.example").read_text(encoding="utf-8")
    for name in (
        "JARVIS_VAULT_DIR",
        "JARVIS_PRIVATE_DIR",
        "JARVIS_LOG_DIR",
        "JARVIS_HOST",
        "JARVIS_PORT",
        "JARVIS_LOCAL_TOKEN",
        "FRIDAY_WORKDIR",
        "FRIDAY_BRANCH",
        "JARVIS_LOG_LEVEL",
        "JARVIS_CHAT_MODEL",
        "JARVIS_STT_MODEL",
        "JARVIS_STT_DEVICE",
        "JARVIS_STT_COMPUTE_TYPE",
        "JARVIS_TTS_VOICE",
        "JARVIS_VAD_SILENCE_MS",
        "JARVIS_WAKE_ENGINE",
        "JARVIS_WAKE_STT_MODEL",
        "JARVIS_WAKE_WORDS",
        "JARVIS_WAKE_THRESHOLD",
        "JARVIS_SESSION_IDLE_MIN",
        "JARVIS_AWAKE_TIMEOUT_S",
        "JARVIS_VOICE_MAX_SENTENCES",
        "JARVIS_EXPAND_WORDS",
        "JARVIS_SLEEP_WORDS",
    ):
        assert f"\n{name}=" in text


@pytest.mark.parametrize("model", ["haiku", "sonnet", "opus", "Haiku"])
def test_allowed_chat_models(tmp_path: Path, model: str) -> None:
    assert _load(tmp_path, JARVIS_CHAT_MODEL=model).chat_model == model.lower()


@pytest.mark.parametrize(
    "model",
    ["fable", "sonnet[1m]", "opus[1m]", "default", "best", "opusplan", "claude-haiku-5-5", "hajku"],
)
def test_other_chat_models_rejected(tmp_path: Path, model: str) -> None:
    with pytest.raises(ConfigError) as info:
        _load(tmp_path, JARVIS_CHAT_MODEL=model)
    message = str(info.value)
    assert f"JARVIS_CHAT_MODEL={model!r} jest niedozwolony" in message
    assert "haiku, sonnet, opus" in message


@pytest.mark.parametrize("silence", ["abc", "0", "-5", "1.5"])
def test_invalid_vad_silence_rejected(tmp_path: Path, silence: str) -> None:
    with pytest.raises(ConfigError, match="JARVIS_VAD_SILENCE_MS"):
        _load(tmp_path, JARVIS_VAD_SILENCE_MS=silence)


@pytest.mark.parametrize("timeout", ["abc", "0", "-5", "1.5"])
def test_invalid_awake_timeout_rejected(tmp_path: Path, timeout: str) -> None:
    with pytest.raises(ConfigError, match="JARVIS_AWAKE_TIMEOUT_S"):
        _load(tmp_path, JARVIS_AWAKE_TIMEOUT_S=timeout)


@pytest.mark.parametrize("limit", ["abc", "0", "-5", "1.5"])
def test_invalid_voice_max_sentences_rejected(tmp_path: Path, limit: str) -> None:
    with pytest.raises(ConfigError, match="JARVIS_VOICE_MAX_SENTENCES"):
        _load(tmp_path, JARVIS_VOICE_MAX_SENTENCES=limit)


def test_unknown_wake_engine_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="JARVIS_WAKE_ENGINE.*openwakeword, whisper"):
        _load(tmp_path, JARVIS_WAKE_ENGINE="siri")


def test_wake_words_without_any_word_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="JARVIS_WAKE_WORDS"):
        _load(tmp_path, JARVIS_WAKE_WORDS=" , ?")


def test_expand_words_without_any_word_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="JARVIS_EXPAND_WORDS"):
        _load(tmp_path, JARVIS_EXPAND_WORDS=" , ?")


def test_sleep_words_without_any_word_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="JARVIS_SLEEP_WORDS"):
        _load(tmp_path, JARVIS_SLEEP_WORDS=" , ?")


@pytest.mark.parametrize("threshold", ["abc", "0", "1", "-0.5", "1.5", "nan"])
def test_invalid_wake_threshold_rejected(tmp_path: Path, threshold: str) -> None:
    with pytest.raises(ConfigError, match="JARVIS_WAKE_THRESHOLD"):
        _load(tmp_path, JARVIS_WAKE_THRESHOLD=threshold)


@pytest.mark.parametrize("idle", ["abc", "0", "-5", "1.5"])
def test_invalid_session_idle_rejected(tmp_path: Path, idle: str) -> None:
    with pytest.raises(ConfigError, match="JARVIS_SESSION_IDLE_MIN"):
        _load(tmp_path, JARVIS_SESSION_IDLE_MIN=idle)


def test_load_session_idle_min_does_not_need_vault() -> None:
    assert load_session_idle_min({}, None) == 30
    assert load_session_idle_min({"JARVIS_SESSION_IDLE_MIN": "5"}, None) == 5


def test_load_tts_voice_does_not_need_vault() -> None:
    assert load_tts_voice({}, None) == "pl_PL-mc_speech-medium"
    assert load_tts_voice({"JARVIS_TTS_VOICE": "pl_PL-gosia-medium"}, None) == "pl_PL-gosia-medium"


def test_rejects_unknown_stt_device(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="JARVIS_STT_DEVICE"):
        _load(tmp_path, JARVIS_STT_DEVICE="gpu")


def test_rejects_unknown_stt_compute_type(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="JARVIS_STT_COMPUTE_TYPE"):
        _load(tmp_path, JARVIS_STT_COMPUTE_TYPE="float8")


@pytest.mark.parametrize("raw", ["ktos", "-7123", "0", "71.5", "7_123"])
def test_invalid_telegram_user_id_is_not_revealed(tmp_path: Path, raw: str) -> None:
    with pytest.raises(ConfigError, match="TELEGRAM_ALLOWED_USER_ID") as error:
        _load(tmp_path, TELEGRAM_ALLOWED_USER_ID=raw)
    if raw != "0":
        assert raw not in str(error.value)


def test_invalid_telegram_voice_reply_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="TELEGRAM_VOICE_REPLY"):
        _load(tmp_path, TELEGRAM_VOICE_REPLY="tak")


def test_telegram_token_is_not_in_settings_repr(tmp_path: Path) -> None:
    settings = _load(tmp_path, TELEGRAM_BOT_TOKEN="123456:tajny")
    assert "tajny" not in repr(settings)


def test_secret_values_come_from_env_file_and_secret_names(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "JARVIS_VAULT_DIR=C:/Jan Kowalski/vault\n"
        "JARVIS_LOCAL_TOKEN=z-pliku\n"
        "MOJE_HASLO=kot\n"
        "JARVIS_STT_MODEL=small\n",
        encoding="utf-8",
    )
    environ = {"JARVIS_LOCAL_TOKEN": "ze-srodowiska", "PATH": "C:/Windows/System32"}
    settings = load_settings(environ=environ, env_file=env_file)
    assert settings.secret_values == {"C:/Jan Kowalski/vault", "z-pliku", "ze-srodowiska"}
    assert "z-pliku" not in repr(settings)


@pytest.mark.parametrize("raw", ["24:00", "21", "21:60", "wieczorem"])
def test_invalid_daily_report_time(tmp_path: Path, raw: str) -> None:
    with pytest.raises(ConfigError, match="JARVIS_DAILY_REPORT_TIME"):
        _load(tmp_path, JARVIS_DAILY_REPORT_TIME=raw)
