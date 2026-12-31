"""Synteza mowy (TTS) lokalnie przez Piper: tekst → audio PCM 16 bit mono."""

from __future__ import annotations

import time
import wave
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from jarvis.config import DEFAULT_TTS_VOICE, REPO_DIR

VOICES_DIR = REPO_DIR / "models" / "piper"
DEFAULT_MODEL_PATH = VOICES_DIR / f"{DEFAULT_TTS_VOICE}.onnx"
SAMPLE_SENTENCE = "Dzień dobry. Masz dzisiaj dwa zadania i jedno spotkanie o piętnastej."
SAMPLE_WIDTH = 2  # bajty na próbkę (int16)
STOP_CHECK_S = 0.02  # co tyle sprawdzane jest przerwanie odtwarzania


class TtsError(RuntimeError):
    """Błąd syntezy lub odtwarzania mowy z komunikatem po polsku."""


class NoSpeechError(TtsError):
    """Tekst nie ma nic do wypowiedzenia, np. sama interpunkcja."""


class AudioChunkLike(Protocol):
    """Fragment audio zwracany przez Piper (`piper_tts.AudioChunk`)."""

    @property
    def sample_rate(self) -> int: ...
    @property
    def sample_width(self) -> int: ...
    @property
    def sample_channels(self) -> int: ...
    @property
    def audio_int16_bytes(self) -> bytes: ...


class VoiceLike(Protocol):
    """To, czego używamy z `piper_tts.PiperVoice`."""

    def synthesize(self, text: str) -> Iterable[AudioChunkLike]: ...


VoiceLoader = Callable[[Path], VoiceLike]


@dataclass(frozen=True)
class Audio:
    """Audio PCM 16 bit, mono."""

    pcm: bytes
    sample_rate: int

    @property
    def duration_s(self) -> float:
        """Długość nagrania w sekundach."""
        return len(self.pcm) / (SAMPLE_WIDTH * self.sample_rate)

    def save_wav(self, path: Path) -> None:
        """Zapisz audio jako plik WAV."""
        with wave.open(str(path), "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(SAMPLE_WIDTH)
            wav_file.setframerate(self.sample_rate)
            wav_file.writeframes(self.pcm)


def voice_path(name: str) -> Path:
    """Plik modelu głosu o podanej nazwie, np. `pl_PL-gosia-medium`."""
    return VOICES_DIR / f"{name}.onnx"


def available_voices() -> list[str]:
    """Nazwy pobranych głosów, alfabetycznie."""
    return sorted(path.stem for path in VOICES_DIR.glob("*.onnx"))


def load_piper_voice(model_path: Path) -> VoiceLike:
    """Wczytaj głos Piper z pliku `.onnx` (konfiguracja z `<model>.onnx.json`)."""
    from piper_tts import PiperVoice  # import tu: ciężka biblioteka, ładowana tylko do syntezy

    return PiperVoice.load(model_path)


class Tts:
    """Synteza mowy; głos wczytywany leniwie przy pierwszym użyciu."""

    def __init__(
        self, model_path: Path = DEFAULT_MODEL_PATH, loader: VoiceLoader = load_piper_voice
    ) -> None:
        self._model_path = model_path
        self._loader = loader
        self._voice: VoiceLike | None = None

    def synthesize(self, text: str) -> Audio:
        """Zamień tekst na audio. Pusty tekst, brak modelu lub błąd Pipera → `TtsError`."""
        if not text.strip():
            raise NoSpeechError("Brak tekstu do wypowiedzenia.")
        voice = self._get_voice()
        try:
            chunks = list(voice.synthesize(text))
        except Exception as exc:  # np. błąd onnxruntime
            raise TtsError(f"Nie udało się zsyntezować mowy: {exc}") from None
        if not chunks:
            raise NoSpeechError("Piper nie zwrócił audio dla tego tekstu.")
        return _join(chunks)

    def _get_voice(self) -> VoiceLike:
        """Wczytany głos (raz na obiekt)."""
        if self._voice is None:
            if not self._model_path.is_file():
                raise TtsError(
                    f"Brak modelu głosu {self._model_path}. "
                    f"Pobrane głosy: {', '.join(available_voices()) or 'brak'}. "
                    "Uruchom: uv run python scripts/download_models.py"
                )
            try:
                self._voice = self._loader(self._model_path)
            except Exception as exc:  # np. brak pliku `.onnx.json` albo uszkodzony model
                raise TtsError(
                    f"Nie można wczytać modelu głosu {self._model_path}: {exc}. Usuń pliki "
                    "głosu z tego katalogu i uruchom: uv run python scripts/download_models.py"
                ) from None
        return self._voice


def _join(chunks: list[AudioChunkLike]) -> Audio:
    """Połącz fragmenty w jedno audio; sprawdź, że format jest jednolity."""
    rate = chunks[0].sample_rate
    for chunk in chunks:
        if (chunk.sample_rate, chunk.sample_width, chunk.sample_channels) != (
            rate,
            SAMPLE_WIDTH,
            1,
        ):
            raise TtsError("Nieoczekiwany format audio z Pipera.")
    return Audio(b"".join(chunk.audio_int16_bytes for chunk in chunks), rate)


def play_sounddevice(
    audio: Audio, stopped: Callable[[], bool] | None = None, sd: Any = None
) -> None:
    """Odtwórz audio na domyślnym wyjściu i poczekaj do końca (`sd` do testów).

    Gdy w trakcie `stopped` zwróci `True`, dźwięk milknie od razu.
    """
    import numpy as np

    if sd is None:
        try:
            import sounddevice as sd
        except OSError as exc:  # brak biblioteki PortAudio w systemie
            raise TtsError(f"Nie można odtworzyć dźwięku: {exc}") from None
    try:
        sd.play(np.frombuffer(audio.pcm, dtype=np.int16), audio.sample_rate)
        while stopped is not None and sd.get_stream().active:
            if stopped():
                sd.get_stream().abort()  # `stop` dograłby jeszcze bufor
                break
            time.sleep(STOP_CHECK_S)
        sd.wait()
    except sd.PortAudioError as exc:
        raise TtsError(f"Nie można odtworzyć dźwięku: {exc}") from None
