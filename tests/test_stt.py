"""Testy modułu STT: jednostkowe z atrapą faster-whisper i `slow` z prawdziwymi modelami."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import numpy.typing as npt
import pytest

from jarvis.config import load_settings
from jarvis.voice import stt
from jarvis.voice.stt import LANGUAGE, SAMPLE_RATE, Stt, SttError, to_whisper_input
from jarvis.voice.tts import DEFAULT_MODEL_PATH, Audio, Tts

AUDIO = Audio(np.array([0, 16384, -32768, 32767], dtype=np.int16).tobytes(), 16000)

Samples = npt.NDArray[np.float32]


@dataclass
class FakeSegment:
    text: str


class FakeModel:
    def __init__(self, texts: list[str]) -> None:
        self.texts = texts
        self.calls: list[tuple[Samples, str]] = []
        self.vad_filters: list[bool] = []

    def transcribe(
        self, audio: Samples, language: str, vad_filter: bool = False
    ) -> tuple[list[FakeSegment], object]:
        self.calls.append((audio, language))
        self.vad_filters.append(vad_filter)
        return [FakeSegment(text) for text in self.texts], object()


def make_stt(model: FakeModel, loads: list[tuple[str, str]] | None = None) -> Stt:
    def loader(name: str, device: str) -> FakeModel:
        if loads is not None:
            loads.append((name, device))
        return model

    return Stt("base", "cpu", loader=loader)


# --- rozpoznawanie ---


def test_transcribe_joins_segments() -> None:
    model = FakeModel([" Utwórz zadanie", "  testowe. ", ""])
    assert make_stt(model).transcribe(AUDIO) == "Utwórz zadanie testowe."


def test_load_reads_model_once_before_first_use() -> None:
    loads: list[tuple[str, str]] = []
    speech_to_text = make_stt(FakeModel(["tekst"]), loads)
    speech_to_text.load()
    assert loads == [("base", "cpu")]
    speech_to_text.transcribe(AUDIO)
    assert len(loads) == 1


def test_transcribe_uses_polish() -> None:
    model = FakeModel(["tekst"])
    make_stt(model).transcribe(AUDIO)
    assert LANGUAGE == "pl"
    assert [language for _, language in model.calls] == ["pl"]


def test_transcribe_filters_out_non_speech() -> None:
    model = FakeModel(["tekst"])
    make_stt(model).transcribe(AUDIO)
    assert model.vad_filters == [True]


def test_transcribe_sends_float32_samples() -> None:
    model = FakeModel(["tekst"])
    make_stt(model).transcribe(AUDIO)
    samples, _ = model.calls[0]
    assert samples.dtype == np.float32
    assert samples.tolist() == [0.0, 0.5, -1.0, 32767 / 32768]


# --- przygotowanie audio ---


def test_whisper_input_keeps_16khz() -> None:
    assert SAMPLE_RATE == 16000
    assert to_whisper_input(AUDIO).tolist() == [0.0, 0.5, -1.0, 32767 / 32768]


def test_whisper_input_resamples_to_16khz() -> None:
    rate = 22050
    seconds = np.arange(rate) / rate  # 1 s sinusa 440 Hz
    pcm = (np.sin(2 * np.pi * 440 * seconds) * 16000).astype(np.int16).tobytes()
    samples = to_whisper_input(Audio(pcm, rate))
    assert samples.dtype == np.float32
    assert len(samples) == SAMPLE_RATE
    expected = np.sin(2 * np.pi * 440 * np.arange(SAMPLE_RATE) / SAMPLE_RATE) * 16000 / 32768
    assert np.abs(samples - expected).max() < 0.01


def test_silence_gives_empty_text() -> None:
    assert make_stt(FakeModel([])).transcribe(AUDIO) == ""


def test_empty_audio_is_error() -> None:
    model = FakeModel(["tekst"])
    with pytest.raises(SttError, match="Brak audio"):
        make_stt(model).transcribe(Audio(b"", 16000))
    assert model.calls == []


def test_model_loaded_once_with_name_and_device() -> None:
    loads: list[tuple[str, str]] = []
    recognizer = make_stt(FakeModel(["a"]), loads)
    recognizer.transcribe(AUDIO)
    recognizer.transcribe(AUDIO)
    assert loads == [("base", "cpu")]


def test_load_error_has_polish_message() -> None:
    def loader(name: str, device: str) -> FakeModel:
        raise RuntimeError("CUDA niedostępna")

    with pytest.raises(SttError, match="Nie można wczytać modelu .*'cuda'.*CUDA niedostępna"):
        Stt("small", "cuda", loader=loader).transcribe(AUDIO)


def test_any_load_error_has_polish_message() -> None:
    class OfflineError(Exception):  # np. błąd huggingface_hub bez sieci, spoza OSError
        pass

    def loader(name: str, device: str) -> FakeModel:
        raise OfflineError("brak sieci")

    with pytest.raises(SttError, match="Nie można wczytać modelu .*'small'.*brak sieci"):
        Stt("small", "cpu", loader=loader).transcribe(AUDIO)


def test_transcription_error_has_polish_message() -> None:
    class BrokenModel:
        def transcribe(
            self, audio: Samples, language: str, vad_filter: bool
        ) -> tuple[Iterator[FakeSegment], None]:
            def segments() -> Iterator[FakeSegment]:
                raise RuntimeError("zepsuty dekoder")
                yield FakeSegment("")

            return segments(), None

    with pytest.raises(SttError, match="Nie udało się rozpoznać mowy: zepsuty dekoder"):
        Stt(loader=lambda name, device: BrokenModel()).transcribe(AUDIO)


# --- konfiguracja ---


def test_from_settings_uses_env(tmp_path: Path) -> None:
    settings = load_settings(
        environ={
            "JARVIS_VAULT_DIR": str(tmp_path),
            "JARVIS_STT_MODEL": "medium",
            "JARVIS_STT_DEVICE": "auto",
        },
        env_file=None,
    )
    loads: list[tuple[str, str]] = []

    def loader(name: str, device: str) -> FakeModel:
        loads.append((name, device))
        return FakeModel(["ok"])

    assert Stt.from_settings(settings, loader).transcribe(AUDIO) == "ok"
    assert loads == [("medium", "auto")]


def test_default_loader_uses_models_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[tuple[str, dict[str, str]]] = []

    class FakeWhisperModel:
        def __init__(self, model: str, **kwargs: str) -> None:
            created.append((model, kwargs))

    import faster_whisper

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    stt.load_whisper_model("small", "cpu")
    assert created == [("small", {"device": "cpu", "download_root": str(stt.DOWNLOAD_DIR)})]
    assert stt.DOWNLOAD_DIR.parent.name == "models"


# --- prawdziwe modele ---


@pytest.mark.slow
def test_piper_to_whisper_round_trip() -> None:
    if not DEFAULT_MODEL_PATH.is_file():
        pytest.fail("Brak modelu: uruchom uv run python scripts/download_models.py")
    audio = Tts().synthesize("Utwórz zadanie testowe.")
    text = Stt.from_settings(load_settings()).transcribe(audio)
    assert "zadanie" in text.lower()


@pytest.mark.slow
def test_silence_and_noise_give_empty_text() -> None:
    count = 5 * SAMPLE_RATE
    # Na tym szumie model `small` bez `vad_filter` zmyśla „Dzień dobry.”.
    noise = np.random.default_rng(0).normal(0, 0.01, count)
    pcm = (noise * 32767).astype(np.int16).tobytes()
    recognizer = Stt()
    assert recognizer.transcribe(Audio(bytes(count * 2), SAMPLE_RATE)) == ""
    assert recognizer.transcribe(Audio(pcm, SAMPLE_RATE)) == ""
