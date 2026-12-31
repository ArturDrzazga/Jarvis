"""Testy modułu STT: jednostkowe z atrapą faster-whisper i `slow` z prawdziwymi modelami."""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import numpy.typing as npt
import pytest

from jarvis.config import load_settings
from jarvis.voice import stt
from jarvis.voice.hints import HINTS_FILE
from jarvis.voice.stt import LANGUAGE, SAMPLE_RATE, Stt, SttError, to_whisper_input
from jarvis.voice.tts import Audio, Tts, voice_path

# Głos, na którym powstały testy z prawdziwymi modelami (niezależny od domyślnego).
REFERENCE_VOICE = voice_path("pl_PL-darkman-medium")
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
        self.hotwords: list[str | None] = []

    def transcribe(
        self,
        audio: Samples,
        language: str,
        vad_filter: bool = False,
        hotwords: str | None = None,
    ) -> tuple[list[FakeSegment], object]:
        self.calls.append((audio, language))
        self.vad_filters.append(vad_filter)
        self.hotwords.append(hotwords)
        return [FakeSegment(text) for text in self.texts], object()


def make_stt(model: FakeModel, loads: list[tuple[str, str]] | None = None) -> Stt:
    def loader(name: str, device: str, compute_type: str) -> FakeModel:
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
    def loader(name: str, device: str, compute_type: str) -> FakeModel:
        raise RuntimeError("CUDA niedostępna")

    with pytest.raises(SttError, match="Nie można wczytać modelu .*'cuda'.*CUDA niedostępna"):
        Stt("small", "cuda", loader=loader).transcribe(AUDIO)


def test_any_load_error_has_polish_message() -> None:
    class OfflineError(Exception):  # np. błąd huggingface_hub bez sieci, spoza OSError
        pass

    def loader(name: str, device: str, compute_type: str) -> FakeModel:
        raise OfflineError("brak sieci")

    with pytest.raises(SttError, match="Nie można wczytać modelu .*'small'.*brak sieci"):
        Stt("small", "cpu", loader=loader).transcribe(AUDIO)


def test_transcription_error_has_polish_message() -> None:
    class BrokenModel:
        def transcribe(
            self, audio: Samples, language: str, vad_filter: bool, hotwords: str | None
        ) -> tuple[Iterator[FakeSegment], None]:
            def segments() -> Iterator[FakeSegment]:
                raise RuntimeError("zepsuty dekoder")
                yield FakeSegment("")

            return segments(), None

    with pytest.raises(SttError, match="Nie udało się rozpoznać mowy: zepsuty dekoder"):
        Stt(loader=lambda name, device, compute_type: BrokenModel()).transcribe(AUDIO)


# --- wybór urządzenia ---


class FailingModel:
    """Model wczytany na GPU, który przestaje działać przy rozpoznawaniu."""

    def transcribe(
        self, audio: Samples, language: str, vad_filter: bool, hotwords: str | None
    ) -> tuple[list[FakeSegment], object]:
        raise RuntimeError("CUDA out of memory")


def make_device_stt(device: str, models: dict[str, object], loads: list[str]) -> Stt:
    """STT, którego loader oddaje model dla urządzenia albo rzuca podany wyjątek."""

    def loader(name: str, device: str, compute_type: str) -> FakeModel:
        loads.append(device)
        model = models[device]
        if isinstance(model, Exception):
            raise model
        return model  # type: ignore[return-value]

    return Stt("small", device, loader=loader)


def test_auto_uses_gpu_when_it_works(caplog: pytest.LogCaptureFixture) -> None:
    loads: list[str] = []
    recognizer = make_device_stt("auto", {"cuda": FakeModel(["z karty"])}, loads)
    with caplog.at_level(logging.WARNING):
        assert recognizer.transcribe(AUDIO) == "z karty"
    assert loads == ["cuda"]
    assert recognizer.device == "cuda"
    assert caplog.records == []


def test_auto_falls_back_to_cpu_and_logs_reason(caplog: pytest.LogCaptureFixture) -> None:
    loads: list[str] = []
    models = {"cuda": RuntimeError("brak cublas64_12.dll"), "cpu": FakeModel(["z procesora"])}
    recognizer = make_device_stt("auto", models, loads)
    with caplog.at_level(logging.WARNING):
        assert recognizer.transcribe(AUDIO) == "z procesora"
        recognizer.transcribe(AUDIO)
    assert loads == ["cuda", "cpu"]  # GPU nie jest próbowane ponownie
    assert recognizer.device == "cpu"
    [record] = caplog.records
    assert "używam CPU: brak cublas64_12.dll" in record.getMessage()


def test_auto_switches_to_cpu_when_gpu_fails_during_work(
    caplog: pytest.LogCaptureFixture,
) -> None:
    loads: list[str] = []
    models = {"cuda": FailingModel(), "cpu": FakeModel(["z procesora"])}
    recognizer = make_device_stt("auto", models, loads)
    with caplog.at_level(logging.WARNING):
        assert recognizer.transcribe(AUDIO) == "z procesora"
    assert loads == ["cuda", "cpu"]
    assert "CUDA out of memory" in caplog.text


def test_auto_reports_error_when_cpu_fails_too() -> None:
    loads: list[str] = []
    models = {"cuda": RuntimeError("brak karty"), "cpu": RuntimeError("brak sieci")}
    with pytest.raises(SttError, match="'cpu': brak sieci"):
        make_device_stt("auto", models, loads).load()
    assert loads == ["cuda", "cpu"]


@pytest.mark.parametrize("device", ["cuda", "cpu"])
def test_explicit_device_has_no_fallback(device: str) -> None:
    loads: list[str] = []
    models = {"cuda": FailingModel(), "cpu": FailingModel()}
    with pytest.raises(SttError, match="Nie udało się rozpoznać mowy"):
        make_device_stt(device, models, loads).transcribe(AUDIO)
    assert loads == [device]


# --- model domyślny ---


@pytest.mark.parametrize(
    ("model", "device", "expected"),
    [
        (None, "cuda", "medium"),
        (None, "auto", "medium"),
        (None, "cpu", "small"),
        ("large-v3", "cuda", "large-v3"),
        ("base", "cpu", "base"),
    ],
)
def test_default_model_matches_device(model: str | None, device: str, expected: str) -> None:
    used: list[str] = []

    def loader(name: str, device: str, compute_type: str) -> FakeModel:
        used.append(name)
        return FakeModel(["ok"])

    Stt(model, device, loader=loader).load()
    assert used == [expected]


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (None, [("medium", "cuda", "float16"), ("small", "cpu", "int8")]),
        ("medium", [("medium", "cuda", "float16"), ("medium", "cpu", "int8")]),  # wybór Artura
    ],
)
def test_fallback_to_cpu_uses_lighter_default_model(
    model: str | None, expected: list[tuple[str, str, str]]
) -> None:
    used: list[tuple[str, str, str]] = []

    def loader(name: str, device: str, compute_type: str) -> FakeModel:
        used.append((name, device, compute_type))
        if device == "cuda":
            raise RuntimeError("brak karty")
        return FakeModel(["ok"])

    assert Stt(model, "auto", loader=loader).transcribe(AUDIO) == "ok"
    assert used == expected


# --- typ obliczeń ---


@pytest.mark.parametrize(
    ("device", "compute_type", "expected"),
    [
        ("cuda", None, "float16"),
        ("auto", None, "float16"),
        ("cpu", None, "int8"),
        ("cuda", "int8_float16", "int8_float16"),
        ("cpu", "float32", "float32"),
    ],
)
def test_compute_type_matches_device(device: str, compute_type: str | None, expected: str) -> None:
    used: list[str] = []

    def loader(name: str, device: str, compute_type: str) -> FakeModel:
        used.append(compute_type)
        return FakeModel(["ok"])

    Stt("small", device, compute_type, loader).load()
    assert used == [expected]


@pytest.mark.parametrize(
    ("compute_type", "expected"),
    [
        (None, [("cuda", "float16"), ("cpu", "int8")]),
        ("int8_float16", [("cuda", "int8_float16"), ("cpu", "int8")]),  # CPU go nie obsługuje
        ("float32", [("cuda", "float32"), ("cpu", "float32")]),
    ],
)
def test_fallback_to_cpu_uses_type_supported_there(
    compute_type: str | None, expected: list[tuple[str, str]]
) -> None:
    used: list[tuple[str, str]] = []

    def loader(name: str, device: str, compute_type: str) -> FakeModel:
        used.append((device, compute_type))
        if device == "cuda":
            raise RuntimeError("brak karty")
        return FakeModel(["ok"])

    Stt("small", "auto", compute_type, loader).load()
    assert used == expected


# --- biblioteki CUDA ---


def fake_nvidia(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Atrapa pakietów NVIDIA; zwraca katalogi z DLL."""
    from types import SimpleNamespace

    dirs = [tmp_path / name / "bin" for name in ("cublas", "cudnn")]
    for path in dirs:
        path.mkdir(parents=True)
    spec = SimpleNamespace(submodule_search_locations=[str(tmp_path)])
    monkeypatch.setattr(stt, "find_spec", lambda name: spec)
    return [str(path) for path in dirs]


def test_cuda_libraries_go_first_on_path_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dirs = fake_nvidia(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PATH", "stary")
    stt.add_cuda_libraries()
    stt.add_cuda_libraries()
    assert os.environ["PATH"].split(os.pathsep) == [*dirs, "stary"]


def test_cuda_libraries_only_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_nvidia(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("PATH", "stary")
    stt.add_cuda_libraries()
    assert os.environ["PATH"] == "stary"


def test_missing_nvidia_packages_leave_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stt, "find_spec", lambda name: None)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("PATH", "stary")
    stt.add_cuda_libraries()
    assert os.environ["PATH"] == "stary"


@pytest.mark.parametrize(
    ("device", "expected"),
    [("cuda", ["biblioteki", "model", "próba"]), ("cpu", ["model"])],
)
def test_loader_prepares_and_checks_gpu(
    device: str, expected: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    steps: list[str] = []

    class FakeWhisperModel:
        def __init__(self, model: str, **kwargs: str) -> None:
            steps.append("model")

        def feature_extractor(self, audio: Samples) -> Samples:
            return audio

        def encode(self, features: Samples) -> None:
            steps.append("próba")

    import faster_whisper

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    monkeypatch.setattr(stt, "add_cuda_libraries", lambda: steps.append("biblioteki"))
    stt.load_whisper_model("small", device, "int8")
    assert steps == expected


# --- konfiguracja ---


def test_from_settings_uses_env(tmp_path: Path) -> None:
    settings = load_settings(
        environ={
            "JARVIS_VAULT_DIR": str(tmp_path),
            "JARVIS_STT_MODEL": "medium",
            "JARVIS_STT_DEVICE": "cuda",
            "JARVIS_STT_COMPUTE_TYPE": "int8_float16",
        },
        env_file=None,
    )
    loads: list[tuple[str, str, str]] = []

    def loader(name: str, device: str, compute_type: str) -> FakeModel:
        loads.append((name, device, compute_type))
        return FakeModel(["ok"])

    assert Stt.from_settings(settings, loader).transcribe(AUDIO) == "ok"
    assert loads == [("medium", "cuda", "int8_float16")]


def test_default_loader_uses_models_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[tuple[str, dict[str, str]]] = []

    class FakeWhisperModel:
        def __init__(self, model: str, **kwargs: str) -> None:
            created.append((model, kwargs))

    import faster_whisper

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    stt.load_whisper_model("small", "cpu", "int8")
    expected = {"device": "cpu", "compute_type": "int8", "download_root": str(stt.DOWNLOAD_DIR)}
    assert created == [("small", expected)]
    assert stt.DOWNLOAD_DIR.parent.name == "models"


# --- podpowiedź słownictwa ---


def make_hinted_stt(private_dir: Path, models: dict[str, FakeModel | FailingModel]) -> Stt:
    """STT z konfiguracji z danym katalogiem prywatnym i modelem dla każdego urządzenia."""
    environ = {"JARVIS_VAULT_DIR": str(private_dir), "JARVIS_PRIVATE_DIR": str(private_dir)}
    settings = load_settings(environ=environ, env_file=None)
    return Stt.from_settings(settings, lambda name, device, compute_type: models[device])


def test_hints_from_private_file_reach_model(tmp_path: Path) -> None:
    (tmp_path / HINTS_FILE).write_text("Jarvis\nkończymy\n", encoding="utf-8")
    model = FakeModel(["ok"])
    recognizer = make_hinted_stt(tmp_path, {"cuda": model})
    recognizer.transcribe(AUDIO)
    recognizer.transcribe(AUDIO)
    assert model.hotwords == ["Jarvis, kończymy"] * 2


def test_hints_survive_fallback_to_cpu(tmp_path: Path) -> None:
    (tmp_path / HINTS_FILE).write_text("GitHub", encoding="utf-8")
    model = FakeModel(["ok"])
    make_hinted_stt(tmp_path, {"cuda": FailingModel(), "cpu": model}).transcribe(AUDIO)
    assert model.hotwords == ["GitHub"]


def test_missing_hints_file_means_no_hints(tmp_path: Path) -> None:
    model = FakeModel(["ok"])
    make_hinted_stt(tmp_path, {"cuda": model}).transcribe(AUDIO)
    assert model.hotwords == [None]


def test_stt_created_directly_has_no_hints() -> None:
    model = FakeModel(["ok"])
    make_stt(model).transcribe(AUDIO)
    assert model.hotwords == [None]


# --- prawdziwe modele ---


@pytest.mark.slow
def test_piper_to_whisper_round_trip() -> None:
    if not REFERENCE_VOICE.is_file():
        pytest.fail("Brak modelu: uruchom uv run python scripts/download_models.py")
    audio = Tts(REFERENCE_VOICE).synthesize("Utwórz zadanie testowe.")
    text = Stt.from_settings(load_settings()).transcribe(audio)
    assert "zadanie" in text.lower()


@pytest.mark.slow
def test_auto_recognizes_speech_on_gpu() -> None:
    import ctranslate2

    if not ctranslate2.get_cuda_device_count():
        pytest.skip("Brak karty NVIDIA")
    recognizer = Stt("small", "auto")
    text = recognizer.transcribe(Tts(REFERENCE_VOICE).synthesize("Utwórz zadanie testowe."))
    assert recognizer.device == "cuda"
    assert "zadani" in text.lower()


@pytest.mark.slow
def test_silence_and_noise_give_empty_text() -> None:
    count = 5 * SAMPLE_RATE
    # Na tym szumie model `small` bez `vad_filter` zmyśla „Dzień dobry.”.
    noise = np.random.default_rng(0).normal(0, 0.01, count)
    pcm = (noise * 32767).astype(np.int16).tobytes()
    recognizer = Stt()
    assert recognizer.transcribe(Audio(bytes(count * 2), SAMPLE_RATE)) == ""
    assert recognizer.transcribe(Audio(pcm, SAMPLE_RATE)) == ""
