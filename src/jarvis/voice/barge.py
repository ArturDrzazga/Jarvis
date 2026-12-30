"""Przerywanie wypowiedzi Jarvisa (tryb `--wake`): słowem startowym albo spacją.

Podczas mówienia mikrofon jest otwarty, a detektor pracuje w osobnym wątku. Mikrofon słyszy
też samego Jarvisa, więc dźwięk ze zdań zawierających słowo startowe jest pomijany (echo).
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from queue import SimpleQueue
from threading import Event, Lock, Thread
from typing import Protocol

from jarvis.config import DEFAULT_WAKE_WORDS
from jarvis.voice.ptt import BYTES_PER_S, MicrophoneError, Recorder
from jarvis.voice.speech import speak_sentences
from jarvis.voice.tts import Audio
from jarvis.voice.wake import mentions_wake_word

ECHO_TAIL_BYTES = 3 * BYTES_PER_S // 10  # 0,3 s pogłosu po zdaniu ze słowem startowym


class NameDetector(Protocol):
    """Zgłasza słowo startowe od razu, bez czekania na koniec wypowiedzi."""

    def feed(self, pcm: bytes) -> bool: ...
    def reset(self) -> None: ...


def space_pressed() -> bool:
    """Czy od ostatniego sprawdzenia naciśnięto spację (inne klawisze przepadają; tylko Windows)."""
    try:
        import msvcrt
    except ImportError:
        return False
    pressed = False
    while msvcrt.kbhit():
        key = msvcrt.getwch()
        if key == "\x03":  # Ctrl+C odczytane jako znak
            raise KeyboardInterrupt
        pressed = pressed or key == " "
    return pressed


class _Speech:
    """Stan jednej wypowiedzi, wspólny dla wątku mówienia, mikrofonu i detektora."""

    def __init__(self, words: Collection[str], key_pressed: Callable[[], bool]) -> None:
        self._words = words
        self._key_pressed = key_pressed
        self._tail = 0  # ile bajtów pogłosu jeszcze pominąć
        self.blocks: SimpleQueue[bytes | None] = SimpleQueue()  # `None`: zapomnij, co było
        self.interrupted = Event()
        self.ended = Event()
        self.muted = False  # bieżące zdanie zawiera słowo startowe

    def stopped(self) -> bool:
        """Czy przerwać mówienie."""
        if self._key_pressed():
            self.interrupted.set()
        return self.interrupted.is_set()

    def on_sentence(self, sentence: str) -> None:
        """Zaczyna się zdanie: wycisz detektor, jeśli samo zawiera słowo startowe."""
        if mentions_wake_word(sentence, self._words):
            self._tail = ECHO_TAIL_BYTES
            self.muted = True
            self.blocks.put(None)
        else:
            self.muted = False

    def on_block(self, pcm: bytes) -> None:
        """Blok z mikrofonu (wątek audio)."""
        if self.muted:
            return
        if self._tail > 0:
            self._tail -= len(pcm)
            return
        self.blocks.put(pcm)

    def end(self) -> None:
        """Zakończ pracę detektora."""
        self.ended.set()
        self.blocks.put(None)


class BargeIn:
    """Mówi tekst i pozwala przerwać go słowem startowym albo spacją.

    `recorder` nie powinien zbierać nagrania (`SoundDeviceRecorder(keep_audio=False)`).
    `play` dostaje audio i funkcję mówiącą, czy przerwać odtwarzanie. Awaria nasłuchu nie
    przerywa mówienia: komunikat trafia do `echo`, a spacja nadal działa.
    """

    def __init__(
        self,
        recorder: Recorder,
        detector: NameDetector,
        play: Callable[[Audio, Callable[[], bool]], None],
        words: Collection[str] = DEFAULT_WAKE_WORDS,
        key_pressed: Callable[[], bool] = space_pressed,
        echo: Callable[[str], None] = print,
    ) -> None:
        self._recorder = recorder
        self._detector = detector
        self._play = play
        self._words = words
        self._key_pressed = key_pressed
        self._echo = echo
        self._detector_lock = Lock()  # wątek poprzedniej wypowiedzi może jeszcze kończyć analizę

    def speak(self, text: str, synthesize: Callable[[str], Audio]) -> bool:
        """Wypowiedz tekst; `True`, gdy mówienie zostało przerwane."""
        self._key_pressed()  # klawisze sprzed wypowiedzi jej nie dotyczą
        speech = _Speech(self._words, self._key_pressed)
        listening = self._start_listening(speech)
        try:
            return speak_sentences(
                text,
                synthesize,
                lambda audio: self._play(audio, speech.stopped),
                speech.stopped,
                speech.on_sentence,
            )
        finally:
            speech.end()
            if listening:
                self._recorder.stop()

    def _start_listening(self, speech: _Speech) -> bool:
        """Otwórz mikrofon i uruchom detektor w tle; `False` bez mikrofonu."""
        try:
            self._recorder.start(speech.on_block)
        except MicrophoneError as exc:
            self._echo(str(exc))
            return False
        Thread(target=self._detect, args=(speech,), daemon=True).start()
        return True

    def _detect(self, speech: _Speech) -> None:
        """Wątek detektora: szukaj słowa startowego do końca wypowiedzi albo do wykrycia."""
        with self._detector_lock:
            try:
                self._detector.reset()
                while not speech.interrupted.is_set():
                    batch = _waiting_blocks(speech.blocks)
                    if speech.ended.is_set():
                        return
                    if None in batch:
                        self._detector.reset()
                    pcm = _after_last_none(batch)
                    if pcm and self._detector.feed(pcm) and not speech.muted:
                        speech.interrupted.set()
            except RuntimeError as exc:  # błędy STT, VAD i wake word mają polskie komunikaty
                self._echo(str(exc))


def _waiting_blocks(blocks: SimpleQueue[bytes | None]) -> list[bytes | None]:
    """Poczekaj na blok i dołóż wszystkie zaległe, żeby wolny detektor nadrobił opóźnienie."""
    batch = [blocks.get()]
    while not blocks.empty():
        batch.append(blocks.get())
    return batch


def _after_last_none(batch: list[bytes | None]) -> bytes:
    """Dźwięk po ostatnim znaczniku `None`."""
    pcm = b""
    for block in batch:
        pcm = b"" if block is None else pcm + block
    return pcm
