"""Testy push-to-talk (`jarvis voice`) z atrapami: bez mikrofonu, modeli i usługi."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from jarvis import cli
from jarvis.client import SERVICE_DOWN_TEXT, ClientError, JarvisClient, TransientError
from jarvis.voice import ptt
from jarvis.voice.speech import speak_sentences
from jarvis.voice.stt import SAMPLE_RATE, Stt, SttError
from jarvis.voice.tts import Audio, TtsError
from jarvis.voice.vad import VadError, VadState

SPEECH = Audio(b"\x01\x00" * 160, SAMPLE_RATE)
SILENCE = Audio(b"", SAMPLE_RATE)


class FakeRecorder:
    """Nagrywanie z gotowymi nagraniami; zapisuje wywołania."""

    def __init__(self, recordings: list[Audio], blocks: list[bytes] | None = None) -> None:
        self._recordings = iter(recordings)
        self._blocks = blocks or []
        self.calls: list[str] = []

    def start(self, on_block: Callable[[bytes], None] | None = None) -> None:
        self.calls.append("start")
        if on_block is not None:
            for block in self._blocks:
                on_block(block)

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


def test_markdown_stays_on_screen_but_is_not_spoken() -> None:
    spoken: list[str] = []

    def synthesize(text: str) -> Audio:
        spoken.append(text)
        return SPEECH

    flow = Flow(
        keys=["", "", "koniec"],
        recordings=[SPEECH],
        texts=["co dziś?"],
        replies=[{"session_id": "s1", "text": "To **ważne**: [[Plan]]", "outcome": "ok"}],
    )
    flow.loop(speak=lambda text: speak_sentences(text, synthesize, lambda _: None)).run()

    assert spoken == ["To ważne: Plan"]
    assert "Jarvis: To **ważne**: [[Plan]]" in flow.output


LONG_REPLY = {"session_id": "s1", "text": "Raz. Dwa. Trzy. Cztery.", "outcome": "ok"}


def long_reply_flow(second: str, **overrides: Any) -> Flow:
    """Dwie tury: długa odpowiedź, potem wypowiedź `second`."""
    flow = Flow([""] * 4, [SPEECH] * 2, ["opowiedz", second], [LONG_REPLY, LONG_REPLY])
    assert flow.loop(**overrides).run() == "s1"
    return flow


def test_long_reply_is_cut_with_question_but_shown_in_full() -> None:
    flow = long_reply_flow("")
    assert [text for kind, text in flow.events if kind == "speak"] == ["Raz.\nDwa.\nRozwinąć?"]
    assert "Jarvis: Raz. Dwa. Trzy. Cztery." in flow.output


@pytest.mark.parametrize("word", ["tak", "Rozwiń!", "DALEJ.", "Tak, rozwiń."])
def test_expand_word_reads_rest_without_service(word: str) -> None:
    flow = long_reply_flow(word)
    assert flow.kinds().count("chat") == 1
    assert flow.events[-2] == ("speak", "Trzy.\nCztery.")


@pytest.mark.parametrize("text", ["nie", "Tak, a jaka jutro pogoda?", "taktyka"])
def test_other_text_is_normal_turn(text: str) -> None:
    flow = long_reply_flow(text)
    assert [payload for kind, payload in flow.events if kind == "chat"][1] == (text, "s1")


def test_other_text_drops_rest() -> None:
    flow = Flow(
        [""] * 6,
        [SPEECH] * 3,
        ["opowiedz", "nie", "tak"],
        [LONG_REPLY, *[{"session_id": "s1", "text": "Dobrze.", "outcome": "ok"}] * 2],
    )
    flow.loop().run()
    assert flow.kinds().count("chat") == 3


def test_limit_and_expand_words_are_configurable() -> None:
    flow = long_reply_flow("Czytaj dalej!", max_sentences=3, expand_words=("czytaj dalej",))
    assert [text for kind, text in flow.events if kind == "speak"] == [
        "Raz.\nDwa.\nTrzy.\nRozwinąć?",
        "Cztery.",
    ]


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


def test_recording_without_speech_skips_service() -> None:
    class NoSpeechModel:  # filtr VAD wyciął całe nagranie, więc nie ma fragmentów
        def transcribe(
            self, audio: Any, language: str, vad_filter: bool, hotwords: str | None
        ) -> tuple[list[Any], None]:
            return [], None

    recognizer = Stt(loader=lambda name, device, compute_type: NoSpeechModel())
    flow = Flow(["", ""], [SPEECH], [])
    flow.loop(transcribe=recognizer.transcribe).run()
    assert "chat" not in flow.kinds()
    assert "speak" not in flow.kinds()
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


# --- tryb --vad: koniec nagrania po ciszy ---

SECOND = b"\x01\x00" * SAMPLE_RATE


class FakeDetector:
    """Detektor kierowany listą stanów: jeden stan na każdy blok."""

    def __init__(self, states: list[VadState], speech_ms: int = 0) -> None:
        self.speech_ms = speech_ms
        self._states = iter(states)
        self.state = VadState.WAITING
        self.fed: list[bytes] = []

    def feed(self, pcm: bytes) -> bool:
        self.fed.append(pcm)
        self.state = next(self._states)
        return self.state is VadState.ENDED


def vad_loop(flow: Flow, blocks: int, *detectors: FakeDetector) -> ptt.VoiceLoop:
    """Pętla z VAD: mikrofon podaje sekundowe bloki, każde nagranie ma swój detektor."""
    flow.recorder._blocks = [SECOND] * blocks
    return flow.loop(new_detector=iter(detectors).__next__)


def test_vad_silence_ends_recording_without_second_key() -> None:
    detector = FakeDetector([VadState.WAITING, VadState.SPEAKING, VadState.PAUSE, VadState.ENDED])
    flow = Flow(["", "koniec"], [SPEECH], ["cześć"], [{"session_id": "s1", "text": "Hej."}])

    assert vad_loop(flow, 6, detector).run() == "s1"

    assert flow.kinds() == ["prompt", "stt", "chat", "speak", "prompt"]
    assert ("prompt", ptt.RECORDING_PROMPT) not in flow.events
    assert flow.events[1] == ("stt", SPEECH)
    assert detector.fed == [SECOND] * 4  # po końcu wypowiedzi nic więcej nie jest analizowane
    assert flow.recorder.calls == ["start", "stop"]
    assert flow.output[:2] == [ptt.VAD_INTRO_TEXT, ptt.VAD_RECORDING_TEXT]


def test_vad_uses_new_detector_for_each_recording() -> None:
    detectors = [FakeDetector([VadState.SPEAKING, VadState.ENDED]) for _ in range(2)]
    flow = Flow(
        ["", "", "koniec"], [SPEECH] * 2, ["a", "b"], [{"session_id": "s", "text": "ok"}] * 2
    )
    vad_loop(flow, 2, *detectors).run()
    assert [len(d.fed) for d in detectors] == [2, 2]
    assert flow.kinds().count("chat") == 2


def test_vad_no_speech_gives_up_and_skips_stt() -> None:
    limit = int(ptt.SPEECH_WAIT_S)
    detector = FakeDetector([VadState.WAITING] * (limit + 5))
    flow = Flow(["", "koniec"], [SPEECH], [])
    vad_loop(flow, limit + 5, detector).run()
    assert len(detector.fed) == limit
    assert flow.kinds() == ["prompt", "prompt"]
    assert ptt.NOTHING_HEARD_TEXT in flow.output
    assert flow.recorder.calls == ["start", "stop"]


def test_vad_long_speech_is_not_cut_by_waiting_limit() -> None:
    length = int(ptt.SPEECH_WAIT_S) * 3
    detector = FakeDetector([VadState.SPEAKING] * (length - 1) + [VadState.ENDED])
    flow = Flow([""], [SPEECH], ["długo"], [{"session_id": "s", "text": "ok"}])
    vad_loop(flow, length, detector).run()
    assert len(detector.fed) == length
    assert "chat" in flow.kinds()


def test_vad_endless_noise_ends_at_recording_limit() -> None:
    limit = int(ptt.MAX_RECORDING_S)
    detector = FakeDetector([VadState.SPEAKING] * (limit + 5))
    flow = Flow([""], [SPEECH], ["szum"], [{"session_id": "s", "text": "ok"}])
    vad_loop(flow, limit + 5, detector).run()
    assert len(detector.fed) == limit
    assert "stt" in flow.kinds()  # nagranie nie przepada
    assert flow.recorder.calls == ["start", "stop"]


W, SPEAK, END = VadState.WAITING, VadState.SPEAKING, VadState.ENDED


def test_record_skips_short_fragment_and_trims_leading_audio() -> None:
    audio = Audio(b"".join(bytes([i, 0]) * SAMPLE_RATE for i in range(8)), SAMPLE_RATE)
    noise = FakeDetector([W, SPEAK, END], speech_ms=399)
    speech = FakeDetector([W, W, SPEAK, END], speech_ms=400)
    loop = vad_loop(Flow([], [audio], []), 8, noise, speech)
    recorded = loop.record(wait_s=60, min_speech_ms=400)
    # Mowa zaczyna się w 5. sekundzie; zostaje sekunda sprzed niej.
    assert recorded.pcm == audio.pcm[4 * ptt.BYTES_PER_S :]


def test_record_ends_on_accepted_short_fragment() -> None:
    audio = Audio(b"".join(bytes([i, 0]) * SAMPLE_RATE for i in range(8)), SAMPLE_RATE)
    detectors = [FakeDetector([W, W, SPEAK, END], speech_ms=100) for _ in range(2)]
    flow = Flow([], [audio], [])
    loop = vad_loop(flow, 8, *detectors)
    flow.recorder._blocks = [audio.pcm[i * ptt.BYTES_PER_S :][: ptt.BYTES_PER_S] for i in range(8)]
    offered: list[bytes] = []

    def second(fragment: Audio) -> bool:
        offered.append(fragment.pcm)
        assert flow.recorder.calls == ["start"]  # mikrofon nadal otwarty
        return len(offered) == 2

    recorded = loop.record(wait_s=60, min_speech_ms=250, accept_short=second)
    # Każdy fragment: sekunda sprzed mowy i dwie sekundy do końca wypowiedzi.
    second_len = ptt.BYTES_PER_S
    assert offered == [audio.pcm[second_len : 4 * second_len], audio.pcm[5 * second_len :]]
    assert recorded.pcm == audio.pcm[5 * second_len :]


def test_record_short_fragments_do_not_extend_waiting() -> None:
    noises = [FakeDetector([SPEAK, END], speech_ms=100) for _ in range(9)]
    flow = Flow([], [SPEECH], [])
    recorded = vad_loop(flow, 18, *noises).record(wait_s=6, min_speech_ms=400)
    assert recorded.pcm == b""
    assert [len(d.fed) for d in noises] == [2, 2, 2, 0, 0, 0, 0, 0, 0]


def test_recording_limit_counts_from_speech_start() -> None:
    wait, limit = 200, int(ptt.MAX_RECORDING_S)
    detector = FakeDetector([W] * wait + [SPEAK] * (limit + 5))
    vad_loop(Flow([], [SPEECH], []), wait + limit + 5, detector).record(wait_s=300)
    assert len(detector.fed) == wait + limit


def test_vad_stalled_microphone_raises_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ptt, "BLOCK_TIMEOUT_S", 0.01)
    flow = Flow([""], [SPEECH], [])
    with pytest.raises(ptt.MicrophoneError, match="przestał przesyłać"):
        vad_loop(flow, 1, FakeDetector([VadState.SPEAKING])).run()
    assert flow.recorder.calls == ["start", "stop"]


def test_vad_detector_error_closes_microphone() -> None:
    flow = Flow([""], [SPEECH], [])
    with pytest.raises(StopIteration):
        vad_loop(flow, 1, FakeDetector([])).run()
    assert flow.recorder.calls == ["start", "stop"]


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


def test_recorder_passes_blocks_on() -> None:
    sd = FakeSd()
    recorder = ptt.SoundDeviceRecorder(sd=sd)
    seen: list[bytes] = []
    recorder.start(seen.append)
    sd.streams[0].callback(b"\x01\x00", 1, None, None)
    sd.streams[0].callback(b"\x02\x00", 1, None, None)
    assert seen == [b"\x01\x00", b"\x02\x00"]
    assert recorder.stop().pcm == b"\x01\x00\x02\x00"


def test_recorder_can_pass_blocks_without_keeping_them() -> None:
    sd = FakeSd()
    recorder = ptt.SoundDeviceRecorder(sd=sd, keep_audio=False)
    blocks: list[bytes] = []
    recorder.start(blocks.append)
    sd.streams[0].callback(b"\x01\x00", 1, None, None)
    sd.streams[0].callback(b"\x02\x00", 1, None, None)
    assert recorder.stop() == SILENCE
    assert blocks == [b"\x01\x00", b"\x02\x00"]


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


@pytest.mark.parametrize(
    ("error", "raised"),
    [(FakePortAudioError("Device busy"), ptt.MicrophoneError), (KeyboardInterrupt(), None)],
)
def test_recorder_closes_stream_when_start_fails(
    monkeypatch: pytest.MonkeyPatch, error: BaseException, raised: type[BaseException] | None
) -> None:
    def broken(stream: FakeStream) -> None:
        raise error

    monkeypatch.setattr(FakeStream, "start", broken)
    sd = FakeSd()
    recorder = ptt.SoundDeviceRecorder(sd=sd)
    with pytest.raises(raised or type(error)):
        recorder.start()
    assert sd.streams[0].state == ["close"]
    assert recorder.stop().pcm == b""  # nie rusza zamkniętego strumienia
    assert sd.streams[0].state == ["close"]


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
            cli, "build_voice_loop", lambda c, vad: flow.loop(chat=c.chat, echo=print, **kw)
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
    body = json.loads(requests[1].content)
    assert (body["source"], body["mode"]) == ("voice", "voice")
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


@pytest.mark.parametrize(("args", "expected"), [(["voice"], False), (["voice", "--vad"], True)])
def test_voice_command_passes_vad_flag(
    monkeypatch: pytest.MonkeyPatch, args: list[str], expected: bool
) -> None:
    seen: list[bool] = []

    def build(client: JarvisClient, vad: bool) -> ptt.VoiceLoop:
        seen.append(vad)
        return Flow([], [], []).loop()

    client = JarvisClient(BASE_URL, TOKEN, httpx.MockTransport(service))
    monkeypatch.setattr(cli, "make_client", lambda: client)
    monkeypatch.setattr(cli, "build_voice_loop", build)
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert seen == [expected]


def test_voice_command_vad_error(install) -> None:
    def broken() -> FakeDetector:
        raise VadError("Nie można wczytać modelu wykrywania mowy: brak")

    flow = install(service, Flow([""], [], []), new_detector=broken)
    result = CliRunner().invoke(cli.app, ["voice", "--vad"])
    assert result.exit_code == 1
    assert "Nie można wczytać modelu wykrywania mowy" in result.stderr
    assert flow.recorder.calls == []  # model wczytany przed otwarciem mikrofonu


def test_build_voice_loop_vad_uses_configured_silence(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from jarvis.voice import stt, vad

    limits: list[int] = []
    settings = SimpleNamespace(
        tts_voice="glos", vad_silence_ms=1234, voice_max_sentences=2, expand_words=("tak",)
    )
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(stt.Stt, "from_settings", lambda settings: SimpleNamespace(transcribe=None))
    monkeypatch.setattr(vad, "SpeechEndDetector", limits.append)
    client = JarvisClient(BASE_URL, TOKEN, httpx.MockTransport(service))

    assert cli.build_voice_loop(client).new_detector is None
    new_detector = cli.build_voice_loop(client, vad=True).new_detector
    assert new_detector is not None
    new_detector()
    new_detector()
    assert limits == [1234, 1234]


def test_build_voice_loop_wires_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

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

    settings = SimpleNamespace(tts_voice="glos", voice_max_sentences=3, expand_words=("jeszcze",))
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(stt, "Stt", FakeStt)
    client = JarvisClient(BASE_URL, TOKEN, httpx.MockTransport(service))
    loop = cli.build_voice_loop(client)
    assert seen == [settings]
    assert loop.transcribe(SPEECH) == "ok"
    assert loop.chat("hej", None)["text"] == "Dzień dobry."
    assert isinstance(loop.recorder, ptt.SoundDeviceRecorder)
    assert (loop.max_sentences, loop.expand_words) == (3, ("jeszcze",))


def test_client_health() -> None:
    client = JarvisClient(BASE_URL, TOKEN, httpx.MockTransport(service))
    assert client.health() == {"status": "ok"}


@pytest.mark.parametrize(
    ("failure", "transient"),
    [
        (httpx.ConnectError("x"), True),
        (httpx.ReadTimeout("x"), True),
        (httpx.ReadError("x"), True),
        (500, True),
        (503, True),
        (401, False),
        (422, False),
    ],
)
def test_client_marks_only_temporary_errors_as_transient(
    failure: Exception | int, transient: bool
) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        if isinstance(failure, int):
            return httpx.Response(failure)
        raise failure

    client = JarvisClient(BASE_URL, TOKEN, httpx.MockTransport(broken))
    with pytest.raises(ClientError) as caught:
        client.chat("hej")
    assert isinstance(caught.value, TransientError) is transient
