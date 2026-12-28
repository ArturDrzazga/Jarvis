"""Wykrywanie „hey Jarvis” lokalnie przez openWakeWord; audio nie opuszcza komputera."""

from __future__ import annotations

import warnings
from collections.abc import Callable
from queue import Empty, SimpleQueue
from typing import Protocol

import numpy as np
import numpy.typing as npt

from jarvis.config import DEFAULT_WAKE_THRESHOLD
from jarvis.voice.ptt import BLOCK_TIMEOUT_S, MICROPHONE_STALLED_TEXT, MicrophoneError, Recorder
from jarvis.voice.tts import SAMPLE_WIDTH

WAKE_WORD = "hey_jarvis"
FRAME_SAMPLES = 1280  # krok openWakeWord: 80 ms przy 16 kHz
FRAME_BYTES = FRAME_SAMPLES * SAMPLE_WIDTH
FLUSH_FRAMES = 25  # 2 s ciszy: więcej niż okno modelu (16 ramek cech + ich kontekst)

Samples = npt.NDArray[np.int16]


class WakeWordError(RuntimeError):
    """Błąd wykrywania wake word z komunikatem po polsku."""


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
    """Szuka wake word w ciągłym strumieniu bloków PCM (int16, mono, 16 kHz)."""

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


def wait_for_wake_word(recorder: Recorder, detector: WakeWordDetector) -> None:
    """Nasłuchuj mikrofonu, aż padnie wake word; mikrofon jest potem zamykany.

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


def _next_block(blocks: SimpleQueue[bytes]) -> bytes:
    """Kolejny blok z mikrofonu; zbyt długa przerwa → `MicrophoneError`."""
    try:
        return blocks.get(timeout=BLOCK_TIMEOUT_S)
    except Empty:
        raise MicrophoneError(MICROPHONE_STALLED_TEXT) from None
