"""Push-to-talk: klawisz start/stop nagrania → STT → `POST /chat` → TTS → odtworzenie.

Z detektorem mowy (`--vad`) nagranie kończy się samo, gdy mówca zamilknie.

Klient bez logiki Jarvisa: rozpoznany tekst idzie do usługi, a jej odpowiedź jest tylko
wypowiadana, a z długiej tylko początek i „Rozwinąć?”. Wszystkie zależności (nagrywanie,
STT, usługa, głos) są wstrzykiwane.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from queue import Empty, SimpleQueue
from typing import Any, Protocol

from jarvis.config import DEFAULT_EXPAND_WORDS, DEFAULT_VOICE_MAX_SENTENCES
from jarvis.session import SessionIdle
from jarvis.voice.speech import plain_words, split_reply
from jarvis.voice.stt import SAMPLE_RATE
from jarvis.voice.tts import SAMPLE_WIDTH, Audio, TtsError
from jarvis.voice.vad import VadState

EXIT_WORDS = frozenset({"koniec", "exit", "quit", "q"})
NO_MICROPHONE_TEXT = "Nie znaleziono mikrofonu albo nie można go otworzyć"
NOTHING_HEARD_TEXT = "Nic nie usłyszałem. Spróbuj jeszcze raz."
INTRO_TEXT = "Tryb głosowy. Enter zaczyna nagranie, drugi Enter je kończy."
IDLE_PROMPT = "[Enter] mów, „koniec” kończy: "
RECORDING_PROMPT = "Nagrywam… [Enter] kończy nagranie. "
VAD_INTRO_TEXT = "Tryb głosowy. Enter zaczyna nagranie, cisza po wypowiedzi je kończy."
VAD_RECORDING_TEXT = "Słucham… nagranie skończy się samo, gdy zamilkniesz."
MICROPHONE_STALLED_TEXT = "Mikrofon przestał przesyłać dźwięk"
SPEECH_WAIT_S = 10.0  # tyle nagranie czeka na pierwsze słowo
MAX_RECORDING_S = 120.0  # limit nagrania z VAD (stały hałas uznany za mowę)
PRE_ROLL_S = 1.0  # tyle dźwięku sprzed wykrytej mowy zostaje w nagraniu
BYTES_PER_S = SAMPLE_RATE * SAMPLE_WIDTH
BLOCK_TIMEOUT_S = 5.0  # tyle najwyżej czeka na kolejny blok z mikrofonu


class MicrophoneError(RuntimeError):
    """Brak mikrofonu lub błąd nagrywania z komunikatem po polsku."""


class Recorder(Protocol):
    """Nagrywanie: `start`, potem `stop` zwraca audio; `on_block` dostaje bloki na bieżąco."""

    def start(self, on_block: Callable[[bytes], None] | None = None) -> None: ...
    def stop(self) -> Audio: ...


class Detector(Protocol):
    """Wykrywanie końca jednej wypowiedzi (`SpeechEndDetector`)."""

    @property
    def state(self) -> VadState: ...
    @property
    def speech_ms(self) -> int: ...
    def feed(self, pcm: bytes) -> bool: ...


class SoundDeviceRecorder:
    """Nagrywanie z domyślnego mikrofonu (mono, int16, 16 kHz) przez sounddevice.

    `keep_audio=False` tylko przekazuje bloki do `on_block` (długi nasłuch bez rosnącej
    pamięci), a `stop` zwraca wtedy puste audio.
    """

    def __init__(
        self, sample_rate: int = SAMPLE_RATE, sd: Any = None, keep_audio: bool = True
    ) -> None:
        self._sample_rate = sample_rate
        self._sd = sd
        self._keep_audio = keep_audio
        self._stream: Any = None
        self._chunks: list[bytes] = []
        self._on_block: Callable[[bytes], None] | None = None

    def start(self, on_block: Callable[[bytes], None] | None = None) -> None:
        """Otwórz mikrofon i zbieraj próbki; `on_block` jest wołane w wątku audio."""
        sd = self._sounddevice()
        self._chunks = []
        self._on_block = on_block
        try:
            stream = sd.RawInputStream(
                samplerate=self._sample_rate,
                channels=1,
                dtype="int16",
                callback=self._collect,
            )
            try:
                stream.start()
            except BaseException:  # także Ctrl+C: otwarty strumień trzymałby mikrofon
                stream.close()
                raise
        except sd.PortAudioError as exc:
            raise MicrophoneError(f"{NO_MICROPHONE_TEXT}: {exc}") from None
        self._stream = stream

    def stop(self) -> Audio:
        """Zatrzymaj nagranie i zwróć zebrane audio."""
        if self._stream is not None:
            stream, self._stream = self._stream, None
            stream.stop()
            stream.close()
        return Audio(b"".join(self._chunks), self._sample_rate)

    def _collect(self, indata: Any, frames: int, time: Any, status: Any) -> None:
        """Callback strumienia: dopisz blok próbek i przekaż go dalej."""
        block = bytes(indata)
        if self._keep_audio:
            self._chunks.append(block)
        if self._on_block is not None:
            self._on_block(block)

    def _sounddevice(self) -> Any:
        """Moduł sounddevice (leniwie); brak PortAudio → `MicrophoneError`."""
        if self._sd is None:
            try:
                import sounddevice
            except OSError as exc:
                raise MicrophoneError(f"{NO_MICROPHONE_TEXT}: {exc}") from None
            self._sd = sounddevice
        return self._sd


@dataclass
class VoiceLoop:
    """Pętla push-to-talk; błędy usługi, mikrofonu, VAD i STT przerywają ją wyjątkiem.

    `new_detector` (jeden detektor na wypowiedź) włącza kończenie nagrania ciszą.
    `idle` zaczyna nową sesję po długiej przerwie w rozmowie.
    Z odpowiedzi słychać najwyżej `max_sentences` zdań; `rest` to jej niewypowiedziana reszta,
    czytana lokalnie, gdy następna wypowiedź składa się ze słów `expand_words`.
    `speak` zwraca `True`, gdy mówienie zostało przerwane.
    """

    chat: Callable[[str, str | None], dict[str, Any]]
    transcribe: Callable[[Audio], str]
    speak: Callable[[str], bool | None]
    recorder: Recorder
    prompt: Callable[[str], str] = input
    echo: Callable[[str], None] = print
    new_detector: Callable[[], Detector] | None = None
    idle: SessionIdle = field(default_factory=SessionIdle)
    max_sentences: int = DEFAULT_VOICE_MAX_SENTENCES
    expand_words: Collection[str] = DEFAULT_EXPAND_WORDS
    rest: str = field(default="", init=False)

    def run(self, session_id: str | None = None) -> str | None:
        """Tury do „koniec” albo końca wejścia; zwraca id ostatniej sesji."""
        self.echo(INTRO_TEXT if self.new_detector is None else VAD_INTRO_TEXT)
        while True:
            try:
                key = self.prompt(IDLE_PROMPT)
            except EOFError:
                return session_id
            if key.strip().lower() in EXIT_WORDS:
                return session_id
            session_id = self.turn(session_id)

    def turn(self, session_id: str | None) -> str | None:
        """Jedna tura: nagranie → tekst → usługa albo reszta odpowiedzi → głos. Zwraca id sesji."""
        audio = self.record()
        session_id = self.idle.current(session_id)
        text = self.hear(audio)
        if not text:
            return session_id
        if rest := self.take_rest(text):
            self.say(rest)
            return session_id
        reply = self.answer(text, session_id)
        self.say(self.shorten(reply["text"]))
        return reply.get("session_id") or session_id

    def hear(self, audio: Audio) -> str:
        """Rozpoznany i wypisany tekst nagrania; pusty, gdy nic nie słychać."""
        text = self._transcribe(audio)
        self.echo(f"Ty: {text}" if text else NOTHING_HEARD_TEXT)
        return text

    def answer(self, text: str, session_id: str | None) -> dict[str, Any]:
        """Wypisana odpowiedź usługi na tekst."""
        reply = self.chat(text, session_id)
        self.idle.touch()
        self.echo(f"Jarvis: {reply['text']}")
        return reply

    def shorten(self, text: str) -> str:
        """Część odpowiedzi do wypowiedzenia; reszta czeka na prośbę o rozwinięcie."""
        spoken, self.rest = split_reply(text, self.max_sentences)
        return spoken

    def wants_rest(self, text: str) -> bool:
        """Czy tekst prosi o czekającą resztę: same słowa z listy, np. „Tak, rozwiń”."""
        words = "|".join(re.escape(plain_words(word)) for word in self.expand_words)
        pattern = rf"(?:{words})(?: (?:{words}))*"
        return bool(self.rest) and re.fullmatch(pattern, plain_words(text)) is not None

    def take_rest(self, text: str) -> str:
        """Reszta odpowiedzi, gdy tekst o nią prosi, inaczej pusty tekst. Każdy tekst ją zużywa."""
        rest = self.rest if self.wants_rest(text) else ""
        self.rest = ""
        return rest

    def say(self, text: str) -> bool:
        """Wypowiedz odpowiedź; `True`, gdy ktoś ją przerwał.

        Błąd głosu nie przerywa rozmowy (tekst jest już wypisany).
        """
        try:
            return bool(self.speak(text))
        except TtsError as exc:
            self.echo(str(exc))
            return False

    def record(
        self,
        wait_s: float = SPEECH_WAIT_S,
        min_speech_ms: int = 0,
        accept_short: Callable[[Audio], bool] | None = None,
    ) -> Audio:
        """Jedno nagranie, zakończone klawiszem albo (z detektorem) ciszą.

        Z detektorem: gdy przez `wait_s` nikt się nie odezwie, nagranie jest puste, a fragmenty
        z mową krótszą niż `min_speech_ms` są pomijane i nie wydłużają czekania. Wyjątkiem jest
        fragment przyjęty przez `accept_short`, wołane przy otwartym mikrofonie: kończy nagranie.
        """
        if self.new_detector is None:
            return self._record_until_key()
        return self._record_until_silence(self.new_detector, wait_s, min_speech_ms, accept_short)

    def _record_until_key(self) -> Audio:
        """Nagrywaj do naciśnięcia Enter (mikrofon zamykany także przy przerwaniu)."""
        self.recorder.start()
        try:
            self.prompt(RECORDING_PROMPT)
        except EOFError:
            pass
        finally:
            audio = self.recorder.stop()
        return audio

    def _record_until_silence(
        self,
        new_detector: Callable[[], Detector],
        wait_s: float,
        min_speech_ms: int,
        accept_short: Callable[[Audio], bool] | None,
    ) -> Audio:
        """Nagrywaj, aż mówca zamilknie; bez mowy zwraca puste nagranie."""
        detector = new_detector()  # przed otwarciem mikrofonu, bo może wczytywać model
        blocks: SimpleQueue[bytes] = SimpleQueue()  # analiza poza wątkiem audio
        self.recorder.start(blocks.put)
        try:
            self.echo(VAD_RECORDING_TEXT)
            start = self._wait_for_speech(
                detector, new_detector, blocks, wait_s, min_speech_ms, accept_short
            )
        finally:
            audio = self.recorder.stop()
        return Audio(b"" if start is None else audio.pcm[start:], audio.sample_rate)

    def _wait_for_speech(
        self,
        detector: Detector,
        new_detector: Callable[[], Detector],
        blocks: SimpleQueue[bytes],
        wait_s: float,
        min_speech_ms: int,
        accept_short: Callable[[Audio], bool] | None,
    ) -> int | None:
        """Czekaj na koniec wypowiedzi; zwraca jej początek w bajtach albo `None`, gdy jej nie było.

        Limit `MAX_RECORDING_S` liczy się od początku mowy, a nie od otwarcia mikrofonu.
        """
        received = 0
        heard = bytearray()  # wszystko, co dotąd nagrano, dla `accept_short`
        speech_start: int | None = None
        while True:
            try:
                block = blocks.get(timeout=BLOCK_TIMEOUT_S)
            except Empty:
                raise MicrophoneError(MICROPHONE_STALLED_TEXT) from None
            ended = detector.feed(block)
            if speech_start is None and detector.state is not VadState.WAITING:
                speech_start = received
            received += len(block)
            heard += block
            if ended and speech_start is not None and detector.speech_ms < min_speech_ms:
                start = _with_pre_roll(speech_start)
                if accept_short and accept_short(Audio(bytes(heard[start:]), SAMPLE_RATE)):
                    return start
                detector, speech_start, ended = new_detector(), None, False
            if speech_start is None:
                if received >= wait_s * BYTES_PER_S:
                    return None
            elif ended or received - speech_start >= MAX_RECORDING_S * BYTES_PER_S:
                return _with_pre_roll(speech_start)

    def _transcribe(self, audio: Audio) -> str:
        """Tekst z nagrania; puste nagranie daje pusty tekst."""
        if not audio.pcm:
            return ""
        return self.transcribe(audio).strip()


def _with_pre_roll(speech_start: int) -> int:
    """Początek wypowiedzi (w bajtach) cofnięty o `PRE_ROLL_S`."""
    return max(0, speech_start - int(PRE_ROLL_S * SAMPLE_RATE) * SAMPLE_WIDTH)
