"""Testy wake word: detektor i nasłuch z atrapami oraz `slow` z prawdziwym openWakeWord."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest

from jarvis.voice import wake
from jarvis.voice.ptt import MicrophoneError
from jarvis.voice.stt import SAMPLE_RATE, to_whisper_input
from jarvis.voice.tts import DEFAULT_MODEL_PATH, Audio, Tts
from jarvis.voice.wake import (
    FLUSH_FRAMES,
    FRAME_BYTES,
    FRAME_SAMPLES,
    Samples,
    WakeWordDetector,
    WakeWordError,
    wait_for_wake_word,
)


class FakeModel:
    """Wynik = pierwsza próbka ramki / 100."""

    def __init__(self) -> None:
        self.frames: list[Samples] = []

    def predict(self, x: Samples) -> dict[str, float]:
        self.frames.append(x)
        return {"hey_jarvis_v0.1": x[0] / 100}


def frames(*values: int) -> bytes:
    return b"".join(np.full(FRAME_SAMPLES, v, dtype=np.int16).tobytes() for v in values)


def make_detector(threshold: float = 0.5) -> tuple[WakeWordDetector, FakeModel]:
    model = FakeModel()
    return WakeWordDetector(threshold, loader=lambda: model), model


# --- detektor ---


def test_detects_only_from_threshold() -> None:
    detector, _ = make_detector(threshold=0.7)
    assert detector.feed(frames(0, 69)) is False
    assert detector.feed(frames(70)) is True


def test_default_threshold_is_half() -> None:
    detector = WakeWordDetector(loader=FakeModel)
    assert detector.feed(frames(49)) is False
    assert detector.feed(frames(50)) is True


def test_splits_any_blocks_into_80_ms_frames() -> None:
    detector, model = make_detector()
    pcm = frames(1, 2, 3)
    assert not any(detector.feed(pcm[i : i + 300]) for i in range(0, len(pcm), 300))
    assert [(len(f), f.dtype, f[0]) for f in model.frames] == [
        (1280, np.int16, 1),
        (1280, np.int16, 2),
        (1280, np.int16, 3),
    ]


def test_waits_for_full_frame() -> None:
    detector, model = make_detector()
    assert detector.feed(frames(99)[: FRAME_BYTES - 2]) is False
    assert model.frames == []


def test_detection_drops_rest_of_block_and_flushes_model() -> None:
    detector, model = make_detector()
    assert detector.feed(frames(90, 90, 90) + b"\x01\x00") is True
    assert len(model.frames) == 1 + FLUSH_FRAMES
    assert not any(frame.any() for frame in model.frames[1:])
    assert detector.feed(frames(10)) is False
    assert model.frames[-1].tolist() == [10] * FRAME_SAMPLES  # bez resztek starego bloku


def test_reset_forgets_partial_frame() -> None:
    detector, model = make_detector()
    detector.feed(frames(90)[:100])
    detector.reset()
    detector.feed(frames(10))
    assert model.frames[-1].tolist() == [10] * FRAME_SAMPLES


def test_load_error_has_polish_message() -> None:
    def loader() -> FakeModel:
        raise RuntimeError("brak pliku")

    with pytest.raises(WakeWordError, match="Nie można wczytać modelu wake word: brak pliku"):
        WakeWordDetector(loader=loader)


def test_predict_error_has_polish_message() -> None:
    class BrokenModel:
        def predict(self, x: Samples) -> dict[str, float]:
            raise RuntimeError("onnx")

    detector = WakeWordDetector(loader=BrokenModel)
    with pytest.raises(WakeWordError, match="Błąd wykrywania wake word: onnx"):
        detector.feed(frames(0))


# --- nasłuch ---


class FakeRecorder:
    """Mikrofon oddający gotowe bloki od razu po starcie."""

    def __init__(self, *blocks: bytes) -> None:
        self._blocks = blocks
        self.calls: list[str] = []

    def start(self, on_block: Callable[[bytes], None] | None = None) -> None:
        self.calls.append("start")
        assert on_block is not None
        for block in self._blocks:
            on_block(block)

    def stop(self) -> Audio:
        self.calls.append("stop")
        return Audio(b"", SAMPLE_RATE)


def test_listening_ends_on_wake_word_and_closes_microphone() -> None:
    detector, model = make_detector()
    recorder = FakeRecorder(frames(0), frames(10), frames(80), frames(20))
    wait_for_wake_word(recorder, detector)
    assert [int(f[0]) for f in model.frames[:3]] == [0, 10, 80]
    assert len(model.frames) == 3 + FLUSH_FRAMES  # blok po wykryciu nie jest analizowany
    assert recorder.calls == ["start", "stop"]


def test_stalled_microphone_gives_polish_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wake, "BLOCK_TIMEOUT_S", 0.01)
    detector, _ = make_detector()
    recorder = FakeRecorder(frames(0))
    with pytest.raises(MicrophoneError, match="przestał przesyłać"):
        wait_for_wake_word(recorder, detector)
    assert recorder.calls == ["start", "stop"]


# --- prawdziwy model ---


def test_bundled_model_file_exists() -> None:
    import openwakeword

    assert Path(openwakeword.models[wake.WAKE_WORD]["model_path"]).is_file()


@pytest.mark.slow
def test_real_model_detects_hey_jarvis_once_and_ignores_other_speech() -> None:
    if not DEFAULT_MODEL_PATH.is_file():
        pytest.fail("Brak modelu: uruchom uv run python scripts/download_models.py")
    tts = Tts()

    def speech(text: str) -> bytes:
        samples = to_whisper_input(tts.synthesize(text))
        return (samples * 32767).astype(np.int16).tobytes()

    def detections(pcm: bytes) -> int:
        return sum(detector.feed(pcm[i : i + FRAME_BYTES]) for i in range(0, len(pcm), FRAME_BYTES))

    detector = WakeWordDetector()
    second = bytes(SAMPLE_RATE * 2)
    assert detections(second + speech("Dzień dobry, utwórz zadanie testowe.") + second) == 0
    assert detections(speech("Hej, dżarwis!") + second) == 1
    assert detections(speech("Hej, dżarwis!") + second) == 1  # działa także po wykryciu
