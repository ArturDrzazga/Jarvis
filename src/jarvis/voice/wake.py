"""Budzenie głosem, lokalnie: imię przez Whisper albo „hey Jarvis” przez openWakeWord.

Audio nie opuszcza komputera.
"""

from __future__ import annotations

import re
import unicodedata
import warnings
from collections.abc import Callable, Collection
from queue import Empty, SimpleQueue
from typing import Protocol

import numpy as np
import numpy.typing as npt

from jarvis.config import DEFAULT_WAKE_THRESHOLD, DEFAULT_WAKE_WORDS
from jarvis.voice.ptt import (
    BLOCK_TIMEOUT_S,
    BYTES_PER_S,
    MAX_RECORDING_S,
    MICROPHONE_STALLED_TEXT,
    Detector,
    MicrophoneError,
    Recorder,
)
from jarvis.voice.speech import plain_words
from jarvis.voice.stt import SAMPLE_RATE
from jarvis.voice.tts import SAMPLE_WIDTH, Audio
from jarvis.voice.vad import VadState

WAKE_WORD = "hey_jarvis"
FRAME_SAMPLES = 1280  # krok openWakeWord: 80 ms przy 16 kHz
FRAME_BYTES = FRAME_SAMPLES * SAMPLE_WIDTH
FLUSH_FRAMES = 25  # 2 s ciszy: więcej niż okno modelu (16 ramek cech + ich kontekst)

FRAGMENT_BYTES = 3 * BYTES_PER_S  # tyle mowy naraz trafia do lekkiego modelu
OVERLAP_BYTES = BYTES_PER_S  # wspólna część kolejnych fragmentów: imię na granicy nie ginie
NAME_STEP_BYTES = BYTES_PER_S  # co tyle mowy `WhisperNameDetector` szuka imienia
NAME_OVERLAP_BYTES = 2 * BYTES_PER_S  # poprzednia mowa: lekki model lepiej słyszy z kontekstem
PRE_ROLL_BYTES = BYTES_PER_S // 2  # dźwięk sprzed wykrytej mowy, żeby nie uciąć początku imienia

Samples = npt.NDArray[np.int16]


class WakeWordError(RuntimeError):
    """Błąd wykrywania wake word z komunikatem po polsku."""


class WakeDetector(Protocol):
    """Szuka wezwania w blokach PCM; `command` to treść wypowiedziana razem z nim."""

    command: str

    def feed(self, pcm: bytes) -> bool: ...


class WakeWordModel(Protocol):
    """Model podający wynik (0–1) dla kolejnej ramki `FRAME_SAMPLES` próbek."""

    def predict(self, x: Samples) -> dict[str, float]: ...


def load_wake_word_model() -> WakeWordModel:
    """Model „hey jarvis” dołączony do paczki openWakeWord (bez pobierania)."""
    import openwakeword  # import tu: ciężka biblioteka
    from openwakeword.model import Model

    with warnings.catch_warnings():
        # openWakeWord zawsze prosi też o CUDA; bez niej onnxruntime ostrzega i używa CPU
        warnings.filterwarnings("ignore", message=".*CUDAExecutionProvider.*")
        return Model(wakeword_model_paths=[openwakeword.models[WAKE_WORD]["model_path"]])


class WakeWordDetector:
    """Szuka „hey Jarvis” w ciągłym strumieniu bloków PCM (int16, mono, 16 kHz)."""

    command = ""  # openWakeWord nie zna słów wypowiedzianych po wezwaniu

    def __init__(
        self,
        threshold: float = DEFAULT_WAKE_THRESHOLD,
        loader: Callable[[], WakeWordModel] = load_wake_word_model,
    ) -> None:
        self._threshold = threshold
        try:
            self._model = loader()
        except Exception as exc:  # np. brak pliku modelu albo onnxruntime
            raise WakeWordError(f"Nie można wczytać modelu wake word: {exc}") from None
        self._pending = b""

    def feed(self, pcm: bytes) -> bool:
        """Dołóż blok próbek; `True`, gdy padło wake word (reszta bloku jest pomijana)."""
        self._pending += pcm
        while len(self._pending) >= FRAME_BYTES:
            frame, self._pending = self._pending[:FRAME_BYTES], self._pending[FRAME_BYTES:]
            if self._score(np.frombuffer(frame, dtype=np.int16)) >= self._threshold:
                self.reset()
                return True
        return False

    def reset(self) -> None:
        """Zapomnij dotychczasowe audio, żeby nie wykryć drugi raz tej samej wypowiedzi."""
        self._pending = b""
        for _ in range(FLUSH_FRAMES):  # `Model.reset()` nie czyści bufora cech audio
            self._score(np.zeros(FRAME_SAMPLES, dtype=np.int16))

    def _score(self, frame: Samples) -> float:
        """Wynik jedynego wczytanego modelu dla kolejnej ramki."""
        try:
            return float(max(self._model.predict(frame).values()))
        except Exception as exc:  # np. błąd onnxruntime w trakcie nasłuchu
            raise WakeWordError(f"Błąd wykrywania wake word: {exc}") from None


def fold(text: str) -> str:
    """Tekst małymi literami, bez polskich znaków."""
    decomposed = unicodedata.normalize("NFKD", text.lower().replace("ł", "l"))
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def text_after_wake_word(text: str, words: Collection[str]) -> str | None:
    """Treść po pierwszym słowie budzącym (pusta, gdy nic po nim nie ma); `None` bez niego.

    Wielkość liter, polskie znaki i interpunkcja nie mają znaczenia. Powtórzone zaraz potem
    imię („Jarvis, Jarvis!”) nie jest treścią.
    """
    text = unicodedata.normalize("NFC", text)
    names = [re.findall(r"\w+", fold(word)) for word in words]
    tokens = list(re.finditer(r"\w+", text))
    folded = [fold(token.group()) for token in tokens]

    def name_length(start: int) -> int:
        """Ile słów zajmuje imię zaczynające się od `start` (0: nie ma go tam)."""
        return max((len(n) for n in names if n == folded[start : start + len(n)]), default=0)

    position = next((i for i in range(len(tokens)) if name_length(i)), None)
    if position is None:
        return None
    while length := name_length(position):
        position += length
    return text[tokens[position].start() :].strip() if position < len(tokens) else ""


def mentions_wake_word(text: str, words: Collection[str]) -> bool:
    """Czy tekst zawiera słowo budzące, także odmienione („Jarvisa”)."""
    said = plain_words(fold(text))
    return any(plain_words(fold(word)) in said for word in words)


class WhisperWakeDetector:
    """Budzi, gdy w mowie padnie imię: VAD wycina mowę, a lekki model STT szuka w niej słów.

    Sprawdzane są kolejne fragmenty do 3 s. Gdy imię padło, a mówca mówi dalej, detektor czeka
    na koniec wypowiedzi. Jej treść (`command`) rozpoznaje dokładniejszy `transcribe_command`.
    """

    def __init__(
        self,
        transcribe: Callable[[Audio], str],
        transcribe_command: Callable[[Audio], str],
        new_vad: Callable[[], Detector],
        words: Collection[str] = DEFAULT_WAKE_WORDS,
    ) -> None:
        self._transcribe = transcribe
        self._transcribe_command = transcribe_command
        self._new_vad = new_vad
        self._words = words
        self.command = ""
        self._reset()

    def feed(self, pcm: bytes) -> bool:
        """Dołóż blok próbek; `True`, gdy padło imię i wypowiedź się skończyła."""
        self._audio += pcm
        ended = self._vad.feed(pcm)
        if self._vad.state is VadState.WAITING:
            del self._audio[:-PRE_ROLL_BYTES]
            return False
        if self._name_heard:
            if ended or len(self._audio) >= MAX_RECORDING_S * BYTES_PER_S:
                return self._wake(has_command=True)
            return False
        if not ended and len(self._audio) < FRAGMENT_BYTES:
            return False
        after = text_after_wake_word(self._transcribe(self._recorded()), self._words)
        if after is None:
            self._skip_fragment(ended)
        elif ended:
            return self._wake(has_command=bool(after))
        else:
            self._name_heard = True
        return False

    def _wake(self, has_command: bool) -> bool:
        """Zapisz treść wypowiedzianą po imieniu i przygotuj się na następne wezwanie."""
        self.command = ""
        if has_command:
            text = self._transcribe_command(self._recorded()).strip()
            after = text_after_wake_word(text, self._words)
            # Dokładniejszy model mógł zapisać imię inaczej: wtedy treścią jest cały tekst.
            self.command = text if after is None else after
        self._reset()
        return True

    def _skip_fragment(self, ended: bool) -> None:
        """Pomiń fragment bez imienia; po końcu wypowiedzi czekaj na nową mowę."""
        if ended:
            self._vad = self._new_vad()
        del self._audio[: -(PRE_ROLL_BYTES if ended else OVERLAP_BYTES)]

    def _reset(self) -> None:
        """Zapomnij dotychczasowe audio."""
        self._vad = self._new_vad()
        self._audio = bytearray()
        self._name_heard = False

    def _recorded(self) -> Audio:
        """Zebrane dotąd audio."""
        return Audio(bytes(self._audio), SAMPLE_RATE)


class WhisperNameDetector:
    """Szuka samego imienia i zgłasza je od razu, także w środku ciągłej mowy.

    Służy do przerywania Jarvisa: mikrofon słyszy wtedy jego głos, więc na koniec wypowiedzi
    nie można czekać. Sprawdzana jest każda nowa sekunda mowy razem z dwiema poprzednimi.
    """

    def __init__(
        self,
        transcribe: Callable[[Audio], str],
        new_vad: Callable[[], Detector],
        words: Collection[str] = DEFAULT_WAKE_WORDS,
    ) -> None:
        self._transcribe = transcribe
        self._new_vad = new_vad
        self._words = words
        self.reset()

    def reset(self) -> None:
        """Zapomnij dotychczasowe audio."""
        self._vad = self._new_vad()
        self._audio = bytearray()
        self._unchecked = 0  # bajty mowy od ostatniego sprawdzenia

    def feed(self, pcm: bytes) -> bool:
        """Dołóż dźwięk dowolnej długości; `True`, gdy padło imię. Najwyżej jedno użycie STT."""
        self._audio += pcm
        ended = self._feed_vad(pcm)
        speaking = self._vad.state is not VadState.WAITING
        if not ended and not speaking:
            del self._audio[:-PRE_ROLL_BYTES]
            return False
        self._unchecked += len(pcm)
        if not ended and self._unchecked < NAME_STEP_BYTES:
            return False
        text = self._transcribe(Audio(bytes(self._audio), SAMPLE_RATE))
        del self._audio[: -(NAME_OVERLAP_BYTES if speaking else PRE_ROLL_BYTES)]
        self._unchecked = 0
        return text_after_wake_word(text, self._words) is not None

    def _feed_vad(self, pcm: bytes) -> bool:
        """Podaj dźwięk do VAD krótkimi blokami; `True`, gdy skończyła się w nim wypowiedź."""
        ended = False
        for start in range(0, len(pcm), FRAME_BYTES):
            if self._vad.feed(pcm[start : start + FRAME_BYTES]):
                ended = True
                self._vad = self._new_vad()
        return ended


def wait_for_wake_word(recorder: Recorder, detector: WakeDetector) -> str:
    """Nasłuchuj mikrofonu, aż padnie wezwanie; mikrofon jest potem zamykany.

    Zwraca treść wypowiedzianą razem z wezwaniem (pustą, gdy jej nie było).

    Nasłuch trwa dowolnie długo, więc `recorder` nie powinien zbierać nagrania
    (`SoundDeviceRecorder(keep_audio=False)`).
    """
    blocks: SimpleQueue[bytes] = SimpleQueue()  # analiza poza wątkiem audio
    recorder.start(blocks.put)
    try:
        while not detector.feed(_next_block(blocks)):
            pass
    finally:
        recorder.stop()
    return detector.command


def _next_block(blocks: SimpleQueue[bytes]) -> bytes:
    """Kolejny blok z mikrofonu; zbyt długa przerwa → `MicrophoneError`."""
    try:
        return blocks.get(timeout=BLOCK_TIMEOUT_S)
    except Empty:
        raise MicrophoneError(MICROPHONE_STALLED_TEXT) from None
