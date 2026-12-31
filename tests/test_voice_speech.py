"""Testy długich odpowiedzi: podział na zdania i kolejność syntezy/odtwarzania (atrapy)."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from jarvis import cli
from jarvis.client import JarvisClient
from jarvis.voice import tts
from jarvis.voice.speech import clean_for_speech, speak_sentences, split_reply, split_sentences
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


# --- czyszczenie Markdownu ---


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # pogrubienia i kursywa
        ("To **ważne** i __pilne__.", "To ważne i pilne."),
        ("To *ważne* i _pilne_.", "To ważne i pilne."),
        ("To ***bardzo ważne***.", "To bardzo ważne."),
        ("**Raz *dwa* trzy**", "Raz dwa trzy"),
        ("W **GitHub**ie ~~stare~~.", "W GitHubie stare."),
        ("**Uwaga: bez końca", "Uwaga: bez końca"),
        # nagłówki
        ("# Plan\nTekst", "Plan\nTekst"),
        ("### **Plan** ###", "Plan"),
        # listy
        ("- raz\n* dwa\n+ trzy\n  - cztery", "raz\ndwa\ntrzy\ncztery"),
        ("1. Kup mleko.\n2. Wynieś śmieci.", "Kup mleko.\nWynieś śmieci."),
        ("1) mleko\n2) chleb", "mleko\nchleb"),
        ("- [ ] raz\n- [x] dwa", "raz\ndwa"),
        ("> cytat", "cytat"),
        # linki
        ('Zobacz [stronę](https://a.pl/x_(y) "Tytuł").', "Zobacz stronę."),
        ("![schemat](obraz.png)", "schemat"),
        ("Notatka [[T-0001]].", "Notatka T-0001."),
        ("[[Projekty/Jarvis#Plan]] i [[Jarvis|projekt]]", "Jarvis i projekt"),
        # gołe adresy
        ("Wejdź na https://a.pl/b_c_d?x=1.", "Wejdź na link."),
        ("(www.a.pl), <https://b.pl>", "(link), link"),
        ("[https://a.pl](https://a.pl)", "link"),
        ("**https://a.pl**", "link"),
        # kod
        ("Raz.\n```python\nx = 1\n\n# y\n```\nDwa.", "Raz.\nDwa."),
        ("Raz.\n~~~\n```\n~~~\nDwa.", "Raz.\nDwa."),
        ("Raz.\n```\nbez końca", "Raz."),
        ("Uruchom `jarvis voice --wake`.", "Uruchom jarvis voice --wake."),
        # tabele i separatory
        ("Raz.\n\n| A | B |\n|---|:-:|\n| 1 | 2 |\n\nDwa.", "Raz.\nDwa."),
        ("Raz.\nA | B\n--- | ---\n1 | 2\nDwa.", "Raz.\nDwa."),
        ("Raz.\n---\n***\n___\n- - -\nDwa.", "Raz.\nDwa."),
        ("Raz --- dwa.", "Raz – dwa."),
        ("---", ""),
        ("", ""),
    ],
)
def test_clean_for_speech(text: str, expected: str) -> None:
    assert clean_for_speech(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Zwykłe zdanie. Drugie!",
        "2 * 3 * 4 to 24, a -5 to mniej.",
        "Plik test_voice_speech.py w src/jarvis.",
        "5. maja mamy spotkanie.",
        "5. maja wizyta.\n7. maja urlop.",
        "2026. Dobry rok.",
        "3. piętro, drzwi po lewej.",
        "Język C# i tag #dom.",
        "Biało-czerwona – flaga (nasza) [sic].",
        "Wybierz tak | nie.",
    ],
)
def test_clean_keeps_plain_text(text: str) -> None:
    assert clean_for_speech(text) == text


def test_markdown_does_not_reach_synthesis() -> None:
    rec = Recorder()
    text = "## Plan\n**Raz.**\n\n---\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n- [[Dwa]] ** x\n`|---|`"
    speak_sentences(text, rec.synthesize, rec.play)
    synths = [text for kind, text in rec.events if kind == "synth"]
    assert synths[:3] == ["Plan", "Raz.", "Dwa x"]
    assert not any(mark in s for s in synths for mark in ("**", "---", "|", "[[", "#"))


# --- limit zdań i „Rozwinąć?” ---


@pytest.mark.parametrize(
    ("text", "limit", "expected"),
    [
        ("Raz. Dwa. Trzy. Cztery.", 2, ("Raz.\nDwa.\nRozwinąć?", "Trzy.\nCztery.")),
        ("Raz. Dwa. Trzy.", 1, ("Raz.\nRozwinąć?", "Dwa.\nTrzy.")),
        ("## Plan\n- **raz**\n- dwa", 2, ("Plan\nraz\nRozwinąć?", "dwa")),
        # mieści się w limicie: tekst bez zmian
        ("Raz. **Dwa.**", 2, ("Raz. **Dwa.**", "")),
        ("", 2, ("", "")),
        # poza limitem nie ma nic do wypowiedzenia
        ("Raz. Dwa. 🙂", 2, ("Raz. Dwa. 🙂", "")),
        ("Raz. Dwa.\n```\nx = 1\n```", 2, ("Raz. Dwa.\n```\nx = 1\n```", "")),
        # model sam zapytał: „tak” ma trafić do niego
        ("Raz. Dwa. Rozwinąć?", 2, ("Raz. Dwa. Rozwinąć?", "")),
    ],
)
def test_split_reply(text: str, limit: int, expected: tuple[str, str]) -> None:
    assert split_reply(text, limit) == expected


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
        ("Raz.\n…\nDwa.", ["Raz.", "Dwa."]),
    ],
)
def test_fragment_without_speech_is_skipped(text: str, expected: list[str]) -> None:
    played: list[str] = []

    def synthesize(fragment: str) -> Audio:
        if fragment in ("---", "…"):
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


def test_voice_loop_speaks_sentence_by_sentence(
    monkeypatch: pytest.MonkeyPatch, private_dir: Path
) -> None:
    from jarvis.voice import stt

    rec = Recorder()

    models: list[Path] = []

    class FakeTts:
        def __init__(self, model_path: Path) -> None:
            models.append(model_path)

        def synthesize(self, text: str) -> Audio:
            return rec.synthesize(text)

    class FakeStt:
        @classmethod
        def from_settings(cls, settings: object) -> FakeStt:
            return cls()

        def transcribe(self, audio: Audio) -> str:
            return "ok"

    settings = SimpleNamespace(tts_voice="glos", voice_max_sentences=2, expand_words=("tak",))
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    monkeypatch.setattr(stt, "Stt", FakeStt)
    monkeypatch.setattr(tts, "Tts", FakeTts)
    monkeypatch.setattr(tts, "play_sounddevice", rec.play)
    client = JarvisClient(
        "http://127.0.0.1:1", "t", httpx.MockTransport(lambda _: httpx.Response(200))
    )
    (private_dir / "pronunciation.txt").write_text("GitHub = git. hab", encoding="utf-8")
    loop = cli.build_voice_loop(client)
    assert models == [tts.voice_path("glos")]  # głos z ustawień
    loop.speak("Pierwsze zdanie. Drugie: **GitHub**.")
    assert [t for k, t in rec.events if k == "play"] == [
        "Pierwsze zdanie.",
        "Drugie: git. hab.",
    ]
