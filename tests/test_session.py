"""Testy nowej rozmowy po bezczynności: logika i każdy klient, z wstrzykiwanym zegarem."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from jarvis import cli
from jarvis.client import JarvisClient, TransientError
from jarvis.session import SessionIdle
from jarvis.voice import ptt
from jarvis.voice.handsfree import HandsFreeLoop, HandsFreeState
from jarvis.voice.stt import SAMPLE_RATE
from jarvis.voice.tts import Audio

LIMIT_S = 30 * 60
SPEECH = Audio(b"\x01\x00" * 160, SAMPLE_RATE)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Service:
    """Usługa: `replies` to id sesji w kolejnych odpowiedziach albo wyjątek; zapisuje żądane id."""

    def __init__(self, *replies: str | None | Exception) -> None:
        self.asked: list[str | None] = []
        self._replies = iter(replies)

    def chat(self, message: str, session_id: str | None = None) -> dict[str, Any]:
        self.asked.append(session_id)
        reply = next(self._replies)
        if isinstance(reply, Exception):
            raise reply
        return {"session_id": reply, "text": "Hej.", "outcome": "ok"}


def voice_loop(service: Service, clock: Clock, **overrides: Any) -> ptt.VoiceLoop:
    deps: dict[str, Any] = {
        "chat": service.chat,
        "transcribe": lambda audio: "cześć",
        "speak": lambda text: None,
        "recorder": SimpleNamespace(start=lambda on_block=None: None, stop=lambda: SPEECH),
        "prompt": lambda text: "",
        "echo": lambda text: None,
        "idle": SessionIdle(30, clock),
    }
    return ptt.VoiceLoop(**(deps | overrides))


# --- logika ---


@pytest.mark.parametrize(
    ("pause_s", "expected"), [(0, "s1"), (LIMIT_S - 1, "s1"), (LIMIT_S, None), (LIMIT_S * 9, None)]
)
def test_session_expires_after_pause(pause_s: float, expected: str | None) -> None:
    clock = Clock()
    idle = SessionIdle(30, clock)
    idle.touch()
    clock.now += pause_s
    assert idle.current("s1") == expected


def test_touch_restarts_the_pause() -> None:
    clock = Clock()
    idle = SessionIdle(30, clock)
    for _ in range(3):
        idle.touch()
        clock.now += LIMIT_S - 1
        assert idle.current("s1") == "s1"


def test_session_given_at_start_is_kept_until_first_reply() -> None:
    clock = Clock()
    idle = SessionIdle(30, clock)
    clock.now += LIMIT_S * 2
    assert idle.current("s0") == "s0"


# --- klienci ---


def test_voice_starts_new_session_after_pause() -> None:
    clock, service = Clock(), Service("s1", "s1", "s2", "s2")
    loop = voice_loop(service, clock)
    session = None
    for pause_s in (0, LIMIT_S - 1, LIMIT_S, 1):
        clock.now += pause_s
        session = loop.turn(session)
    assert service.asked == [None, "s1", None, "s2"]


def test_voice_does_not_return_to_expired_session() -> None:
    """Pierwsza odpowiedź po przerwie bez id sesji (np. limit) nie przywraca starej rozmowy."""
    clock, service = Clock(), Service("s1", None, "s2")
    loop = voice_loop(service, clock)
    session = loop.turn(None)
    clock.now += LIMIT_S
    session = loop.turn(session)
    loop.turn(session)
    assert service.asked == [None, None, None]


def test_pause_is_checked_after_recording() -> None:
    clock, service = Clock(), Service("s1", "s2")
    loop = voice_loop(service, clock)
    session = loop.turn(None)

    def long_recording() -> Audio:
        clock.now += LIMIT_S
        return SPEECH

    loop.recorder = SimpleNamespace(start=lambda on_block=None: None, stop=long_recording)
    loop.turn(session)
    assert service.asked == [None, None]


def hands_free_turn(loop: HandsFreeLoop) -> None:
    """Jedna tura do końca wypowiedzi Jarvisa (pierwsza zaczyna się od wake worda)."""
    while loop.step() is not HandsFreeState.SPEAKING:
        pass
    loop.step()


def test_wake_mode_starts_new_session_after_pause() -> None:
    clock, service = Clock(), Service("s1", "s1", TransientError("x"), "s2", "s2")
    loop = HandsFreeLoop(voice_loop(service, clock), lambda: None, lambda: None, lambda: None)
    for pause_s in (0, 60, LIMIT_S, 1, 1):  # trzecia tura po przerwie kończy się błędem usługi
        clock.now += pause_s
        hands_free_turn(loop)
    assert service.asked == [None, "s1", None, None, "s2"]


def test_chat_loop_starts_new_session_after_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    clock, service = Clock(), Service("s1", "s1", "s2")
    lines = iter([(0, "raz"), (LIMIT_S - 1, "dwa"), (LIMIT_S, "trzy"), (0, "koniec")])

    def fake_input(prompt: str) -> str:
        pause_s, line = next(lines)
        clock.now += pause_s
        return line

    monkeypatch.setattr("builtins.input", fake_input)
    cli._conversation(service, None, SessionIdle(30, clock))  # type: ignore[arg-type]
    assert service.asked == [None, "s1", None]


# --- limit z konfiguracji ---


def test_commands_use_configured_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.voice import stt

    limits: list[int] = []

    def fake_idle(idle_min: int) -> SessionIdle:
        limits.append(idle_min)
        return SessionIdle(idle_min)

    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    client = JarvisClient("http://127.0.0.1:8765", "token", transport)
    monkeypatch.setenv("JARVIS_SESSION_IDLE_MIN", "7")
    monkeypatch.setattr(cli, "SessionIdle", fake_idle)
    monkeypatch.setattr(cli, "make_client", lambda: client)
    settings = SimpleNamespace(
        tts_voice="glos", vad_silence_ms=800, voice_max_sentences=2, expand_words=("tak",)
    )
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(stt.Stt, "from_settings", lambda settings: SimpleNamespace(transcribe=None))

    assert cli.build_voice_loop(client).idle is not None
    assert CliRunner().invoke(cli.app, ["chat"], input="koniec\n").exit_code == 0
    assert limits == [7, 7]
