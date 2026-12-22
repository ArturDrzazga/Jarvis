"""Testy push-to-talk (`jarvis voice`) z atrapami: bez mikrofonu, modeli i usługi."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from jarvis import cli
from jarvis.client import SERVICE_DOWN_TEXT, ClientError, JarvisClient
from jarvis.voice import ptt
from jarvis.voice.stt import SAMPLE_RATE, SttError
from jarvis.voice.tts import Audio, TtsError

SPEECH = Audio(b"\x01\x00" * 160, SAMPLE_RATE)
SILENCE = Audio(b"", SAMPLE_RATE)


class FakeRecorder:
    """Nagrywanie z gotowymi nagraniami; zapisuje wywołania."""

    def __init__(self, recordings: list[Audio]) -> None:
        self._recordings = iter(recordings)
        self.calls: list[str] = []

    def start(self) -> None:
        self.calls.append("start")

    def stop(self) -> Audio:
        self.calls.append("stop")
        return next(self._recordings)


class Flow:
    """Atrapy zależności pętli z jednym dziennikiem zdarzeń (kolejność kroków)."""

    def __init__(
        self,
        keys: list[str],
        recordings: list[Audio],
        texts: list[str],
        replies: list[dict[str, Any]] | None = None,
    ) -> None:
        self.events: list[tuple[str, Any]] = []
        self.output: list[str] = []
        self._keys: Iterator[str] = iter(keys)
        self._texts = iter(texts)
        self._replies = iter(replies or [])
        self.recorder = FakeRecorder(recordings)

    def prompt(self, text: str) -> str:
        self.events.append(("prompt", text))
        try:
            return next(self._keys)
        except StopIteration:
            raise EOFError from None

    def transcribe(self, audio: Audio) -> str:
        self.events.append(("stt", audio))
        return next(self._texts)

    def chat(self, message: str, session_id: str | None) -> dict[str, Any]:
        self.events.append(("chat", (message, session_id)))
        return next(self._replies)

    def speak(self, text: str) -> None:
        self.events.append(("speak", text))

    def loop(self, **overrides: Any) -> ptt.VoiceLoop:
        deps: dict[str, Any] = {
            "chat": self.chat,
            "transcribe": self.transcribe,
            "speak": self.speak,
            "recorder": self.recorder,
            "prompt": self.prompt,
            "echo": self.output.append,
        }
        deps.update(overrides)
        return ptt.VoiceLoop(**deps)

    def kinds(self) -> list[str]:
        return [kind for kind, _ in self.events]


def test_turn_order_record_stt_chat_speak() -> None:
    flow = Flow(
        keys=["", "", "koniec"],
        recordings=[SPEECH],
        texts=["utwórz zadanie"],
        replies=[{"session_id": "s1", "text": "Utworzyłem zadanie.", "outcome": "ok"}],
    )
    session = flow.loop().run()

    assert session == "s1"
    assert flow.kinds() == ["prompt", "prompt", "stt", "chat", "speak", "prompt"]
    assert flow.events[1] == ("prompt", ptt.RECORDING_PROMPT)
    assert flow.events[2] == ("stt", SPEECH)
    assert flow.events[3] == ("chat", ("utwórz zadanie", None))
    assert flow.events[4] == ("speak", "Utworzyłem zadanie.")
    assert flow.recorder.calls == ["start", "stop"]
    assert "Ty: utwórz zadanie" in flow.output
    assert "Jarvis: Utworzyłem zadanie." in flow.output


def test_session_carries_over_between_turns() -> None:
    flow = Flow(
        keys=["", "", "", "", "q"],
        recordings=[SPEECH, SPEECH],
        texts=["pierwsze", "drugie"],
        replies=[
            {"session_id": "s1", "text": "a", "outcome": "ok"},
            {"session_id": "s1", "text": "b", "outcome": "ok"},
        ],
    )
    assert flow.loop().run("s0") == "s1"
    chats = [payload for kind, payload in flow.events if kind == "chat"]
    assert chats == [("pierwsze", "s0"), ("drugie", "s1")]


def test_reply_without_session_keeps_previous() -> None:
    flow = Flow(["", ""], [SPEECH], ["x"], [{"session_id": None, "text": "ok", "outcome": "ok"}])
    assert flow.loop().turn("s7") == "s7"


@pytest.mark.parametrize("text", ["", "   "])
def test_nothing_heard_skips_service(text: str) -> None:
    flow = Flow(["", ""], [SPEECH], [text])
    assert flow.loop().run() is None
    assert "chat" not in flow.kinds()
    assert ptt.NOTHING_HEARD_TEXT in flow.output


def test_empty_recording_skips_stt_and_service() -> None:
    flow = Flow(["", ""], [SILENCE], [])
    flow.loop().run()
    assert "stt" not in flow.kinds()
    assert "chat" not in flow.kinds()
    assert ptt.NOTHING_HEARD_TEXT in flow.output


@pytest.mark.parametrize("word", ["koniec", "KONIEC ", "exit", "quit", "q"])
def test_exit_words_end_without_recording(word: str) -> None:
    flow = Flow([word], [], [])
    flow.loop().run()
    assert flow.recorder.calls == []


def test_eof_while_idle_ends() -> None:
    flow = Flow([], [], [])
    assert flow.loop().run("s1") == "s1"
    assert flow.recorder.calls == []


def test_eof_while_recording_still_finishes_turn() -> None:
    flow = Flow([""], [SPEECH], ["tekst"], [{"session_id": "s", "text": "t", "outcome": "ok"}])
    flow.loop().run()
    assert flow.recorder.calls == ["start", "stop"]
    assert "speak" in flow.kinds()


def test_interrupt_while_recording_closes_microphone() -> None:
    flow = Flow([], [SPEECH], [])

    def interrupt(text: str) -> str:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        flow.loop(prompt=interrupt).turn(None)
    assert flow.recorder.calls == ["start", "stop"]


def test_service_error_propagates() -> None:
    flow = Flow(["", ""], [SPEECH], ["tekst"])

    def down(message: str, session_id: str | None) -> dict[str, Any]:
        raise ClientError(SERVICE_DOWN_TEXT)

    with pytest.raises(ClientError, match="jarvis serve"):
        flow.loop(chat=down).run()


def test_tts_error_is_reported_and_loop_continues() -> None:
    flow = Flow(
        ["", "", "", "", "koniec"],
        [SPEECH, SPEECH],
        ["raz", "dwa"],
        [{"session_id": "s", "text": "a", "outcome": "ok"}] * 2,
    )

    def broken(text: str) -> None:
        raise TtsError("Nie można odtworzyć dźwięku: brak wyjścia")

    flow.loop(speak=broken).run()
    assert flow.output.count("Nie można odtworzyć dźwięku: brak wyjścia") == 2
    assert [k for k in flow.kinds() if k == "chat"] == ["chat", "chat"]


# --- SoundDeviceRecorder z atrapą modułu sounddevice ---


class FakePortAudioError(Exception):
    pass


class FakeStream:
    def __init__(self, callback: Callable[..., None], **kwargs: Any) -> None:
        self.callback = callback
        self.kwargs = kwargs
        self.state: list[str] = []

    def start(self) -> None:
        self.state.append("start")

    def stop(self) -> None:
        self.state.append("stop")

    def close(self) -> None:
        self.state.append("close")


class FakeSd:
    PortAudioError = FakePortAudioError

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.streams: list[FakeStream] = []

    def RawInputStream(self, **kwargs: Any) -> FakeStream:  # noqa: N802 - nazwa z sounddevice
        if self.fail:
            raise FakePortAudioError("Error querying device -1")
        stream = FakeStream(**kwargs)
        self.streams.append(stream)
        return stream


def test_recorder_collects_blocks() -> None:
    sd = FakeSd()
    recorder = ptt.SoundDeviceRecorder(sd=sd)
    recorder.start()
    stream = sd.streams[0]
    assert stream.kwargs == {"samplerate": SAMPLE_RATE, "channels": 1, "dtype": "int16"}
    stream.callback(b"\x01\x00\x02\x00", 2, None, None)
    stream.callback(b"\x03\x00", 1, None, None)
    audio = recorder.stop()
    assert audio == Audio(b"\x01\x00\x02\x00\x03\x00", SAMPLE_RATE)
    assert stream.state == ["start", "stop", "close"]


def test_recorder_starts_fresh_each_time() -> None:
    sd = FakeSd()
    recorder = ptt.SoundDeviceRecorder(sd=sd)
    recorder.start()
    sd.streams[0].callback(b"\x01\x00", 1, None, None)
    recorder.stop()
    recorder.start()
    assert recorder.stop().pcm == b""


def test_recorder_without_microphone_gives_polish_message() -> None:
    recorder = ptt.SoundDeviceRecorder(sd=FakeSd(fail=True))
    with pytest.raises(ptt.MicrophoneError, match="Nie znaleziono mikrofonu"):
        recorder.start()
    assert recorder.stop().pcm == b""


def test_recorder_without_portaudio_gives_polish_message(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "sounddevice":
            raise OSError("PortAudio library not found")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ptt.MicrophoneError, match="Nie znaleziono mikrofonu"):
        ptt.SoundDeviceRecorder().start()


# --- komenda `jarvis voice` ---

TOKEN = "sekretny-token"
BASE_URL = "http://127.0.0.1:8765"


@pytest.fixture
def requests() -> list[httpx.Request]:
    return []


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch, requests: list[httpx.Request]) -> Callable[..., Flow]:
    """Podmień klienta (atrapa HTTP) i pętlę głosową (atrapy audio) w CLI."""

    def setup(handler: Callable[[httpx.Request], httpx.Response], flow: Flow, **kw: Any) -> Flow:
        def recording(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        client = JarvisClient(BASE_URL, TOKEN, httpx.MockTransport(recording))
        monkeypatch.setattr(cli, "make_client", lambda: client)
        monkeypatch.setattr(
            cli, "build_voice_loop", lambda c: flow.loop(chat=c.chat, echo=print, **kw)
        )
        return flow

    return setup


def service(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/health":
        return httpx.Response(200, json={"status": "ok"})
    return httpx.Response(200, json={"session_id": "s1", "text": "Dzień dobry.", "outcome": "ok"})


def test_voice_command_full_flow(install, requests) -> None:
    flow = install(service, Flow(["", "", "koniec"], [SPEECH], ["cześć"]))
    result = CliRunner().invoke(cli.app, ["voice"])
    assert result.exit_code == 0, result.output
    assert [r.url.path for r in requests] == ["/health", "/chat"]
    assert ("speak", "Dzień dobry.") in flow.events
    assert "Jarvis: Dzień dobry." in result.output


def test_voice_command_service_down(install) -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    flow = install(refused, Flow(["", ""], [SPEECH], ["x"]))
    result = CliRunner().invoke(cli.app, ["voice"])
    assert result.exit_code == 1
    assert SERVICE_DOWN_TEXT in result.stderr
    assert flow.recorder.calls == []  # usługa sprawdzona przed nagraniem


def test_voice_command_no_microphone(install) -> None:
    recorder = ptt.SoundDeviceRecorder(sd=FakeSd(fail=True))
    install(service, Flow([""], [], []), recorder=recorder)
    result = CliRunner().invoke(cli.app, ["voice"])
    assert result.exit_code == 1
    assert "Nie znaleziono mikrofonu" in result.stderr


def test_voice_command_stt_error(install) -> None:
    def broken(audio: Audio) -> str:
        raise SttError("Nie można wczytać modelu rozpoznawania mowy 'small'")

    install(service, Flow(["", ""], [SPEECH], []), transcribe=broken)
    result = CliRunner().invoke(cli.app, ["voice"])
    assert result.exit_code == 1
    assert "Nie można wczytać modelu" in result.stderr


def test_voice_command_ctrl_c_exits_cleanly(install) -> None:
    def interrupt(text: str) -> str:
        raise KeyboardInterrupt

    install(service, Flow([], [], []), prompt=interrupt)
    result = CliRunner().invoke(cli.app, ["voice"])
    assert result.exit_code == 0


def test_build_voice_loop_wires_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.config import Settings
    from jarvis.voice import stt

    seen: list[Settings] = []

    class FakeStt:
        @classmethod
        def from_settings(cls, settings: Settings) -> FakeStt:
            seen.append(settings)
            return cls()

        def transcribe(self, audio: Audio) -> str:
            return "ok"

    settings = object()
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(stt, "Stt", FakeStt)
    client = JarvisClient(BASE_URL, TOKEN, httpx.MockTransport(service))
    loop = cli.build_voice_loop(client)
    assert seen == [settings]
    assert loop.transcribe(SPEECH) == "ok"
    assert loop.chat("hej", None)["text"] == "Dzień dobry."
    assert isinstance(loop.recorder, ptt.SoundDeviceRecorder)


def test_client_health() -> None:
    client = JarvisClient(BASE_URL, TOKEN, httpx.MockTransport(service))
    assert client.health() == {"status": "ok"}
