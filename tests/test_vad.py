"""Testy VAD: maszyna stanów i detektor z atrapą modelu oraz `slow` z prawdziwym Silero."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest

from jarvis.voice.stt import SAMPLE_RATE, to_whisper_input
from jarvis.voice.tts import Tts, voice_path
from jarvis.voice.vad import (
    CONTEXT_SAMPLES,
    FRAME_BYTES,
    FRAME_MS,
    FRAME_SAMPLES,
    EndOfSpeech,
    Samples,
    SileroModel,
    SpeechEndDetector,
    VadError,
    VadState,
)

# Głos, na którym powstały testy z prawdziwymi modelami (niezależny od domyślnego).
REFERENCE_VOICE = voice_path("pl_PL-darkman-medium")
SPEECH, UNSURE, SILENCE = 0.9, 0.4, 0.1


def run(machine: EndOfSpeech, *probabilities: float) -> list[VadState]:
    return [machine.update(p) for p in probabilities]


# --- maszyna stanów ---


def test_silence_before_speech_never_ends() -> None:
    machine = EndOfSpeech(silence_ms=100)
    assert set(run(machine, *[SILENCE] * 200)) == {VadState.WAITING}


def test_ends_only_after_silence_longer_than_limit() -> None:
    assert FRAME_MS == 32
    machine = EndOfSpeech(silence_ms=2 * FRAME_MS)
    assert run(machine, SPEECH, SILENCE, SILENCE, SILENCE) == [
        VadState.SPEAKING,
        VadState.PAUSE,
        VadState.PAUSE,  # cisza równa limitowi jeszcze nie kończy
        VadState.ENDED,
    ]


def test_default_limit_is_800_ms() -> None:
    machine = EndOfSpeech()
    states = run(machine, SPEECH, *[SILENCE] * 26)
    assert states[25] is VadState.PAUSE  # 25 ramek = 800 ms
    assert states[26] is VadState.ENDED


def test_speech_after_pause_resets_silence() -> None:
    machine = EndOfSpeech(silence_ms=2 * FRAME_MS)
    states = run(machine, SPEECH, SILENCE, SILENCE, SPEECH, SILENCE, SILENCE)
    assert states[3] is VadState.SPEAKING
    assert states[-1] is VadState.PAUSE
    assert machine.update(SILENCE) is VadState.ENDED


def test_unsure_frame_keeps_state() -> None:
    machine = EndOfSpeech(silence_ms=2 * FRAME_MS)
    assert run(machine, UNSURE, SPEECH, UNSURE, SILENCE, UNSURE, UNSURE) == [
        VadState.WAITING,
        VadState.SPEAKING,
        VadState.SPEAKING,
        VadState.PAUSE,
        VadState.PAUSE,
        VadState.ENDED,
    ]


def test_speech_ms_counts_speech_without_pauses() -> None:
    machine = EndOfSpeech(silence_ms=2 * FRAME_MS)
    run(machine, SILENCE, SPEECH, UNSURE, SILENCE, SPEECH, SILENCE, SILENCE, SILENCE)
    assert machine.state is VadState.ENDED
    assert machine.speech_ms == 3 * FRAME_MS


def test_ended_is_final() -> None:
    machine = EndOfSpeech(silence_ms=0)
    assert run(machine, SPEECH, SILENCE, SPEECH)[1:] == [VadState.ENDED, VadState.ENDED]


# --- detektor ---


class FakeModel:
    """Mowa = ramka z niezerowymi próbkami."""

    def __init__(self) -> None:
        self.frames: list[Samples] = []

    def __call__(self, frame: Samples) -> float:
        self.frames.append(frame)
        return SPEECH if frame.any() else SILENCE


def frames(value: int, count: int) -> bytes:
    return np.full(FRAME_SAMPLES * count, value, dtype=np.int16).tobytes()


def test_detector_splits_any_blocks_into_frames() -> None:
    model = FakeModel()
    detector = SpeechEndDetector(silence_ms=FRAME_MS, model=model)
    pcm = frames(16384, 2) + frames(0, 2)
    results = [detector.feed(pcm[i : i + 300]) for i in range(0, len(pcm), 300)]
    assert results.count(True) == 1 and results[-1]
    assert [len(frame) for frame in model.frames] == [FRAME_SAMPLES] * 4
    assert model.frames[0].dtype == np.float32
    assert model.frames[0][0] == 0.5


def test_detector_waits_for_full_frame() -> None:
    model = FakeModel()
    detector = SpeechEndDetector(model=model)
    assert detector.feed(b"\x01" * (FRAME_BYTES - 1)) is False
    assert model.frames == []
    assert detector.state is VadState.WAITING


def test_detector_ignores_audio_after_end() -> None:
    model = FakeModel()
    detector = SpeechEndDetector(silence_ms=0, model=model)
    assert detector.feed(frames(1, 1) + frames(0, 1) + frames(1, 5)) is True
    assert len(model.frames) == 2
    assert detector.feed(frames(1, 1)) is True


# --- model Silero ---


def test_silero_passes_state_and_context_between_frames() -> None:
    calls: list[dict[str, Any]] = []

    class FakeSession:
        def run(self, names: None, inputs: dict[str, Any]) -> tuple[Any, Any, Any]:
            calls.append(inputs)
            return np.array([[0.7]]), inputs["h"] + 1, inputs["c"] + 2

    model = SileroModel(loader=FakeSession)
    first = np.arange(FRAME_SAMPLES, dtype=np.float32)
    assert model(first) == pytest.approx(0.7)
    model(np.zeros(FRAME_SAMPLES, dtype=np.float32))
    assert calls[0]["input"].shape == (1, CONTEXT_SAMPLES + FRAME_SAMPLES)
    assert not calls[0]["input"][0, :CONTEXT_SAMPLES].any()
    assert calls[1]["input"][0, :CONTEXT_SAMPLES].tolist() == first[-CONTEXT_SAMPLES:].tolist()
    assert calls[1]["h"].max() == 1 and calls[1]["c"].max() == 2


def test_silero_load_error_has_polish_message() -> None:
    def loader() -> Any:
        raise RuntimeError("brak onnxruntime")

    with pytest.raises(VadError, match="Nie można wczytać modelu wykrywania mowy: brak onnx"):
        SileroModel(loader=loader)


def test_silero_run_error_has_polish_message() -> None:
    class BrokenSession:
        def run(self, *args: Any) -> Any:
            raise RuntimeError("onnx")

    model = SileroModel(loader=BrokenSession)
    with pytest.raises(VadError, match="Błąd wykrywania mowy: onnx"):
        model(np.zeros(FRAME_SAMPLES, dtype=np.float32))


@pytest.mark.slow
def test_real_silero_ends_after_piper_speech_and_silence() -> None:
    if not REFERENCE_VOICE.is_file():
        pytest.fail("Brak modelu: uruchom uv run python scripts/download_models.py")
    samples = to_whisper_input(Tts(REFERENCE_VOICE).synthesize("Utwórz zadanie testowe."))
    speech = (samples * 32767).astype(np.int16).tobytes()
    silence_ms = 800
    detector = SpeechEndDetector(silence_ms)

    assert detector.feed(bytes(SAMPLE_RATE * 2)) is False  # 1 s ciszy przed mową
    assert detector.state is VadState.WAITING
    assert detector.feed(speech) is False
    assert detector.state is not VadState.WAITING

    fed_ms = 0
    while not detector.feed(bytes(FRAME_BYTES)):
        fed_ms += FRAME_MS
        assert fed_ms < 2000, "VAD nie wykrył końca wypowiedzi"
    # Piper kończy nagranie krótką ciszą, więc limit może minąć nieco wcześniej.
    assert silence_ms - 500 <= fed_ms <= silence_ms + 300
