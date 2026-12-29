"""Głosówki OGG/Opus w pamięci przez PyAV, bez osobnego programu ffmpeg."""

from __future__ import annotations

from io import BytesIO

import av
import numpy as np

from jarvis.voice.stt import SAMPLE_RATE, SttError
from jarvis.voice.tts import Audio, TtsError

OPUS_RATE = 48000  # libopus nie przyjmuje np. 22050 Hz z Pipera

UNREADABLE_TEXT = "Nie udało się odczytać głosówki."
ENCODING_FAILED_TEXT = "Nie udało się przygotować głosówki."


def decode_ogg(data: bytes) -> Audio:
    """Zamień plik OGG na audio mono 16 kHz dla STT. Uszkodzony plik → `SttError`."""
    resampler = av.AudioResampler("s16", "mono", SAMPLE_RATE)
    try:
        with av.open(BytesIO(data), format="ogg") as container:
            if not container.streams.audio:
                raise SttError(UNREADABLE_TEXT)
            frames = [out for f in container.decode(audio=0) for out in resampler.resample(f)]
        if frames:
            frames += resampler.resample(None)
    except av.FFmpegError:
        raise SttError(UNREADABLE_TEXT) from None
    return Audio(b"".join(frame.to_ndarray().tobytes() for frame in frames), SAMPLE_RATE)


def encode_ogg(audio: Audio) -> bytes:
    """Zamień audio na plik OGG/Opus, który Telegram przyjmuje jako głosówkę."""
    samples = np.frombuffer(audio.pcm, dtype=np.int16).reshape(1, -1)
    output = BytesIO()
    try:
        frame = av.AudioFrame.from_ndarray(samples, format="s16", layout="mono")
        frame.sample_rate = audio.sample_rate
        with av.open(output, "w", format="ogg") as container:
            stream = container.add_stream("libopus", rate=OPUS_RATE, layout="mono")
            container.mux(stream.encode(frame))
            container.mux(stream.encode(None))
    except av.FFmpegError:
        raise TtsError(ENCODING_FAILED_TEXT) from None
    return output.getvalue()
