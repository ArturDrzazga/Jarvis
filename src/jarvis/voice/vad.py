"""Wykrywanie końca wypowiedzi (VAD) lokalnie przez Silero: ciąg próbek → „mówca skończył”."""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt

from jarvis.config import DEFAULT_VAD_SILENCE_MS
from jarvis.voice.stt import SAMPLE_RATE
from jarvis.voice.tts import SAMPLE_WIDTH

FRAME_SAMPLES = 512  # rozmiar ramki wymagany przez Silero przy 16 kHz
CONTEXT_SAMPLES = 64  # końcówka poprzedniej ramki doklejana przed bieżącą
FRAME_MS = FRAME_SAMPLES * 1000 // SAMPLE_RATE
FRAME_BYTES = FRAME_SAMPLES * SAMPLE_WIDTH
SPEECH_THRESHOLD = 0.5  # od tego prawdopodobieństwa ramka jest mową
SILENCE_THRESHOLD = 0.35  # poniżej zaczyna się cisza (pomiędzy: stan bez zmian)

Samples = npt.NDArray[np.float32]


class VadError(RuntimeError):
    """Błąd wykrywania mowy z komunikatem po polsku."""


class VadState(Enum):
    """Stan nagrania według VAD."""

    WAITING = "waiting"  # jeszcze nikt nie mówił
    SPEAKING = "speaking"
    PAUSE = "pause"  # cisza po mowie, krótsza niż limit
    ENDED = "ended"


class EndOfSpeech:
    """Maszyna stanów: prawdopodobieństwa mowy kolejnych ramek → koniec wypowiedzi.

    Koniec następuje po ciszy dłuższej niż `silence_ms`, ale dopiero gdy była mowa.
    """

    def __init__(self, silence_ms: int = DEFAULT_VAD_SILENCE_MS) -> None:
        self._silence_ms = silence_ms
        self._quiet_ms = 0
        self.speech_ms = 0  # łączny czas mowy, bez pauz
        self.state = VadState.WAITING

    def update(self, probability: float) -> VadState:
        """Uwzględnij jedną ramkę i zwróć nowy stan (`ENDED` jest końcowy)."""
        if self.state is VadState.ENDED:
            return self.state
        if probability >= SPEECH_THRESHOLD:
            self.state = VadState.SPEAKING
            self._quiet_ms = 0
        elif self.state is VadState.SPEAKING and probability < SILENCE_THRESHOLD:
            self.state = VadState.PAUSE
        if self.state is VadState.SPEAKING:
            self.speech_ms += FRAME_MS
        if self.state is VadState.PAUSE:
            self._quiet_ms += FRAME_MS
            if self._quiet_ms > self._silence_ms:
                self.state = VadState.ENDED
        return self.state


class SpeechModel(Protocol):
    """Model podający prawdopodobieństwo mowy w ramce `FRAME_SAMPLES` próbek."""

    def __call__(self, frame: Samples) -> float: ...


def load_silero_session() -> Any:
    """Sesja ONNX z modelem Silero VAD dołączonym do paczki faster-whisper."""
    from faster_whisper.vad import get_vad_model  # import tu: ciężka biblioteka

    return get_vad_model().session


class SileroModel:
    """Silero VAD ramka po ramce; pamięta stan sieci, więc jeden obiekt = jedno nagranie."""

    def __init__(self, loader: Callable[[], Any] = load_silero_session) -> None:
        try:
            self._session = loader()
        except Exception as exc:  # np. brak pliku modelu albo onnxruntime
            raise VadError(f"Nie można wczytać modelu wykrywania mowy: {exc}") from None
        self._h = np.zeros((1, 1, 128), dtype=np.float32)
        self._c = np.zeros((1, 1, 128), dtype=np.float32)
        self._context = np.zeros(CONTEXT_SAMPLES, dtype=np.float32)

    def __call__(self, frame: Samples) -> float:
        """Prawdopodobieństwo mowy (0–1) w kolejnej ramce nagrania."""
        batch = np.concatenate([self._context, frame])[np.newaxis, :]
        try:
            output, self._h, self._c = self._session.run(
                None, {"input": batch, "h": self._h, "c": self._c}
            )
        except Exception as exc:  # np. błąd onnxruntime w trakcie nagrania
            raise VadError(f"Błąd wykrywania mowy: {exc}") from None
        self._context = frame[-CONTEXT_SAMPLES:]
        return float(np.asarray(output).reshape(-1)[0])


class SpeechEndDetector:
    """Koniec jednego nagrania: przyjmuje bloki PCM (int16, mono, 16 kHz) dowolnej długości."""

    def __init__(
        self, silence_ms: int = DEFAULT_VAD_SILENCE_MS, model: SpeechModel | None = None
    ) -> None:
        self._model = model if model is not None else SileroModel()
        self._machine = EndOfSpeech(silence_ms)
        self._pending = b""

    @property
    def state(self) -> VadState:
        """Bieżący stan nagrania."""
        return self._machine.state

    @property
    def speech_ms(self) -> int:
        """Ile dotąd było mowy (bez pauz), w milisekundach."""
        return self._machine.speech_ms

    def feed(self, pcm: bytes) -> bool:
        """Dołóż blok próbek; `True`, gdy nagranie należy zakończyć."""
        self._pending += pcm
        while len(self._pending) >= FRAME_BYTES and self.state is not VadState.ENDED:
            frame, self._pending = self._pending[:FRAME_BYTES], self._pending[FRAME_BYTES:]
            samples = np.frombuffer(frame, dtype=np.int16).astype(np.float32) / 32768.0
            self._machine.update(self._model(samples))
        return self.state is VadState.ENDED
