"""Testy wake word: detektor i nasłuch z atrapami oraz `slow` z prawdziwym openWakeWord."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

import numpy as np
import pytest

from jarvis.config import DEFAULT_WAKE_WORDS
from jarvis.voice import wake
from jarvis.voice.ptt import BYTES_PER_S, MAX_RECORDING_S, MicrophoneError
from jarvis.voice.stt import SAMPLE_RATE, Stt, to_whisper_input
from jarvis.voice.tts import Audio, Tts, voice_path
from jarvis.voice.vad import SpeechEndDetector
from jarvis.voice.wake import (
    FLUSH_FRAMES,
    FRAME_BYTES,
    FRAME_SAMPLES,
    Samples,
    WakeWordDetector,
    WakeWordError,
    WhisperNameDetector,
    WhisperWakeDetector,
    mentions_wake_word,
    text_after_wake_word,
    wait_for_wake_word,
)


class FakeModel:
    """Wynik = pierwsza próbka ramki / 100."""

    def __init__(self) -> None:
        self.frames: list[Samples] = []

    def predict(self, x: Samples) -> dict[str, float]:
        self.frames.append(x)
        return {"hey_jarvis_v0.1": x[0] / 100}


def frames(*values: int) -> bytes:
    return b"".join(np.full(FRAME_SAMPLES, v, dtype=np.int16).tobytes() for v in values)


def make_detector(threshold: float = 0.5) -> tuple[WakeWordDetector, FakeModel]:
    model = FakeModel()
    return WakeWordDetector(threshold, loader=lambda: model), model


# --- detektor ---


def test_detects_only_from_threshold() -> None:
    detector, _ = make_detector(threshold=0.7)
    assert detector.feed(frames(0, 69)) is False
    assert detector.feed(frames(70)) is True


def test_default_threshold_is_half() -> None:
    detector = WakeWordDetector(loader=FakeModel)
    assert detector.feed(frames(49)) is False
    assert detector.feed(frames(50)) is True


def test_splits_any_blocks_into_80_ms_frames() -> None:
    detector, model = make_detector()
    pcm = frames(1, 2, 3)
    assert not any(detector.feed(pcm[i : i + 300]) for i in range(0, len(pcm), 300))
    assert [(len(f), f.dtype, f[0]) for f in model.frames] == [
        (1280, np.int16, 1),
        (1280, np.int16, 2),
        (1280, np.int16, 3),
    ]


def test_waits_for_full_frame() -> None:
    detector, model = make_detector()
    assert detector.feed(frames(99)[: FRAME_BYTES - 2]) is False
    assert model.frames == []


def test_detection_drops_rest_of_block_and_flushes_model() -> None:
    detector, model = make_detector()
    assert detector.feed(frames(90, 90, 90) + b"\x01\x00") is True
    assert len(model.frames) == 1 + FLUSH_FRAMES
    assert not any(frame.any() for frame in model.frames[1:])
    assert detector.feed(frames(10)) is False
    assert model.frames[-1].tolist() == [10] * FRAME_SAMPLES  # bez resztek starego bloku


def test_reset_forgets_partial_frame() -> None:
    detector, model = make_detector()
    detector.feed(frames(90)[:100])
    detector.reset()
    detector.feed(frames(10))
    assert model.frames[-1].tolist() == [10] * FRAME_SAMPLES


def test_load_error_has_polish_message() -> None:
    def loader() -> FakeModel:
        raise RuntimeError("brak pliku")

    with pytest.raises(WakeWordError, match="Nie można wczytać modelu wake word: brak pliku"):
        WakeWordDetector(loader=loader)


def test_predict_error_has_polish_message() -> None:
    class BrokenModel:
        def predict(self, x: Samples) -> dict[str, float]:
            raise RuntimeError("onnx")

    detector = WakeWordDetector(loader=BrokenModel)
    with pytest.raises(WakeWordError, match="Błąd wykrywania wake word: onnx"):
        detector.feed(frames(0))


# --- nasłuch ---


class FakeRecorder:
    """Mikrofon oddający gotowe bloki od razu po starcie."""

    def __init__(self, *blocks: bytes) -> None:
        self._blocks = blocks
        self.calls: list[str] = []

    def start(self, on_block: Callable[[bytes], None] | None = None) -> None:
        self.calls.append("start")
        assert on_block is not None
        for block in self._blocks:
            on_block(block)

    def stop(self) -> Audio:
        self.calls.append("stop")
        return Audio(b"", SAMPLE_RATE)


def test_listening_ends_on_wake_word_and_closes_microphone() -> None:
    detector, model = make_detector()
    recorder = FakeRecorder(frames(0), frames(10), frames(80), frames(20))
    assert wait_for_wake_word(recorder, detector) == ""
    assert [int(f[0]) for f in model.frames[:3]] == [0, 10, 80]
    assert len(model.frames) == 3 + FLUSH_FRAMES  # blok po wykryciu nie jest analizowany
    assert recorder.calls == ["start", "stop"]


def test_stalled_microphone_gives_polish_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wake, "BLOCK_TIMEOUT_S", 0.01)
    detector, _ = make_detector()
    recorder = FakeRecorder(frames(0))
    with pytest.raises(MicrophoneError, match="przestał przesyłać"):
        wait_for_wake_word(recorder, detector)
    assert recorder.calls == ["start", "stop"]


# --- słowa budzące ---


@pytest.mark.parametrize(
    ("text", "after"),
    [
        ("Jarvis", ""),
        ("JARVIS!", ""),
        ("Dżarwis.", ""),
        ("dzarwis", ""),
        ("Dżarvis?", ""),
        ("Jarwis…", ""),
        ("Hej, Jarvis!", ""),
        ("Jarvis, Jarvis!", ""),
        ("Jarvis, jaka jutro pogoda?", "jaka jutro pogoda?"),
        ("No dobrze. Dżarwis: która godzina?", "która godzina?"),
        ("Jarvis, kim jest Jarvis?", "kim jest Jarvis?"),
        ("Jarvisie, chodź", None),
        ("Dzień dobry.", None),
        ("...", None),
        ("", None),
    ],
)
def test_text_after_default_wake_words(text: str, after: str | None) -> None:
    assert text_after_wake_word(text, DEFAULT_WAKE_WORDS) == after


def test_wake_word_can_have_polish_letters_and_many_words() -> None:
    words = ("Żółw", "hej ty")
    assert text_after_wake_word("ZOLW, idź", words) == "idź"
    assert text_after_wake_word("Hej, ty! Wstań.", words) == "Wstań."
    assert text_after_wake_word("Hej, wstań.", words) is None


# --- budzenie imieniem (atrapa STT) ---

# Głos, na którym powstały testy z prawdziwymi modelami (niezależny od domyślnego).
REFERENCE_VOICE = voice_path("pl_PL-darkman-medium")
SECOND = BYTES_PER_S
VAD_MS = 800


def sound(seconds: float) -> bytes:
    return b"\x01\x00" * int(seconds * SAMPLE_RATE)


def silence(seconds: float) -> bytes:
    return bytes(int(seconds * SAMPLE_RATE) * 2)


class Ears:
    """Dwa modele STT z gotowymi tekstami i detektor z prawdziwą maszyną stanów VAD."""

    def __init__(self, light: Iterable[str], main: str = "") -> None:
        self._light = iter(light)
        self._main = main
        self.fragments: list[bytes] = []
        self.commands: list[bytes] = []
        self.detector = WhisperWakeDetector(
            self._hear_name,
            self._hear_command,
            lambda: SpeechEndDetector(VAD_MS, model=lambda frame: float(frame.any())),
        )

    def _hear_name(self, audio: Audio) -> str:
        self.fragments.append(audio.pcm)
        return next(self._light)

    def _hear_command(self, audio: Audio) -> str:
        self.commands.append(audio.pcm)
        return self._main

    def hear(self, pcm: bytes, block: int = 3200) -> int:
        """Podaj dźwięk blokami po 0,1 s; zwraca liczbę wybudzeń."""
        return sum(self.detector.feed(pcm[i : i + block]) for i in range(0, len(pcm), block))


def test_silence_never_reaches_stt() -> None:
    ears = Ears([])
    assert ears.hear(silence(30)) == 0
    assert ears.fragments == []


def test_name_alone_wakes_without_command_or_main_model() -> None:
    ears = Ears(["Jarvis."])
    assert ears.hear(silence(2) + sound(0.6) + silence(1)) == 1
    assert ears.detector.command == ""
    assert ears.commands == []
    assert ears.fragments[0].index(b"\x01") <= 0.5 * SECOND  # tylko krótka cisza sprzed mowy


def test_words_after_name_become_command() -> None:
    ears = Ears(["Dżarwis jaka jutro pogoda"], main="Jarvis, jaka jutro pogoda?")
    assert ears.hear(sound(1.5) + silence(1)) == 1
    assert ears.detector.command == "jaka jutro pogoda?"
    assert len(ears.fragments) == len(ears.commands) == 1


def test_command_longer_than_fragment_is_heard_to_the_end() -> None:
    ears = Ears(["Jarvis, sprawdź"], main="Jarvis, sprawdź pogodę i kalendarz.")
    assert ears.hear(sound(8)) == 0  # mówca jeszcze nie skończył
    assert ears.hear(silence(1)) == 1
    assert ears.detector.command == "sprawdź pogodę i kalendarz."
    assert len(ears.fragments) == 1
    assert len(ears.fragments[0]) <= 3.1 * SECOND
    assert ears.commands[0].count(b"\x01") == 8 * SAMPLE_RATE


def test_name_spelled_differently_by_main_model_keeps_whole_text() -> None:
    ears = Ears(["Jarvis, która godzina"], main="Dżarawis, która godzina?")
    assert ears.hear(sound(1.5) + silence(1)) == 1
    assert ears.detector.command == "Dżarawis, która godzina?"


def test_speech_without_name_is_ignored_and_next_name_wakes() -> None:
    ears = Ears(["Dzień dobry.", "Jarvis!"])
    assert ears.hear(sound(1) + silence(1)) == 0
    assert ears.hear(sound(1) + silence(1)) == 1


def test_continuous_speech_is_checked_in_overlapping_fragments() -> None:
    ears = Ears(["raz"] * 4)
    assert ears.hear(sound(9.2)) == 0
    assert len(ears.fragments) == 4  # 3 s, a potem co 2 s z 1 s wspólną
    assert all(len(f) <= 3.1 * SECOND for f in ears.fragments)


def test_command_does_not_stay_for_next_wake() -> None:
    ears = Ears(["Jarvis, raz", "Jarvis"], main="Jarvis, raz")
    assert ears.hear(sound(1) + silence(1)) == 1
    assert ears.hear(sound(1) + silence(1)) == 1
    assert ears.detector.command == ""


def test_endless_noise_after_name_ends_at_recording_limit() -> None:
    ears = Ears(["Jarvis"], main="Jarvis")
    detector = ears.detector
    seconds = 0
    while not detector.feed(sound(1)):
        seconds += 1
        assert seconds <= MAX_RECORDING_S
    assert seconds == pytest.approx(MAX_RECORDING_S, abs=1)


def test_listening_returns_command() -> None:
    ears = Ears(["Jarvis, raz"], main="Jarvis, raz")
    assert wait_for_wake_word(FakeRecorder(sound(1), silence(1)), ears.detector) == "raz"


# --- imię w trakcie mówienia Jarvisa ---


def name_detector(texts: Iterable[str]) -> tuple[WhisperNameDetector, list[int]]:
    """Detektor z gotowymi tekstami STT i lista długości sprawdzonych fragmentów."""
    answers = iter(texts)
    checked: list[int] = []

    def transcribe(audio: Audio) -> str:
        checked.append(len(audio.pcm))
        return next(answers)

    vad = lambda: SpeechEndDetector(VAD_MS, model=lambda frame: float(frame.any()))  # noqa: E731
    return WhisperNameDetector(transcribe, vad), checked


def feed(detector: WhisperNameDetector, pcm: bytes, block: int = 3200) -> list[bool]:
    return [detector.feed(pcm[i : i + block]) for i in range(0, len(pcm), block)]


def test_name_is_found_inside_continuous_speech() -> None:
    detector, checked = name_detector(["raz", "dwa", "trzy", "cztery Jarvis pięć"])
    results = feed(detector, sound(4))
    assert results.index(True) == len(results) - 1  # bez czekania na ciszę
    assert checked == [SECOND, 2 * SECOND, 3 * SECOND, 3 * SECOND]  # nowa sekunda i dwie poprzednie


def test_name_followed_by_silence_is_found_at_end_of_speech() -> None:
    detector, checked = name_detector(["Jarvis"])
    assert feed(detector, silence(3)).count(True) == 0
    assert checked == []
    assert feed(detector, sound(0.1) + silence(1)).count(True) == 1


def test_backlog_is_checked_once() -> None:
    detector, checked = name_detector(["Jarvis"])
    assert detector.feed(sound(5)) is True
    assert checked == [5 * SECOND]


def test_name_detector_reset_forgets_audio() -> None:
    detector, checked = name_detector(["raz"])
    feed(detector, sound(0.9))
    detector.reset()
    feed(detector, sound(1))
    assert checked == [SECOND]


@pytest.mark.parametrize(
    ("text", "expected"),
    [("Jestem Jarvis.", True), ("Plan Jarvisa", True), ("DŻARWIS!", True), ("Dzień dobry", False)],
)
def test_mentions_wake_word(text: str, expected: bool) -> None:
    assert mentions_wake_word(text, DEFAULT_WAKE_WORDS) is expected


# --- prawdziwy model ---


def test_bundled_model_file_exists() -> None:
    import openwakeword

    assert Path(openwakeword.models[wake.WAKE_WORD]["model_path"]).is_file()


@pytest.mark.slow
def test_real_model_detects_hey_jarvis_once_and_ignores_other_speech() -> None:
    if not REFERENCE_VOICE.is_file():
        pytest.fail("Brak modelu: uruchom uv run python scripts/download_models.py")
    tts = Tts(REFERENCE_VOICE)

    def speech(text: str) -> bytes:
        samples = to_whisper_input(tts.synthesize(text))
        return (samples * 32767).astype(np.int16).tobytes()

    def detections(pcm: bytes) -> int:
        return sum(detector.feed(pcm[i : i + FRAME_BYTES]) for i in range(0, len(pcm), FRAME_BYTES))

    detector = WakeWordDetector()
    second = bytes(SAMPLE_RATE * 2)
    assert detections(second + speech("Dzień dobry, utwórz zadanie testowe.") + second) == 0
    assert detections(speech("Hej, dżarwis!") + second) == 1
    assert detections(speech("Hej, dżarwis!") + second) == 1  # działa także po wykryciu


@pytest.mark.slow
def test_real_whisper_wakes_on_name_with_command() -> None:
    """Nagranie z Pipera „Jarvis, która godzina”; inna mowa nie budzi."""
    if not REFERENCE_VOICE.is_file():
        pytest.fail("Brak modelu: uruchom uv run python scripts/download_models.py")
    tts = Tts(REFERENCE_VOICE)
    light = Stt("base", "cpu")
    detector = WhisperWakeDetector(light.transcribe, light.transcribe, SpeechEndDetector)

    def detections(text: str) -> int:
        samples = to_whisper_input(tts.synthesize(text))
        pcm = silence(1) + (samples * 32767).astype(np.int16).tobytes() + silence(1.5)
        return sum(detector.feed(pcm[i : i + FRAME_BYTES]) for i in range(0, len(pcm), FRAME_BYTES))

    assert detections("Dzień dobry, utwórz zadanie testowe.") == 0
    assert detections("Jarvis, która godzina?") == 1
    assert "godzina" in detector.command.lower()
    assert "jarvis" not in detector.command.lower()
