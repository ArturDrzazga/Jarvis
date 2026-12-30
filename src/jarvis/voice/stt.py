"""Rozpoznawanie mowy (STT) lokalnie przez faster-whisper: audio → tekst po polsku."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Protocol

import numpy as np
import numpy.typing as npt

from jarvis.config import DEFAULT_STT_DEVICE, DEFAULT_STT_MODEL, REPO_DIR, Settings
from jarvis.voice.tts import Audio

LANGUAGE = "pl"
SAMPLE_RATE = 16000  # częstotliwość, której oczekuje Whisper
DOWNLOAD_DIR = REPO_DIR / "models" / "whisper"


class SttError(RuntimeError):
    """Błąd rozpoznawania mowy z komunikatem po polsku."""


class SegmentLike(Protocol):
    """Fragment transkrypcji (`faster_whisper.transcribe.Segment`)."""

    @property
    def text(self) -> str: ...


class WhisperLike(Protocol):
    """To, czego używamy z `faster_whisper.WhisperModel`."""

    def transcribe(
        self, audio: npt.NDArray[np.float32], language: str, vad_filter: bool
    ) -> tuple[Iterable[SegmentLike], object]: ...


ModelLoader = Callable[[str, str], WhisperLike]


def load_whisper_model(model: str, device: str) -> WhisperLike:
    """Wczytaj model faster-whisper; rozmiar modelu pobierany raz do `models/whisper/`."""
    from faster_whisper import WhisperModel  # import tu: ciężka biblioteka

    return WhisperModel(model, device=device, download_root=str(DOWNLOAD_DIR))


class Stt:
    """Rozpoznawanie mowy; model wczytywany leniwie przy pierwszym użyciu."""

    def __init__(
        self,
        model: str = DEFAULT_STT_MODEL,
        device: str = DEFAULT_STT_DEVICE,
        loader: ModelLoader = load_whisper_model,
    ) -> None:
        self._model_name = model
        self._device = device
        self._loader = loader
        self._model: WhisperLike | None = None

    @classmethod
    def from_settings(cls, settings: Settings, loader: ModelLoader = load_whisper_model) -> Stt:
        """STT z modelem i urządzeniem z konfiguracji (`.env`)."""
        return cls(settings.stt_model, settings.stt_device, loader)

    def load(self) -> None:
        """Wczytaj model od razu (przy pierwszym użyciu także go pobierz)."""
        self._get_model()

    def transcribe(self, audio: Audio) -> str:
        """Zamień audio na tekst (język polski). Nagranie bez mowy daje pusty tekst.

        `vad_filter` wycina fragmenty bez mowy, bo Whisper zmyśla na nich zdania.
        """
        if not audio.pcm:
            raise SttError("Brak audio do rozpoznania.")
        model = self._get_model()
        try:
            segments, _info = model.transcribe(
                to_whisper_input(audio), language=LANGUAGE, vad_filter=True
            )
            return " ".join(text for s in segments if (text := s.text.strip()))
        except (RuntimeError, ValueError, OSError) as exc:
            raise SttError(f"Nie udało się rozpoznać mowy: {exc}") from None

    def _get_model(self) -> WhisperLike:
        """Wczytany model (raz na obiekt)."""
        if self._model is None:
            try:
                self._model = self._loader(self._model_name, self._device)
            except Exception as exc:  # np. brak sieci przy pierwszym pobraniu modelu
                raise SttError(
                    f"Nie można wczytać modelu rozpoznawania mowy {self._model_name!r} "
                    f"na urządzeniu {self._device!r}: {exc}"
                ) from None
        return self._model


def to_whisper_input(audio: Audio) -> npt.NDArray[np.float32]:
    """Audio int16 → float32 w zakresie [-1, 1] przy 16 kHz (interpolacja liniowa).

    Tablica numpy trafia do faster-whisper bez dekodowania przez PyAV.
    """
    samples = np.frombuffer(audio.pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if audio.sample_rate == SAMPLE_RATE:
        return samples
    count = round(len(samples) * SAMPLE_RATE / audio.sample_rate)
    positions = np.arange(count) * (audio.sample_rate / SAMPLE_RATE)
    return np.interp(positions, np.arange(len(samples)), samples).astype(np.float32)
