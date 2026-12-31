"""Rozpoznawanie mowy (STT) lokalnie przez faster-whisper: audio → tekst po polsku."""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Iterable
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import numpy as np
import numpy.typing as npt

from jarvis.config import (
    DEFAULT_STT_DEVICE,
    REPO_DIR,
    STT_GPU_COMPUTE_TYPES,
    Settings,
)
from jarvis.voice.hints import load_stt_hints
from jarvis.voice.tts import Audio

if TYPE_CHECKING:
    from faster_whisper import WhisperModel

logger = logging.getLogger(__name__)

LANGUAGE = "pl"
SAMPLE_RATE = 16000  # częstotliwość, której oczekuje Whisper
GPU_MODEL = "medium"  # wybór na podstawie docs/voice-benchmark.md
CPU_MODEL = "small"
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
        self,
        audio: npt.NDArray[np.float32],
        language: str,
        vad_filter: bool,
        hotwords: str | None,
    ) -> tuple[Iterable[SegmentLike], object]: ...


ModelLoader = Callable[[str, str, str], WhisperLike]


def load_whisper_model(model: str, device: str, compute_type: str) -> WhisperLike:
    """Wczytaj model faster-whisper; rozmiar modelu pobierany raz do `models/whisper/`.

    Na `cuda` od razu sprawdza, czy karta naprawdę liczy.
    """
    from faster_whisper import WhisperModel  # import tu: ciężka biblioteka

    if device != "cpu":
        add_cuda_libraries()
    whisper = WhisperModel(
        model, device=device, compute_type=compute_type, download_root=str(DOWNLOAD_DIR)
    )
    if device != "cpu":
        _check_gpu(whisper)
    return whisper


def default_model(device: str) -> str:
    """Model dobrany do urządzenia: `medium` na GPU, `small` na CPU."""
    return CPU_MODEL if device == "cpu" else GPU_MODEL


def default_compute_type(device: str) -> str:
    """Typ obliczeń dobrany do urządzenia: `float16` na GPU, `int8` na CPU."""
    return "int8" if device == "cpu" else "float16"


def cuda_library_dirs() -> list[Path]:
    """Katalogi DLL z pakietów `nvidia-cublas-cu12` i `nvidia-cudnn-cu12` (Windows)."""
    spec = find_spec("nvidia")
    if spec is None:
        return []
    roots = [Path(root) for root in spec.submodule_search_locations or ()]
    return sorted(path for root in roots for path in root.glob("*/bin") if path.is_dir())


def add_cuda_libraries() -> None:
    """Dopisz biblioteki CUDA na początek `PATH` procesu (tylko Windows, bez powtórzeń).

    CTranslate2 ładuje cuBLAS przez `LoadLibrary`, które nie widzi `os.add_dll_directory`.
    """
    if sys.platform != "win32":
        return
    current = os.environ.get("PATH", "")
    known = current.split(os.pathsep)
    missing = [str(path) for path in cuda_library_dirs() if str(path) not in known]
    if missing:
        os.environ["PATH"] = os.pathsep.join([*missing, current])


def _check_gpu(whisper: WhisperModel) -> None:
    """Zakoduj sekundę ciszy: brak bibliotek CUDA wychodzi dopiero przy liczeniu.

    Samo kodowanie, bo pełna transkrypcja ciszy trwa wiele sekund.
    """
    whisper.encode(whisper.feature_extractor(np.zeros(SAMPLE_RATE, dtype=np.float32)))


class Stt:
    """Rozpoznawanie mowy; model wczytywany leniwie przy pierwszym użyciu.

    Urządzenie `auto` oznacza GPU, a gdy ono zawiedzie (także w trakcie pracy) — CPU.
    Bez podanego modelu i typu obliczeń oba są dobierane do urządzenia.
    `hints` to słowa („Jarvis, GitHub”), które model ma częściej rozpoznawać.
    """

    def __init__(
        self,
        model: str | None = None,
        device: str = DEFAULT_STT_DEVICE,
        compute_type: str | None = None,
        loader: ModelLoader = load_whisper_model,
        hints: str | None = None,
    ) -> None:
        self._auto = device == "auto"
        self._device = "cuda" if self._auto else device
        self._default_model = model is None
        self._model_name = model or default_model(self._device)
        self._compute_type = compute_type or default_compute_type(self._device)
        self._loader = loader
        self._hints = hints
        self._model: WhisperLike | None = None

    @classmethod
    def from_settings(cls, settings: Settings, loader: ModelLoader = load_whisper_model) -> Stt:
        """STT z konfiguracji (`.env`) i z podpowiedzią z prywatnego `stt-hints.txt`."""
        return cls(
            settings.stt_model,
            settings.stt_device,
            settings.stt_compute_type,
            loader,
            load_stt_hints(settings.private_dir),
        )

    @property
    def device(self) -> str:
        """Używane urządzenie: `cuda` albo `cpu` (dla `auto` pewne dopiero po wczytaniu)."""
        return self._device

    def load(self) -> None:
        """Wczytaj model od razu (przy pierwszym użyciu także go pobierz)."""
        self._get_model()

    def transcribe(self, audio: Audio) -> str:
        """Zamień audio na tekst (język polski). Nagranie bez mowy daje pusty tekst.

        `vad_filter` wycina fragmenty bez mowy, bo Whisper zmyśla na nich zdania.
        """
        if not audio.pcm:
            raise SttError("Brak audio do rozpoznania.")
        samples = to_whisper_input(audio)
        model = self._get_model()
        try:
            return _recognize(model, samples, self._hints)
        except (RuntimeError, ValueError, OSError) as exc:
            if not self._can_use_cpu():
                raise SttError(f"Nie udało się rozpoznać mowy: {exc}") from None
            self._switch_to_cpu(exc)  # np. gra zajęła pamięć karty
        return self.transcribe(audio)

    def _get_model(self) -> WhisperLike:
        """Wczytany model (raz na obiekt)."""
        if self._model is None:
            try:
                self._model = self._loader(self._model_name, self._device, self._compute_type)
            except Exception as exc:  # np. brak sieci przy pierwszym pobraniu modelu
                if not self._can_use_cpu():
                    raise SttError(
                        f"Nie można wczytać modelu rozpoznawania mowy {self._model_name!r} "
                        f"na urządzeniu {self._device!r}: {exc}"
                    ) from None
                self._switch_to_cpu(exc)
                return self._get_model()
            logger.info(
                "Model mowy %s działa na %s (%s).",
                self._model_name,
                self._device,
                self._compute_type,
            )
        return self._model

    def _can_use_cpu(self) -> bool:
        """Czy wolno przejść z GPU na CPU (tylko `auto`, raz)."""
        return self._auto and self._device != "cpu"

    def _switch_to_cpu(self, reason: Exception) -> None:
        """Porzuć GPU do końca życia obiektu i zapisz powód w logu."""
        logger.warning(
            "GPU niedostępne dla modelu mowy %s, używam CPU: %s", self._model_name, reason
        )
        self._model = None
        self._device = "cpu"
        if self._default_model:  # `medium` jest na CPU za wolny
            self._model_name = default_model("cpu")
        if self._compute_type in STT_GPU_COMPUTE_TYPES:  # CPU ich nie obsługuje
            self._compute_type = default_compute_type("cpu")


def _recognize(model: WhisperLike, samples: npt.NDArray[np.float32], hints: str | None) -> str:
    """Tekst ze wszystkich fragmentów nagrania.

    `hotwords` działa w każdym oknie 30 s, a `initial_prompt` tylko w pierwszym.
    """
    segments, _info = model.transcribe(samples, language=LANGUAGE, vad_filter=True, hotwords=hints)
    return " ".join(text for s in segments if (text := s.text.strip()))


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
