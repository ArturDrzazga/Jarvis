"""Testy przerywania Jarvisa w trakcie mówienia: słowo startowe, echo i spacja (atrapy)."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace

import pytest

from jarvis.voice import barge
from jarvis.voice.barge import ECHO_TAIL_BYTES, BargeIn, space_pressed
from jarvis.voice.ptt import MicrophoneError
from jarvis.voice.stt import SAMPLE_RATE, SttError
from jarvis.voice.tts import Audio, TtsError

NAME = b"\x01\x00" * 80
NOISE = b"\x02\x00" * 80
WAIT_S = 5.0


class FakeDetector:
    """Wykrywa blok `NAME`."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.heard = b""
        self.resets = 0

    def feed(self, pcm: bytes) -> bool:
        if self.error is not None:
            raise self.error
        self.heard += pcm
        return NAME in pcm

    def reset(self) -> None:
        self.resets += 1


class Room:
    """Mikrofon, głośnik i klawiatura; `during` to zdarzenia w trakcie kolejnych zdań."""

    def __init__(self, during: dict[str, Callable[[], None]] | None = None) -> None:
        self.during = during or {}
        self.on_block: Callable[[bytes], None] | None = None
        self.mic_open = False
        self.played: list[str] = []
        self.cut: list[str] = []
        self.synthesized: list[str] = []
        self.output: list[str] = []
        self.space = False
        self.detector = FakeDetector()

    # mikrofon
    def start(self, on_block: Callable[[bytes], None] | None = None) -> None:
        self.on_block, self.mic_open = on_block, True

    def stop(self) -> Audio:
        self.mic_open = False
        return Audio(b"", SAMPLE_RATE)

    def hear(self, pcm: bytes) -> None:
        assert self.on_block is not None
        self.on_block(pcm)

    # klawiatura
    def key_pressed(self) -> bool:
        pressed, self.space = self.space, False
        return pressed

    def press_space(self) -> None:
        self.space = True

    # głośnik
    def synthesize(self, text: str) -> Audio:
        self.synthesized.append(text)
        return Audio(text.encode(), SAMPLE_RATE)

    def play(self, audio: Audio, stopped: Callable[[], bool]) -> None:
        """Zdanie ze zdarzeniem trwa do przerwania, ale najwyżej chwilę."""
        sentence = audio.pcm.decode()
        self.played.append(sentence)
        if sentence not in self.during:
            return
        self.during[sentence]()
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            if stopped():
                self.cut.append(sentence)
                return
            time.sleep(0.005)

    def speak(self, text: str) -> bool:
        barge_in = BargeIn(
            self, self.detector, self.play, key_pressed=self.key_pressed, echo=self.output.append
        )
        return barge_in.speak(text, self.synthesize)


def test_name_stops_current_and_next_sentences() -> None:
    room = Room()
    room.during["Raz."] = lambda: room.hear(NOISE + NAME)
    assert room.speak("Raz. Dwa. Trzy.") is True
    assert room.played == room.cut == ["Raz."]
    assert "Trzy." not in room.synthesized
    assert not room.mic_open


def test_other_sounds_do_not_interrupt() -> None:
    room = Room()
    room.during["Raz."] = lambda: room.hear(NOISE)
    assert room.speak("Raz. Dwa.") is False
    assert room.played == ["Raz.", "Dwa."]
    assert room.detector.heard == NOISE
    assert not room.mic_open


def test_echo_of_sentence_with_name_is_ignored() -> None:
    room = Room()
    room.during["Jestem Jarvis."] = lambda: room.hear(NAME)
    assert room.speak("Raz. Jestem Jarvis. Dwa.") is False
    assert room.played == ["Raz.", "Jestem Jarvis.", "Dwa."]
    assert room.detector.heard == b""


def test_echo_tail_is_ignored_but_later_name_interrupts() -> None:
    room = Room()

    def tail_then_name() -> None:
        room.hear(NAME * (ECHO_TAIL_BYTES // len(NAME)))
        assert room.detector.heard == b""
        room.hear(NAME)

    room.during["Dwa."] = tail_then_name
    assert room.speak("Jestem Jarvis. Dwa. Trzy.") is True
    assert room.cut == ["Dwa."]
    assert room.detector.heard == NAME


def test_detection_finished_during_sentence_with_name_is_ignored() -> None:
    """Wolny detektor kończy analizę wcześniejszego dźwięku, gdy trwa już zdanie z imieniem."""
    room = Room()
    analyzing, release = threading.Event(), threading.Event()

    def slow_feed(pcm: bytes) -> bool:
        analyzing.set()
        assert release.wait(WAIT_S)
        return True

    def hear_and_wait() -> None:
        room.hear(NOISE)
        assert analyzing.wait(WAIT_S)

    room.detector.feed = slow_feed  # type: ignore[method-assign]
    room.during = {"Raz.": hear_and_wait, "Jestem Jarvis.": release.set}
    assert room.speak("Raz. Jestem Jarvis.") is False
    assert room.cut == []


def test_space_interrupts_even_sentence_with_name() -> None:
    room = Room()
    room.during["Jestem Jarvis."] = room.press_space
    assert room.speak("Jestem Jarvis. Dwa.") is True
    assert room.cut == ["Jestem Jarvis."]


def test_space_pressed_before_speech_does_not_interrupt() -> None:
    room = Room()
    room.press_space()
    assert room.speak("Raz.") is False
    assert room.played == ["Raz."]


def test_interruption_does_not_wait_for_synthesis() -> None:
    room = Room()
    release = threading.Event()

    def synthesize(text: str) -> Audio:
        if text == "Dwa.":
            release.wait(WAIT_S)
        return Audio(text.encode(), SAMPLE_RATE)

    room.synthesize = synthesize  # type: ignore[method-assign]
    room.during["Raz."] = room.press_space
    started = time.monotonic()
    try:
        assert room.speak("Raz. Dwa.") is True
        assert time.monotonic() - started < WAIT_S / 2
    finally:
        release.set()


def test_missing_microphone_does_not_stop_speech_and_space_works() -> None:
    room = Room()

    def no_microphone(on_block: Callable[[bytes], None] | None = None) -> None:
        raise MicrophoneError("brak mikrofonu")

    room.start = no_microphone  # type: ignore[method-assign]
    room.during["Dwa."] = room.press_space
    assert room.speak("Raz. Dwa. Trzy.") is True
    assert room.played == ["Raz.", "Dwa."]
    assert room.output == ["brak mikrofonu"]


def test_detector_error_does_not_stop_speech() -> None:
    room = Room()
    room.detector = FakeDetector(SttError("błąd modelu"))
    room.during["Raz."] = lambda: room.hear(NOISE)
    assert room.speak("Raz. Dwa.") is False
    assert room.played == ["Raz.", "Dwa."]
    assert room.output == ["błąd modelu"]


def test_playback_error_closes_microphone() -> None:
    room = Room()

    def broken(audio: Audio, stopped: Callable[[], bool]) -> None:
        raise TtsError("brak wyjścia")

    room.play = broken  # type: ignore[method-assign]
    with pytest.raises(TtsError, match="brak wyjścia"):
        room.speak("Raz.")
    assert not room.mic_open


# --- klawiatura ---


def keyboard(monkeypatch: pytest.MonkeyPatch, keys: str) -> list[str]:
    """Podstaw `msvcrt` z naciśniętymi klawiszami; zwraca listę jeszcze nieodczytanych."""
    left = list(keys)
    fake = SimpleNamespace(kbhit=lambda: bool(left), getwch=lambda: left.pop(0))
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    return left


@pytest.mark.parametrize(
    ("keys", "expected"), [("", False), ("a\r", False), (" ", True), ("a b", True)]
)
def test_space_pressed(monkeypatch: pytest.MonkeyPatch, keys: str, expected: bool) -> None:
    left = keyboard(monkeypatch, keys)
    assert space_pressed() is expected
    assert left == []


def test_ctrl_c_read_as_key_still_ends_program(monkeypatch: pytest.MonkeyPatch) -> None:
    keyboard(monkeypatch, "\x03")
    with pytest.raises(KeyboardInterrupt):
        space_pressed()


def test_without_windows_console_there_is_no_space_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "msvcrt", None)
    assert barge.space_pressed() is False
