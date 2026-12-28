"""Testy trybu `jarvis voice --wake`: maszyna stanów i komenda, z atrapami."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest
from typer.testing import CliRunner

from jarvis import cli
from jarvis.client import ClientError, JarvisClient, TransientError
from jarvis.voice import handsfree, ptt, stt, tts, vad, wake
from jarvis.voice.handsfree import HandsFreeLoop, HandsFreeState, signal_tone
from jarvis.voice.stt import SAMPLE_RATE
from jarvis.voice.tts import Audio, TtsError
from jarvis.voice.vad import VadState
from jarvis.voice.wake import WakeWordError

SPEECH = Audio(b"\x01\x00" * 160, SAMPLE_RATE)
REPLY = {"session_id": "s1", "text": "Hej.", "outcome": "ok"}
S = HandsFreeState


class World:
    """Atrapy audio i usługi ze wspólnym dziennikiem zdarzeń; po `wakes` wezwaniach Ctrl+C."""

    def __init__(self, texts: list[str], wakes: int = 1) -> None:
        self.events: list[str] = []
        self.output: list[str] = []
        self.sessions: list[str | None] = []
        self._texts: Iterator[str] = iter(texts)
        self._wakes = wakes

    def wait_for_wake(self) -> None:
        self.events.append("wake")
        if self._wakes == 0:
            raise KeyboardInterrupt
        self._wakes -= 1

    def signal(self) -> None:
        self.events.append("signal")

    def start(self, on_block: Any = None) -> None:
        self.events.append("mic on")
        on_block(SPEECH.pcm)

    def stop(self) -> Audio:
        self.events.append("mic off")
        return SPEECH

    def transcribe(self, audio: Audio) -> str:
        self.events.append("stt")
        return next(self._texts)

    def chat(self, message: str, session_id: str | None) -> dict[str, Any]:
        self.events.append("chat")
        self.sessions.append(session_id)
        return dict(REPLY)

    def speak(self, text: str) -> None:
        self.events.append("speak")

    def loop(self, **overrides: Any) -> HandsFreeLoop:
        deps: dict[str, Any] = {
            "chat": self.chat,
            "transcribe": self.transcribe,
            "speak": self.speak,
            "recorder": self,
            "prompt": no_keyboard,
            "echo": self.output.append,
            "new_detector": lambda: SimpleNamespace(state=VadState.ENDED, feed=lambda pcm: True),
        }
        signal = overrides.pop("signal", self.signal)
        deps.update(overrides)
        return HandsFreeLoop(ptt.VoiceLoop(**deps), self.wait_for_wake, signal)


def no_keyboard(text: str) -> str:
    raise AssertionError("tryb --wake nie używa klawiatury")


TURN = ["wake", "signal", "mic on", "mic off", "stt", "chat", "speak"]


def test_states_of_full_turn() -> None:
    loop = World(["cześć"]).loop()
    assert loop.state is S.LISTENING
    states = [loop.step() for _ in range(5)]
    assert states == [S.SIGNAL, S.RECORDING, S.THINKING, S.SPEAKING, S.LISTENING]


def test_each_state_does_only_its_step() -> None:
    world = World(["cześć"])
    loop = world.loop()
    done: list[list[str]] = []
    for _ in range(5):
        before = len(world.events)
        loop.step()
        done.append(world.events[before:])
    assert done == [["wake"], ["signal"], ["mic on", "mic off"], ["stt", "chat"], ["speak"]]


def test_run_returns_to_listening_and_keeps_session() -> None:
    world = World(["raz", "dwa"], wakes=2)
    loop = world.loop()
    with pytest.raises(KeyboardInterrupt):
        loop.run()
    assert world.events == [*TURN, *TURN, "wake"]
    assert world.sessions == [None, "s1"]
    assert world.output[:2] == [handsfree.WAKE_INTRO_TEXT, handsfree.LISTENING_TEXT]


def test_nothing_heard_returns_to_listening_without_service() -> None:
    world = World([""])
    loop = world.loop()
    assert [loop.step() for _ in range(4)][-1] is S.LISTENING
    assert "chat" not in world.events
    assert "speak" not in world.events
    assert ptt.NOTHING_HEARD_TEXT in world.output


def test_signal_failure_still_records() -> None:
    def broken() -> None:
        raise TtsError("brak wyjścia")

    world = World(["cześć"])
    loop = world.loop(signal=broken)
    loop.step()
    assert loop.step() is S.RECORDING
    assert "brak wyjścia" in world.output


def test_speech_failure_returns_to_listening() -> None:
    def broken(text: str) -> None:
        raise TtsError("brak wyjścia")

    world = World(["cześć"])
    loop = world.loop(speak=broken)
    assert [loop.step() for _ in range(5)][-1] is S.LISTENING
    assert "brak wyjścia" in world.output


def test_service_error_ends_loop() -> None:
    def down(message: str, session_id: str | None) -> dict[str, Any]:
        raise ClientError("usługa padła")

    with pytest.raises(ClientError, match="usługa padła"):
        World(["cześć"]).loop(chat=down).run()


class FlakyChat:
    """Usługa z zaplanowanym przebiegiem: `True` to odpowiedź, `False` chwilowy błąd."""

    def __init__(self, *results: bool) -> None:
        self._results = iter(results)

    def __call__(self, message: str, session_id: str | None) -> dict[str, Any]:
        if next(self._results):
            return dict(REPLY)
        raise TransientError("usługa milczy")


def test_one_service_error_is_spoken_and_returns_to_listening() -> None:
    spoken: list[str] = []
    world = World(["cześć"])
    loop = world.loop(chat=FlakyChat(False), speak=spoken.append)
    states = [loop.step() for _ in range(5)]
    assert states == [S.SIGNAL, S.RECORDING, S.THINKING, S.SPEAKING, S.LISTENING]
    assert spoken == [handsfree.SERVICE_ERROR_TEXT]
    assert "usługa milczy" in world.output


def test_three_service_errors_in_a_row_end_loop() -> None:
    world = World(["a", "b", "c"], wakes=9)
    with pytest.raises(TransientError, match="usługa milczy"):
        world.loop(chat=FlakyChat(False, False, False)).run()
    assert world.events.count("wake") == 3
    assert world.events.count("speak") == 2  # po trzecim błędzie nie ma już zachęty do próby


def test_reply_resets_service_error_count() -> None:
    world = World(["a", "b", "c", "d", "e"], wakes=5)
    with pytest.raises(KeyboardInterrupt):  # 2 błędy, odpowiedź, 2 błędy: tryb działa dalej
        world.loop(chat=FlakyChat(False, False, True, False, False)).run()
    assert world.events.count("speak") == 5


def test_silence_does_not_reset_service_error_count() -> None:
    world = World(["a", "b", "", "c"], wakes=9)
    with pytest.raises(TransientError):
        world.loop(chat=FlakyChat(False, False, False)).run()
    assert world.events.count("wake") == 4


def test_session_survives_service_error() -> None:
    world = World(["a", "b", "c"], wakes=3)
    flaky = FlakyChat(True, False, True)

    def chat(message: str, session_id: str | None) -> dict[str, Any]:
        world.sessions.append(session_id)
        return flaky(message, session_id)

    with pytest.raises(KeyboardInterrupt):
        world.loop(chat=chat).run()
    assert world.sessions == [None, "s1", "s1"]


def test_signal_tone_is_short_and_audible() -> None:
    tone = signal_tone()
    samples = np.frombuffer(tone.pcm, dtype=np.int16)
    assert tone.duration_s == pytest.approx(handsfree.SIGNAL_S, abs=0.001)
    assert 5000 < np.abs(samples).max() < 32767
    assert abs(int(samples[0])) < 100 and abs(int(samples[-1])) < 500


# --- komenda i składanie zależności ---


def make_client() -> JarvisClient:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=REPLY))
    return JarvisClient("http://127.0.0.1:8765", "token", transport)


def test_wake_flag_runs_hands_free_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    world = World(["cześć"])
    monkeypatch.setattr(cli, "make_client", make_client)
    monkeypatch.setattr(cli, "build_hands_free_loop", lambda c: world.loop(chat=c.chat, echo=print))
    result = CliRunner().invoke(cli.app, ["voice", "--wake"])
    assert result.exit_code == 0, result.output  # Ctrl+C kończy bez błędu
    assert "Jarvis: Hej." in result.output
    assert world.events[-2:] == ["speak", "wake"]


def test_wake_command_exits_with_1_after_three_http_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    chats: list[str] = []

    def service(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        chats.append(request.url.path)
        return httpx.Response(503, json={"detail": "przeciążenie"})

    world = World(["a", "b", "c"], wakes=9)
    client = JarvisClient("http://127.0.0.1:8765", "token", httpx.MockTransport(service))
    monkeypatch.setattr(cli, "make_client", lambda: client)
    monkeypatch.setattr(cli, "build_hands_free_loop", lambda c: world.loop(chat=c.chat))
    result = CliRunner().invoke(cli.app, ["voice", "--wake"])
    assert result.exit_code == 1
    assert "przeciążenie" in result.stderr
    assert chats == ["/chat"] * 3


def test_wake_model_error_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(client: JarvisClient) -> HandsFreeLoop:
        raise WakeWordError("Nie można wczytać modelu wake word: brak")

    monkeypatch.setattr(cli, "make_client", make_client)
    monkeypatch.setattr(cli, "build_hands_free_loop", broken)
    result = CliRunner().invoke(cli.app, ["voice", "--wake"])
    assert result.exit_code == 1
    assert "Nie można wczytać modelu wake word" in result.stderr


def test_microphones_never_overlap_with_speech(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prawdziwe składanie z `cli`: przy każdym odtwarzaniu wszystkie mikrofony są zamknięte."""
    open_mics: list[bool] = []
    played_with: list[int] = []
    keep: list[bool] = []
    thresholds: list[float] = []

    class FakeRecorder:
        def __init__(self, keep_audio: bool = True) -> None:
            keep.append(keep_audio)

        def start(self, on_block: Any = None) -> None:
            if len(played_with) >= 2:  # druga runda nasłuchu: koniec testu
                raise KeyboardInterrupt
            open_mics.append(True)
            on_block(SPEECH.pcm)

        def stop(self) -> Audio:
            open_mics.clear()
            return SPEECH

    def wake_detector(threshold: float) -> Any:
        thresholds.append(threshold)
        return SimpleNamespace(feed=lambda pcm: True)

    settings = SimpleNamespace(vad_silence_ms=800, wake_threshold=0.7)
    fake_stt = SimpleNamespace(transcribe=lambda audio: "cześć")
    fake_tts = SimpleNamespace(synthesize=lambda text: SPEECH)
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(ptt, "SoundDeviceRecorder", FakeRecorder)
    monkeypatch.setattr(wake, "WakeWordDetector", wake_detector)
    monkeypatch.setattr(
        vad,
        "SpeechEndDetector",
        lambda ms: SimpleNamespace(state=VadState.ENDED, feed=lambda pcm: True),
    )
    monkeypatch.setattr(stt.Stt, "from_settings", lambda settings: fake_stt)
    monkeypatch.setattr(tts, "Tts", lambda: fake_tts)
    monkeypatch.setattr(tts, "play_sounddevice", lambda audio: played_with.append(len(open_mics)))

    with pytest.raises(KeyboardInterrupt):
        cli.build_hands_free_loop(make_client()).run()
    assert played_with == [0, 0]  # sygnał i odpowiedź
    assert thresholds == [0.7]
    assert sorted(keep) == [False, True]  # nasłuch nie zbiera nagrania
