"""Testy modułu TTS: jednostkowe z atrapą Pipera i `slow` z prawdziwym głosem."""

from __future__ import annotations

import json
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest
from typer.testing import CliRunner

from jarvis.cli import app
from jarvis.config import DEFAULT_TTS_VOICE
from jarvis.voice import tts
from jarvis.voice.tts import (
    DEFAULT_MODEL_PATH,
    Audio,
    NoSpeechError,
    Tts,
    TtsError,
    available_voices,
    play_sounddevice,
    voice_path,
)


@dataclass
class FakeChunk:
    audio_int16_bytes: bytes
    sample_rate: int = 22050
    sample_width: int = 2
    sample_channels: int = 1


class FakeVoice:
    def __init__(self, chunks: list[FakeChunk]) -> None:
        self.chunks = chunks
        self.texts: list[str] = []

    def synthesize(self, text: str) -> list[FakeChunk]:
        self.texts.append(text)
        return self.chunks


@pytest.fixture
def model(tmp_path: Path) -> Path:
    path = tmp_path / "voice.onnx"
    path.write_bytes(b"model")
    return path


@pytest.fixture
def voices_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Pusty katalog głosów zamiast `models/piper/`."""
    path = tmp_path / "piper"
    path.mkdir()
    monkeypatch.setattr(tts, "VOICES_DIR", path)
    return path


def add_voices(voices_dir: Path, *names: str) -> None:
    for name in names:
        (voices_dir / f"{name}.onnx").write_bytes(b"model")
        (voices_dir / f"{name}.onnx.json").write_text("{}", encoding="utf-8")


def make_tts(model: Path, voice: FakeVoice, loads: list[Path] | None = None) -> Tts:
    def loader(path: Path) -> FakeVoice:
        if loads is not None:
            loads.append(path)
        return voice

    return Tts(model, loader=loader)


# --- synteza ---


def test_synthesize_joins_chunks(model: Path) -> None:
    voice = FakeVoice([FakeChunk(b"\x01\x00\x02\x00"), FakeChunk(b"\x03\x00")])
    audio = make_tts(model, voice).synthesize("Pierwsze. Drugie.")
    assert audio == Audio(b"\x01\x00\x02\x00\x03\x00", 22050)
    assert voice.texts == ["Pierwsze. Drugie."]


def test_voice_loaded_once_lazily(model: Path) -> None:
    loads: list[Path] = []
    engine = make_tts(model, FakeVoice([FakeChunk(b"\x00\x00")]), loads)
    assert loads == []
    engine.synthesize("raz")
    engine.synthesize("dwa")
    assert loads == [model]


@pytest.mark.parametrize("text", ["", "   \n"])
def test_empty_text_rejected(model: Path, text: str) -> None:
    loads: list[Path] = []
    with pytest.raises(TtsError, match="Brak tekstu"):
        make_tts(model, FakeVoice([]), loads).synthesize(text)
    assert loads == []


def test_missing_model_message(tmp_path: Path) -> None:
    engine = Tts(tmp_path / "brak.onnx", loader=lambda path: FakeVoice([]))
    with pytest.raises(TtsError, match="download_models.py"):
        engine.synthesize("tekst")


def test_missing_model_message_lists_downloaded_voices(voices_dir: Path) -> None:
    engine = Tts(voice_path("pl_PL-brak-medium"), loader=lambda path: FakeVoice([]))
    with pytest.raises(TtsError, match="Pobrane głosy: brak"):
        engine.synthesize("tekst")
    add_voices(voices_dir, "pl_PL-b-medium", "pl_PL-a-medium")
    with pytest.raises(TtsError, match="Pobrane głosy: pl_PL-a-medium, pl_PL-b-medium"):
        engine.synthesize("tekst")


def test_voice_path_and_available_voices(voices_dir: Path) -> None:
    assert available_voices() == []
    add_voices(voices_dir, "pl_PL-b-medium", "pl_PL-a-medium")
    assert available_voices() == ["pl_PL-a-medium", "pl_PL-b-medium"]
    assert voice_path("pl_PL-a-medium") == voices_dir / "pl_PL-a-medium.onnx"


@pytest.mark.parametrize("error", [FileNotFoundError("brak .json"), Exception("zły model")])
def test_voice_load_error_message(model: Path, error: Exception) -> None:
    def broken(path: Path) -> FakeVoice:
        raise error

    with pytest.raises(TtsError, match="Nie można wczytać modelu głosu.*download_models.py"):
        Tts(model, loader=broken).synthesize("tekst")


def test_synthesis_error_message(model: Path) -> None:
    class BrokenVoice(FakeVoice):
        def synthesize(self, text: str) -> list[FakeChunk]:
            raise RuntimeError("onnx")

    with pytest.raises(TtsError, match="Nie udało się zsyntezować mowy: onnx") as caught:
        make_tts(model, BrokenVoice([])).synthesize("tekst")
    assert not isinstance(caught.value, NoSpeechError)  # taki błąd nie może być pominięty


def test_no_chunks_is_error(model: Path) -> None:
    with pytest.raises(NoSpeechError, match="nie zwrócił audio"):
        make_tts(model, FakeVoice([])).synthesize("tekst")


@pytest.mark.parametrize(
    "bad",
    [
        FakeChunk(b"\x00\x00", sample_rate=16000),
        FakeChunk(b"\x00", sample_width=1),
        FakeChunk(b"\x00\x00\x00\x00", sample_channels=2),
    ],
)
def test_inconsistent_format_is_error(model: Path, bad: FakeChunk) -> None:
    voice = FakeVoice([FakeChunk(b"\x00\x00"), bad])
    with pytest.raises(TtsError, match="format"):
        make_tts(model, voice).synthesize("tekst")


def test_default_model_is_polish_piper_voice() -> None:
    assert DEFAULT_MODEL_PATH.parent.name == "piper"
    assert DEFAULT_MODEL_PATH.name.startswith("pl_PL-")


# --- Audio ---


def test_duration_and_wav(tmp_path: Path) -> None:
    audio = Audio(b"\x00\x00" * 22050, 22050)
    assert audio.duration_s == 1.0
    path = tmp_path / "out.wav"
    audio.save_wav(path)
    with wave.open(str(path), "rb") as wav_file:
        assert wav_file.getframerate() == 22050
        assert wav_file.getnchannels() == 1
        assert wav_file.getsampwidth() == 2
        assert wav_file.readframes(wav_file.getnframes()) == audio.pcm


# --- odtwarzanie ---


class FakeSoundDevice:
    class PortAudioError(Exception):
        pass

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, object]] = []

    def play(self, data: np.ndarray, samplerate: int) -> None:
        if self.fail:
            raise self.PortAudioError("Error querying device -1")
        self.calls.append(("play", (data.dtype, data.tolist(), samplerate)))

    def wait(self) -> None:
        self.calls.append(("wait", None))


def test_play_waits_for_end() -> None:
    sd = FakeSoundDevice()
    play_sounddevice(Audio(b"\x01\x00\xff\xff", 22050), sd=sd)
    assert sd.calls == [("play", (np.dtype(np.int16), [1, -1], 22050)), ("wait", None)]


class FakeStream:
    """Strumień grający przez `ticks` sprawdzeń."""

    def __init__(self, ticks: int) -> None:
        self._ticks = ticks
        self.aborted = False

    @property
    def active(self) -> bool:
        self._ticks -= 1
        return self._ticks >= 0 and not self.aborted

    def abort(self) -> None:
        self.aborted = True


@pytest.mark.parametrize("stop", [True, False])
def test_play_can_be_stopped(monkeypatch: pytest.MonkeyPatch, stop: bool) -> None:
    monkeypatch.setattr(tts, "STOP_CHECK_S", 0)
    sd = FakeSoundDevice()
    stream = FakeStream(ticks=5)
    sd.get_stream = lambda: stream  # type: ignore[attr-defined]
    checks: list[bool] = []

    def stopped() -> bool:
        checks.append(True)
        return stop and len(checks) == 2

    play_sounddevice(Audio(b"\x01\x00", 22050), stopped, sd=sd)
    assert stream.aborted is stop
    assert len(checks) == (2 if stop else 5)
    assert sd.calls[-1] == ("wait", None)  # zamyka strumień


def test_play_without_device_message() -> None:
    with pytest.raises(TtsError, match="Nie można odtworzyć dźwięku"):
        play_sounddevice(Audio(b"\x00\x00", 22050), sd=FakeSoundDevice(fail=True))


# --- jarvis say ---


class FakeTts:
    texts: list[str] = []
    models: list[str] = []
    error: TtsError | None = None

    def __init__(self, model_path: Path) -> None:
        FakeTts.models.append(model_path.stem)

    def synthesize(self, text: str) -> Audio:
        if FakeTts.error is not None:
            raise FakeTts.error
        FakeTts.texts.append(text)
        return Audio(b"\x00\x00" * 11025, 22050)


@pytest.fixture
def fake_say(monkeypatch: pytest.MonkeyPatch) -> list[Audio]:
    FakeTts.texts = []
    FakeTts.models = []
    FakeTts.error = None
    played: list[Audio] = []
    monkeypatch.setattr(tts, "Tts", FakeTts)
    monkeypatch.setenv("JARVIS_TTS_VOICE", "pl_PL-gosia-medium")
    monkeypatch.setattr(tts, "play_sounddevice", played.append)
    return played


def test_say_plays(fake_say: list[Audio]) -> None:
    result = CliRunner().invoke(app, ["say", "Dzień dobry"])
    assert result.exit_code == 0, result.output
    assert FakeTts.texts == ["Dzień dobry"]
    assert FakeTts.models == ["pl_PL-gosia-medium"]  # z JARVIS_TTS_VOICE
    assert len(fake_say) == 1


def test_say_voice_option_overrides_setting(fake_say: list[Audio]) -> None:
    result = CliRunner().invoke(app, ["say", "Dzień dobry", "--voice", "pl_PL-darkman-medium"])
    assert result.exit_code == 0, result.output
    assert FakeTts.models == ["pl_PL-darkman-medium"]


def test_say_unknown_voice_message(voices_dir: Path) -> None:
    add_voices(voices_dir, "pl_PL-gosia-medium")
    result = CliRunner().invoke(app, ["say", "Dzień dobry", "--voice", "pl_PL-brak-medium"])
    assert result.exit_code == 1
    assert "Brak modelu głosu" in result.output
    assert "Pobrane głosy: pl_PL-gosia-medium." in result.output


def test_say_strips_markdown(fake_say: list[Audio]) -> None:
    result = CliRunner().invoke(app, ["say", "To **ważne**: [[Plan]]"])
    assert result.exit_code == 0, result.output
    assert FakeTts.texts == ["To ważne: Plan"]


def test_say_uses_pronunciation(fake_say: list[Audio], private_dir: Path) -> None:
    (private_dir / "pronunciation.txt").write_text("GitHub = githab", encoding="utf-8")
    result = CliRunner().invoke(app, ["say", "Mam **GitHub**."])
    assert result.exit_code == 0, result.output
    assert FakeTts.texts == ["Mam githab."]


def test_say_saves_wav(fake_say: list[Audio], tmp_path: Path) -> None:
    path = tmp_path / "out.wav"
    result = CliRunner().invoke(app, ["say", "Dzień dobry", "--output", str(path)])
    assert result.exit_code == 0, result.output
    assert "0.5 s" in result.output
    assert fake_say == []
    with wave.open(str(path), "rb") as wav_file:
        assert wav_file.getnframes() == 11025


def test_say_error_message(fake_say: list[Audio]) -> None:
    FakeTts.error = TtsError("Brak modelu głosu.")
    result = CliRunner().invoke(app, ["say", "tekst"])
    assert result.exit_code == 1
    assert "Brak modelu głosu." in result.output
    assert fake_say == []


# --- jarvis voices ---


def test_voices_lists_and_plays_each_with_same_sentence(
    fake_say: list[Audio], voices_dir: Path
) -> None:
    add_voices(voices_dir, "pl_PL-gosia-medium", "pl_PL-darkman-medium")
    result = CliRunner().invoke(app, ["voices"])
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == ["pl_PL-darkman-medium", "pl_PL-gosia-medium (wybrany)"]
    assert FakeTts.models == ["pl_PL-darkman-medium", "pl_PL-gosia-medium"]
    assert FakeTts.texts == [tts.SAMPLE_SENTENCE] * 2
    assert len(fake_say) == 2


def test_voices_without_models(fake_say: list[Audio], voices_dir: Path) -> None:
    result = CliRunner().invoke(app, ["voices"])
    assert result.exit_code == 1
    assert "download_models.py" in result.output
    assert fake_say == []


def test_voices_error_message(fake_say: list[Audio], voices_dir: Path) -> None:
    add_voices(voices_dir, "pl_PL-gosia-medium")
    FakeTts.error = TtsError("Uszkodzony model.")
    result = CliRunner().invoke(app, ["voices"])
    assert result.exit_code == 1
    assert "Uszkodzony model." in result.output


# --- prawdziwy Piper ---


@pytest.mark.slow
@pytest.mark.parametrize("name", available_voices() or [DEFAULT_TTS_VOICE])
def test_real_piper_voice(name: str) -> None:
    """Każdy pobrany głos mówi; bez żadnego głosu test nie przechodzi."""
    model_path = voice_path(name)
    if not model_path.is_file():
        pytest.fail("Brak modelu: uruchom uv run python scripts/download_models.py")
    config = json.loads(Path(f"{model_path}.json").read_text(encoding="utf-8"))
    audio = Tts(model_path).synthesize("Dzień dobry, tu Jarvis.")
    assert audio.sample_rate == config["audio"]["sample_rate"] == 22050
    assert audio.duration_s > 0.5
    samples = np.frombuffer(audio.pcm, dtype=np.int16)
    assert np.abs(samples).max() > 1000


@pytest.mark.slow
def test_real_piper_punctuation_has_no_speech() -> None:
    with pytest.raises(NoSpeechError):
        Tts().synthesize("---")
