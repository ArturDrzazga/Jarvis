"""Testy trybu `jarvis voice --wake`: maszyna stanów i komenda, z atrapami."""

from __future__ import annotations

import time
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
from jarvis.voice.vad import FRAME_BYTES, FRAME_MS, SpeechEndDetector, VadState
from jarvis.voice.wake import WakeWordError

SPEECH = Audio(b"\x01\x00" * 160, SAMPLE_RATE)
REPLY = {"session_id": "s1", "text": "Hej.", "outcome": "ok"}
S = HandsFreeState


class FakeDetector:
    """Blok z dźwiękiem to cała wypowiedź, blok zer to cisza."""

    speech_ms = 1000
    state = VadState.WAITING

    def feed(self, pcm: bytes) -> bool:
        if any(pcm):
            self.state = VadState.ENDED
        return self.state is VadState.ENDED


class World:
    """Atrapy audio i usługi ze wspólnym dziennikiem zdarzeń; po `wakes` wezwaniach Ctrl+C.

    `texts` to kolejne wypowiedzi; `None` i koniec listy oznaczają ciszę aż do zaśnięcia.
    """

    def __init__(self, texts: list[str | None], wakes: int = 1, command: str = "") -> None:
        self.events: list[str] = []
        self.output: list[str] = []
        self.sessions: list[str | None] = []
        self.now = 0.0
        self._texts: Iterator[str | None] = iter(texts)
        self._text = ""
        self._wakes = wakes
        self._command = command  # treść wypowiedziana razem z wake wordem

    def wait_for_wake(self) -> str:
        self.events.append("wake")
        if self._wakes == 0:
            raise KeyboardInterrupt
        self._wakes -= 1
        return self._command

    def signal(self) -> None:
        self.events.append("signal")

    def sleep_signal(self) -> None:
        self.events.append("sleep")

    def start(self, on_block: Any = None) -> None:
        self.events.append("mic on")
        text = next(self._texts, None)
        if text is None:
            on_block(bytes(60 * ptt.BYTES_PER_S))
        else:
            self._text = text
            on_block(SPEECH.pcm)

    def stop(self) -> Audio:
        self.events.append("mic off")
        return SPEECH

    def transcribe(self, audio: Audio) -> str:
        self.events.append("stt")
        return self._text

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
            "new_detector": FakeDetector,
        }
        signal = overrides.pop("signal", self.signal)
        sleep_signal = overrides.pop("sleep_signal", self.sleep_signal)
        deps.update(overrides)
        return HandsFreeLoop(
            ptt.VoiceLoop(**deps),
            self.wait_for_wake,
            signal,
            sleep_signal,
            clock=lambda: self.now,
        )


def no_keyboard(text: str) -> str:
    raise AssertionError("tryb --wake nie używa klawiatury")


TURN = ["mic on", "mic off", "stt", "chat", "speak"]
SILENCE = ["mic on", "mic off", "sleep"]


def test_states_of_full_turn() -> None:
    loop = World(["cześć"]).loop()
    assert loop.state is S.LISTENING
    states = [loop.step() for _ in range(5)]
    assert states == [S.SIGNAL, S.RECORDING, S.THINKING, S.SPEAKING, S.RECORDING]


def test_each_state_does_only_its_step() -> None:
    world = World(["cześć"])
    loop = world.loop()
    done: list[list[str]] = []
    for _ in range(5):
        before = len(world.events)
        loop.step()
        done.append(world.events[before:])
    assert done == [["wake"], ["signal"], ["mic on", "mic off"], ["stt", "chat"], ["speak"]]


def test_next_utterance_after_reply_needs_no_wake_word() -> None:
    world = World(["raz", "dwa", "trzy"])
    with pytest.raises(KeyboardInterrupt):
        world.loop().run()
    assert world.events == ["wake", "signal", *TURN, *TURN, *TURN, *SILENCE, "wake"]
    assert world.sessions == [None, "s1", "s1"]


def test_command_said_with_name_is_first_utterance() -> None:
    world = World(["dwa"], command="jaka jutro pogoda")
    messages: list[str] = []

    def chat(message: str, session_id: str | None) -> dict[str, Any]:
        messages.append(message)
        return world.chat(message, session_id)

    with pytest.raises(KeyboardInterrupt):
        world.loop(chat=chat).run()
    assert messages == ["jaka jutro pogoda", "dwa"]
    assert "Ty: jaka jutro pogoda" in world.output
    # Bez sygnału i nagrania; po odpowiedzi rozmowa trwa jak zwykle.
    assert world.events == ["wake", "chat", "speak", *TURN, *SILENCE, "wake"]


def test_sleep_command_said_with_name_puts_back_to_sleep() -> None:
    world = World([], command="kończymy")
    with pytest.raises(KeyboardInterrupt):
        world.loop().run()
    assert world.events == ["wake", "speak", "sleep", "wake"]


def test_silence_puts_to_sleep_and_session_survives() -> None:
    world = World(["raz", None, "dwa"], wakes=2)
    loop = world.loop()
    with pytest.raises(KeyboardInterrupt):
        loop.run()
    awake = ["wake", "signal", *TURN, *SILENCE]
    assert world.events == [*awake, *awake, "wake"]
    assert world.sessions == [None, "s1"]
    assert world.output[:2] == [handsfree.WAKE_INTRO_TEXT, "Czekam na „Jarvis”…"]


@pytest.mark.parametrize(
    "command",
    ["kończymy", "Kończymy.", "KOŃCZYMY!", "„Kończymy”?", "Jarvis, kończymy", "Dżarwis: konczymy…"],
)
def test_sleep_command_is_answered_locally(command: str) -> None:
    spoken: list[str] = []
    world = World(["raz", command, "dwa"], wakes=2)
    with pytest.raises(KeyboardInterrupt):
        world.loop(speak=spoken.append).run()
    assert spoken == ["Hej.", handsfree.SLEEP_REPLY_TEXT, "Hej."]
    assert world.events.count("chat") == 2
    assert world.sessions == [None, "s1"]  # po śnie ta sama rozmowa
    after_command = world.events[world.events.index("chat") + 1 :]
    assert after_command[:5] == ["mic on", "mic off", "stt", "sleep", "wake"]


@pytest.mark.parametrize(
    "text", ["Nie kończymy", "kończymy projekt", "Jarvis", "Kiedy kończymy?", "Śpij.", ""]
)
def test_other_texts_are_not_sleep_command(text: str) -> None:
    assert not handsfree.is_sleep_command(text)


def test_word_outside_list_goes_to_service() -> None:
    world = World(["Śpij.", "Jarvis, śpij!"])
    with pytest.raises(KeyboardInterrupt):
        world.loop().run()
    assert world.events == ["wake", "signal", *TURN, *TURN, *SILENCE, "wake"]


def test_sleep_words_are_configurable() -> None:
    world = World(["Kończymy.", "Jarvis, do widzenia!"])
    loop = world.loop()
    loop.sleep_words = ("śpij", "Do widzenia")
    with pytest.raises(KeyboardInterrupt):
        loop.run()
    heard = ["mic on", "mic off", "stt"]
    assert world.events == ["wake", "signal", *TURN, *heard, "speak", "sleep", "wake"]


def awake_loop(world: World, **overrides: Any) -> HandsFreeLoop:
    """Pętla tuż po wybudzeniu, z zapisem limitów czekania na mowę w `world.waits`."""
    loop = world.loop(**overrides)
    waits: list[float] = []
    record = loop.voice.record

    def spy(wait_s: float, *args: Any) -> Audio:
        waits.append(wait_s)
        return record(wait_s, *args)

    loop.voice.record = spy  # type: ignore[method-assign]
    world.waits = waits  # type: ignore[attr-defined]
    loop.step()
    assert loop.step() is S.RECORDING
    return loop


def test_empty_text_does_not_extend_awake_time() -> None:
    world = World(["", "", "cześć"])
    loop = awake_loop(world)
    world.now = 25
    assert [loop.step(), loop.step()] == [S.THINKING, S.RECORDING]
    world.now = 59
    assert [loop.step(), loop.step()] == [S.THINKING, S.RECORDING]
    assert world.waits == [35, 1]  # type: ignore[attr-defined]
    world.now = 60
    assert [loop.step(), loop.step()] == [S.SLEEP, S.LISTENING]
    assert "chat" not in world.events


def test_awake_time_restarts_after_reply_is_spoken() -> None:
    world = World(["cześć"])

    def slow_speech(text: str) -> None:
        world.now += 100

    loop = awake_loop(world, speak=slow_speech)
    world.now = 50
    assert [loop.step() for _ in range(3)] == [S.THINKING, S.SPEAKING, S.RECORDING]
    loop.step()
    assert world.waits == [10, 60]  # type: ignore[attr-defined]


def test_short_noise_is_ignored_without_extending_awake_time() -> None:
    """Prawdziwy detektor: krótkie trzaski co sekundę przez minutę kończą się snem."""

    def sound(ms: int) -> bytes:
        return b"\x01\x00" * (FRAME_BYTES // 2) * (ms // FRAME_MS)

    blocks = 0

    class NoisyRoom(World):
        def start(self, on_block: Any = None) -> None:
            nonlocal blocks
            self.events.append("mic on")
            for _ in range(60):
                for block in (sound(handsfree.MIN_SPEECH_MS - 1), bytes(FRAME_BYTES * 30)):
                    on_block(block)
                    blocks += 1

    world = NoisyRoom([])
    loop = awake_loop(
        world,
        new_detector=lambda: SpeechEndDetector(800, model=lambda frame: float(frame.any())),
    )
    assert [loop.step(), loop.step()] == [S.SLEEP, S.LISTENING]
    assert blocks == 120
    # Krótkie dźwięki trafiają tylko do STT (szukanie słowa kończącego), przy otwartym mikrofonie.
    assert "stt" in world.events
    without_stt = [event for event in world.events if event != "stt"]
    assert without_stt == ["wake", "signal", "mic on", "mic off", "sleep"]


def spoken_word(ms: int, text: str) -> tuple[World, HandsFreeLoop]:
    """Wybudzona pętla z prawdziwym detektorem i jednym słowem o długości `ms`, potem cisza."""

    class OneWord(World):
        def start(self, on_block: Any = None) -> None:
            self.events.append("mic on")
            self._text = text
            on_block(b"\x01\x00" * (FRAME_BYTES // 2) * (ms // FRAME_MS))
            on_block(bytes(FRAME_BYTES * 30))
            on_block(bytes(60 * ptt.BYTES_PER_S))

    world = OneWord([])
    loop = awake_loop(
        world,
        new_detector=lambda: SpeechEndDetector(800, model=lambda frame: float(frame.any())),
    )
    return world, loop


@pytest.mark.parametrize("ms", [FRAME_MS, 224, 256, 400, 1000])
def test_sleep_command_works_at_any_length(ms: int) -> None:
    world, loop = spoken_word(ms, "Kończymy.")
    states = [loop.step()]
    while states[-1] is not S.LISTENING:
        states.append(loop.step())
    assert states[-3:] == [S.SPEAKING, S.SLEEP, S.LISTENING]
    assert world.output.count("Ty: Kończymy.") == 1
    assert "chat" not in world.events
    assert world.events[-2:] == ["speak", "sleep"]


@pytest.mark.parametrize(("ms", "heard"), [(224, False), (256, True)])
def test_short_word_threshold_is_250_ms(ms: int, heard: bool) -> None:
    assert handsfree.MIN_SPEECH_MS == 250
    world, loop = spoken_word(ms, "Tak.")
    assert loop.step() is (S.THINKING if heard else S.SLEEP)
    if heard:
        loop.step()
    assert ("Ty: Tak." in world.output) is heard
    assert ("chat" in world.events) is heard


LONG_REPLY = {"session_id": "s1", "text": "Raz. Dwa. Trzy. Cztery.", "outcome": "ok"}


def long_chat(world: World) -> Any:
    """Usługa z odpowiedzią dłuższą niż limit mówienia."""

    def chat(message: str, session_id: str | None) -> dict[str, Any]:
        world.chat(message, session_id)
        return dict(LONG_REPLY)

    return chat


def test_rest_of_reply_is_read_without_service() -> None:
    spoken: list[str] = []
    world = World(["opowiedz", "Tak.", "tak"])
    with pytest.raises(KeyboardInterrupt):
        world.loop(chat=long_chat(world), speak=spoken.append).run()
    short = "Raz.\nDwa.\nRozwinąć?"
    assert spoken == [short, "Trzy.\nCztery.", short]  # drugie „tak” to już zwykła tura
    assert world.sessions == [None, "s1"]
    assert f"Jarvis: {LONG_REPLY['text']}" in world.output


def test_silence_keeps_rest_but_sleep_drops_it() -> None:
    world = World(["opowiedz", "", "tak", "opowiedz", None, "tak"], wakes=2)
    with pytest.raises(KeyboardInterrupt):
        world.loop(chat=long_chat(world)).run()
    assert world.events.count("chat") == 3  # oba „opowiedz” i „tak” po śnie


@pytest.mark.parametrize(
    ("rest", "text", "accepted"),
    [("Trzy.", "Tak.", True), ("Trzy.", "Nie.", False), ("", "Tak.", False)],
)
def test_short_expand_word_is_heard_only_after_question(
    rest: str, text: str, accepted: bool
) -> None:
    world, loop = spoken_word(FRAME_MS, text)
    loop.voice.rest = rest
    assert loop.step() is (S.THINKING if accepted else S.SLEEP)
    if accepted:
        assert loop.step() is S.SPEAKING
        assert world.output.count("Ty: Tak.") == 1
    assert "chat" not in world.events


def test_sleep_signal_failure_still_sleeps() -> None:
    def broken() -> None:
        raise TtsError("brak wyjścia")

    world = World([])
    loop = awake_loop(world, sleep_signal=broken)
    assert [loop.step(), loop.step()] == [S.SLEEP, S.LISTENING]
    assert "brak wyjścia" in world.output


def test_nothing_heard_keeps_listening_without_service() -> None:
    world = World([""])
    loop = world.loop()
    assert [loop.step() for _ in range(4)][-1] is S.RECORDING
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


def test_speech_failure_keeps_conversation() -> None:
    def broken(text: str) -> None:
        raise TtsError("brak wyjścia")

    world = World(["cześć"])
    loop = world.loop(speak=broken)
    assert [loop.step() for _ in range(5)][-1] is S.RECORDING
    assert "brak wyjścia" in world.output


def test_interrupted_speech_gives_signal_and_records_again() -> None:
    world = World(["raz", "dwa"])
    interruptions = iter([True, False])
    loop = world.loop(speak=lambda text: next(interruptions))
    states = [loop.step() for _ in range(8)]
    assert states[3:] == [S.SPEAKING, S.SIGNAL, S.RECORDING, S.THINKING, S.SPEAKING]
    assert loop.step() is S.RECORDING  # nieprzerwana odpowiedź: bez sygnału
    assert world.events.count("signal") == 2
    assert world.sessions == [None, "s1"]


def test_interrupted_goodbye_keeps_jarvis_awake() -> None:
    world = World(["kończymy", "cześć"])
    interruptions = iter([True, False])
    with pytest.raises(KeyboardInterrupt):
        world.loop(speak=lambda text: next(interruptions)).run()
    heard = ["mic on", "mic off", "stt"]
    assert world.events == ["wake", "signal", *heard, "signal", *heard, "chat", *SILENCE, "wake"]


def test_rest_can_be_read_after_interruption() -> None:
    spoken: list[str] = []

    def speak(text: str) -> bool:
        spoken.append(text)
        return len(spoken) == 1

    world = World(["opowiedz", "dalej"])
    with pytest.raises(KeyboardInterrupt):
        world.loop(chat=long_chat(world), speak=speak).run()
    assert spoken[1] == "Trzy.\nCztery."
    assert world.events.count("chat") == 1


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


def test_one_service_error_is_spoken_and_keeps_conversation() -> None:
    spoken: list[str] = []
    world = World(["cześć"])
    loop = world.loop(chat=FlakyChat(False), speak=spoken.append)
    states = [loop.step() for _ in range(5)]
    assert states == [S.SIGNAL, S.RECORDING, S.THINKING, S.SPEAKING, S.RECORDING]
    assert spoken == [handsfree.SERVICE_ERROR_TEXT]
    assert "usługa milczy" in world.output


def test_three_service_errors_in_a_row_end_loop() -> None:
    world = World(["a", "b", "c"], wakes=9)
    with pytest.raises(TransientError, match="usługa milczy"):
        world.loop(chat=FlakyChat(False, False, False)).run()
    assert world.events.count("stt") == 3
    assert world.events.count("speak") == 2  # po trzecim błędzie nie ma już zachęty do próby


def test_reply_resets_service_error_count() -> None:
    world = World(["a", "b", "c", "d", "e"])
    with pytest.raises(KeyboardInterrupt):  # 2 błędy, odpowiedź, 2 błędy: tryb działa dalej
        world.loop(chat=FlakyChat(False, False, True, False, False)).run()
    assert world.events.count("speak") == 5


def test_silence_does_not_reset_service_error_count() -> None:
    world = World(["a", "b", "", "c"], wakes=9)
    with pytest.raises(TransientError):
        world.loop(chat=FlakyChat(False, False, False)).run()
    assert world.events.count("stt") == 4


def test_session_survives_service_error() -> None:
    world = World(["a", "b", "c"])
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


def test_sleep_tone_differs_from_wake_tone() -> None:
    def pitch(tone: Audio) -> float:
        spectrum = np.abs(np.fft.rfft(np.frombuffer(tone.pcm, dtype=np.int16)))
        return float(spectrum.argmax() / tone.duration_s)

    assert pitch(signal_tone()) == pytest.approx(handsfree.SIGNAL_HZ, abs=10)
    sleep_tone = signal_tone(handsfree.SLEEP_SIGNAL_HZ)
    assert pitch(sleep_tone) == pytest.approx(handsfree.SLEEP_SIGNAL_HZ, abs=10)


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
    assert world.events[-5:] == ["speak", *SILENCE, "wake"]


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


def test_only_interrupter_listens_during_speech(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prawdziwe składanie z `cli`: sygnał przy zamkniętym mikrofonie, mowa z jednym nasłuchem."""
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
        detects = len(thresholds) == 1  # drugi detektor służy do przerywania
        return SimpleNamespace(feed=lambda pcm: detects, reset=lambda: None, command="")

    settings = SimpleNamespace(
        tts_voice="pl_PL-gosia-medium",
        vad_silence_ms=800,
        wake_engine="openwakeword",
        wake_threshold=0.7,
        awake_timeout_s=45,
        voice_max_sentences=2,
        expand_words=("tak",),
        sleep_words=("dobranoc",),
    )
    fake_stt = SimpleNamespace(transcribe=lambda audio: "cześć")
    fake_tts = SimpleNamespace(synthesize=lambda text: SPEECH)
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(ptt, "SoundDeviceRecorder", FakeRecorder)
    monkeypatch.setattr(wake, "WakeWordDetector", wake_detector)
    monkeypatch.setattr(
        vad,
        "SpeechEndDetector",
        lambda ms: FakeDetector(),
    )
    monkeypatch.setattr(stt.Stt, "from_settings", lambda settings: fake_stt)
    monkeypatch.setattr(tts, "Tts", lambda model_path: fake_tts)
    monkeypatch.setattr(
        tts, "play_sounddevice", lambda audio, *_: played_with.append(len(open_mics))
    )

    loop = cli.build_hands_free_loop(make_client())
    with pytest.raises(KeyboardInterrupt):
        loop.run()
    assert played_with == [0, 1]  # sygnał i odpowiedź (z nasłuchem do przerwania)
    assert open_mics == []
    assert loop.awake_timeout_s == 45
    assert loop.sleep_words == ("dobranoc",)
    assert thresholds == [0.7, 0.7]
    assert loop.wake_phrase == "hey Jarvis"
    assert sorted(keep) == [False, True]  # nasłuch nie zbiera nagrania


def test_whisper_engine_uses_light_model_then_main_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Składanie z `cli`: lekki model szuka imienia, główny rozpoznaje treść po nim."""
    loaded: list[tuple[str, str, str | None]] = []
    heard: list[str] = []

    class FakeStt:
        def __init__(self, model: str, device: str, compute_type: str | None) -> None:
            self.model, self.device, self.compute_type = model, device, compute_type

        @classmethod
        def from_settings(cls, settings: Any) -> FakeStt:
            return cls(settings.stt_model, settings.stt_device, settings.stt_compute_type)

        def load(self) -> None:
            loaded.append((self.model, self.device, self.compute_type))

        def transcribe(self, audio: Audio) -> str:
            heard.append(self.model)
            return "Komputer, która godzina?"

    class FakeRecorder:
        def __init__(self, keep_audio: bool = True) -> None: ...

        def start(self, on_block: Any = None) -> None:
            on_block(SPEECH.pcm)

        def stop(self) -> Audio:
            return SPEECH

    settings = SimpleNamespace(
        tts_voice="pl_PL-gosia-medium",
        vad_silence_ms=700,
        wake_engine="whisper",
        wake_stt_model="base",
        wake_words=("komputer",),
        stt_model="small",
        stt_device="cpu",
        stt_compute_type="int16",
        awake_timeout_s=45,
        voice_max_sentences=2,
        expand_words=("tak",),
        sleep_words=("dobranoc",),
    )
    silences: list[int] = []

    def play_until_stopped(audio: Audio, stopped: Any) -> None:
        deadline = time.monotonic() + 5
        while not stopped() and time.monotonic() < deadline:
            time.sleep(0.005)

    def new_vad(silence_ms: int) -> FakeDetector:
        silences.append(silence_ms)
        return FakeDetector()

    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(ptt, "SoundDeviceRecorder", FakeRecorder)
    monkeypatch.setattr(vad, "SpeechEndDetector", new_vad)
    monkeypatch.setattr(stt, "Stt", FakeStt)
    monkeypatch.setattr(
        tts, "Tts", lambda model_path: SimpleNamespace(synthesize=lambda text: SPEECH)
    )
    monkeypatch.setattr(tts, "play_sounddevice", play_until_stopped)

    loop = cli.build_hands_free_loop(make_client())
    assert loaded == [("base", "cpu", "int16")]  # przed pierwszym wezwaniem
    assert loop.wake_phrase == "Komputer"
    assert loop.wait_for_wake() == "która godzina?"
    assert heard == ["base", "small"]
    assert loop.voice.say("Dzień dobry.") is True  # „Komputer” przerywa mówienie
    assert heard == ["base", "small", "base"]
    assert set(silences) == {700}
