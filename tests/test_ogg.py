"""Testy głosówek OGG/Opus na sygnale wygenerowanym w teście."""

from __future__ import annotations

from io import BytesIO

import av
import numpy as np
import pytest

from jarvis.voice import ogg
from jarvis.voice.stt import SAMPLE_RATE, SttError
from jarvis.voice.tts import Audio, TtsError

PIPER_RATE = 22050


def _tone(seconds: float = 1.0, hz: int = 440, rate: int = PIPER_RATE) -> Audio:
    samples = np.sin(2 * np.pi * hz * np.arange(int(seconds * rate)) / rate) * 8000
    return Audio(samples.astype(np.int16).tobytes(), rate)


def _stereo_ogg() -> bytes:
    """Sekunda tonu 440 Hz w stereo 48 kHz, z tym samym sygnałem w obu kanałach."""
    mono = np.frombuffer(_tone(rate=48000).pcm, dtype=np.int16)
    frame = av.AudioFrame.from_ndarray(
        np.repeat(mono, 2).reshape(1, -1), format="s16", layout="stereo"
    )
    frame.sample_rate = 48000
    output = BytesIO()
    with av.open(output, "w", format="ogg") as container:
        stream = container.add_stream("libopus", rate=48000, layout="stereo")
        container.mux(stream.encode(frame))
        container.mux(stream.encode(None))
    return output.getvalue()


def _assert_tone(audio: Audio, seconds: float = 1.0, hz: int = 440) -> None:
    samples = np.frombuffer(audio.pcm, dtype=np.int16)
    assert audio.sample_rate == SAMPLE_RATE
    assert audio.duration_s == pytest.approx(seconds, abs=0.05)
    peak = np.abs(np.fft.rfft(samples)).argmax() * SAMPLE_RATE / len(samples)
    assert peak == pytest.approx(hz, abs=5)


def test_round_trip_keeps_sound() -> None:
    _assert_tone(ogg.decode_ogg(ogg.encode_ogg(_tone(2.0))), seconds=2.0)


def test_stereo_is_mixed_to_mono() -> None:
    _assert_tone(ogg.decode_ogg(_stereo_ogg()))


def test_encoded_file_is_ogg_opus_mono() -> None:
    data = ogg.encode_ogg(_tone())
    assert data.startswith(b"OggS")
    with av.open(BytesIO(data), format="ogg") as container:
        [stream] = container.streams
        assert (stream.codec_context.name, stream.codec_context.layout.name) in {
            ("opus", "mono"),
            ("libopus", "mono"),
        }


@pytest.mark.parametrize("data", [b"", b"to nie jest OGG", ogg.encode_ogg(_tone())[:60]])
def test_unreadable_file_is_reported(data: bytes) -> None:
    with pytest.raises(SttError, match=ogg.UNREADABLE_TEXT):
        ogg.decode_ogg(data)


def test_encoder_failure_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_open(*args: object, **kwargs: object) -> None:
        raise av.FFmpegError(1, "błąd")

    monkeypatch.setattr(av, "open", broken_open)
    with pytest.raises(TtsError, match=ogg.ENCODING_FAILED_TEXT):
        ogg.encode_ogg(_tone())
