"""Testy długich odpowiedzi: podział na zdania i kolejność syntezy/odtwarzania (atrapy)."""

from __future__ import annotations

import threading

import httpx
import pytest

from jarvis import cli
from jarvis.client import JarvisClient
from jarvis.voice import tts
from jarvis.voice.speech import speak_sentences, split_sentences
from jarvis.voice.tts import Audio, NoSpeechError, TtsError

RATE = 22050


def audio_of(text: str) -> Audio:
    """Audio rozpoznawalne po treści zdania."""
    return Audio(text.encode(), RATE)


# --- podział ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Dzień dobry.", ["Dzień dobry."]),
        (
            "Zrobione. Utworzyłem zadanie! Coś jeszcze?",
            ["Zrobione.", "Utworzyłem zadanie!", "Coś jeszcze?"],
        ),
        ("Czekaj… Już wiem.", ["Czekaj…", "Już wiem."]),
        ("Pierwsza linia\nDruga linia", ["Pierwsza linia", "Druga linia"]),
        ("Akapit.\n\n  Drugi akapit.", ["Akapit.", "Drugi akapit."]),
        ("Powiedział „tak.” Potem wyszedł.", ["Powiedział „tak.”", "Potem wyszedł."]),
        ("Kup np. mleko. Potem chleb.", ["Kup np. mleko.", "Potem chleb."]),
        ("Są m.in. dwa zadania. Koniec.", ["Są m.in. dwa zadania.", "Koniec."]),
        (
            "Plan:\n1. Kup mleko.\n2. Wynieś śmieci.",
            ["Plan:", "1. Kup mleko.", "2. Wynieś śmieci."],
        ),
        ("Wersja 1.5 działa. Dobrze.", ["Wersja 1.5 działa.", "Dobrze."]),
        ("Bez kropki na końcu", ["Bez kropki na końcu"]),
        ("  Spacje wokół.  ", ["Spacje wokół."]),
        ("", []),
        ("   \n  ", []),
    ],
)
def test_split_sentences(text: str, expected: list[str]) -> None:
    assert split_sentences(text) == expected


def test_split_keeps_all_words_in_order() -> None:
    text = "Raz dwa. Trzy! Cztery? Pięć… Sześć\nsiedem np. osiem."
    assert " ".join(split_sentences(text)).split() == text.split()


# --- kolejność mówienia ---


class Recorder:
    """Atrapy syntezy i odtwarzania z jednym dziennikiem zdarzeń."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def log(self, kind: str, text: str) -> None:
        with self._lock:
            self.events.append((kind, text))

    def synthesize(self, text: str) -> Audio:
        self.log("synth", text)
        return audio_of(text)

    def play(self, audio: Audio) -> None:
        self.log("play", audio.pcm.decode())


def test_speaks_sentences_in_order() -> None:
    rec = Recorder()
    speak_sentences("Raz. Dwa! Trzy?", rec.synthesize, rec.play)
    plays = [text for kind, text in rec.events if kind == "play"]
    synths = [text for kind, text in rec.events if kind == "synth"]
    assert plays == ["Raz.", "Dwa!", "Trzy?"]
    assert synths == ["Raz.", "Dwa!", "Trzy?"]


def test_first_sentence_played_before_rest_is_synthesized() -> None:
    rec = Recorder()
    speak_sentences("Raz. Dwa. Trzy. Cztery.", rec.synthesize, rec.play)
    events = rec.events
    first_play = events.index(("play", "Raz."))
    assert events[0] == ("synth", "Raz.")
    # przed pierwszym odtworzeniem zsyntezowano co najwyżej jedno zdanie naprzód
    assert {e for e in events[:first_play] if e[0] == "synth"} <= {
        ("synth", "Raz."),
        ("synth", "Dwa."),
    }
    assert events.index(("synth", "Trzy.")) > first_play
    assert events.index(("synth", "Cztery.")) > events.index(("play", "Dwa."))


def test_next_sentence_synthesized_during_playback() -> None:
    """Synteza drugiego zdania kończy się dopiero, gdy odtwarzanie pierwszego już trwa."""
    first_playing = threading.Event()
    played: list[str] = []

    def synthesize(text: str) -> Audio:
        if text == "Dwa.":
            assert first_playing.wait(timeout=5), "synteza nie biegnie w tle"
        return audio_of(text)

    def play(audio: Audio) -> None:
        if audio.pcm == b"Raz.":
            first_playing.set()
        played.append(audio.pcm.decode())

    speak_sentences("Raz. Dwa.", synthesize, play)
    assert played == ["Raz.", "Dwa."]


def test_empty_text_does_nothing() -> None:
    rec = Recorder()
    speak_sentences("  ", rec.synthesize, rec.play)
    assert rec.events == []


def test_synthesis_error_stops_after_played_sentences() -> None:
    played: list[str] = []

    def synthesize(text: str) -> Audio:
        if text == "Dwa.":
            raise TtsError("Błąd syntezy.")
        return audio_of(text)

    with pytest.raises(TtsError, match="Błąd syntezy"):
        speak_sentences("Raz. Dwa. Trzy.", synthesize, lambda a: played.append(a.pcm.decode()))
    assert played == ["Raz."]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Lista:\n\n---\n\nPierwsze zadanie.", ["Lista:", "Pierwsze zadanie."]),
        ("---\nRaz.", ["Raz."]),
        ("Raz.\n---", ["Raz."]),
        ("---", []),
    ],
)
def test_fragment_without_speech_is_skipped(text: str, expected: list[str]) -> None:
    played: list[str] = []

    def synthesize(fragment: str) -> Audio:
        if fragment == "---":
            raise NoSpeechError("Piper nie zwrócił audio dla tego tekstu.")
        return audio_of(fragment)

    speak_sentences(text, synthesize, lambda a: played.append(a.pcm.decode()))
    assert played == expected


def test_playback_error_propagates() -> None:
    rec = Recorder()

    def play(audio: Audio) -> None:
        raise TtsError("Nie można odtworzyć dźwięku.")

    with pytest.raises(TtsError, match="odtworzyć"):
        speak_sentences("Raz. Dwa. Trzy.", rec.synthesize, play)
    assert ("synth", "Trzy.") not in rec.events


# --- podłączenie w `jarvis voice` ---


def test_voice_loop_speaks_sentence_by_sentence(monkeypatch: pytest.MonkeyPatch) -> None:
    from jarvis.voice import stt

    rec = Recorder()

    class FakeTts:
        def synthesize(self, text: str) -> Audio:
            return rec.synthesize(text)

    class FakeStt:
        @classmethod
        def from_settings(cls, settings: object) -> FakeStt:
            return cls()

        def transcribe(self, audio: Audio) -> str:
            return "ok"

    monkeypatch.setattr(cli, "load_settings", lambda: object())
    monkeypatch.setattr(stt, "Stt", FakeStt)
    monkeypatch.setattr(tts, "Tts", FakeTts)
    monkeypatch.setattr(tts, "play_sounddevice", rec.play)
    client = JarvisClient(
        "http://127.0.0.1:1", "t", httpx.MockTransport(lambda _: httpx.Response(200))
    )
    loop = cli.build_voice_loop(client)
    loop.speak("Pierwsze zdanie. Drugie zdanie.")
    assert [t for k, t in rec.events if k == "play"] == ["Pierwsze zdanie.", "Drugie zdanie."]
