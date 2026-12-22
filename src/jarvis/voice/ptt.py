"""Push-to-talk: klawisz start/stop nagrania → STT → `POST /chat` → TTS → odtworzenie.

Klient bez logiki Jarvisa: rozpoznany tekst idzie do usługi, a jej odpowiedź jest tylko
wypowiadana. Wszystkie zależności (nagrywanie, STT, usługa, głos) są wstrzykiwane.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from jarvis.voice.stt import SAMPLE_RATE
from jarvis.voice.tts import Audio, TtsError

EXIT_WORDS = frozenset({"koniec", "exit", "quit", "q"})
NO_MICROPHONE_TEXT = "Nie znaleziono mikrofonu albo nie można go otworzyć"
NOTHING_HEARD_TEXT = "Nic nie usłyszałem. Spróbuj jeszcze raz."
INTRO_TEXT = "Tryb głosowy. Enter zaczyna nagranie, drugi Enter je kończy."
IDLE_PROMPT = "[Enter] mów, „koniec” kończy: "
RECORDING_PROMPT = "Nagrywam… [Enter] kończy nagranie. "


class MicrophoneError(RuntimeError):
    """Brak mikrofonu lub błąd nagrywania z komunikatem po polsku."""


class Recorder(Protocol):
    """Nagrywanie sterowane klawiszem: `start`, potem `stop` zwraca audio."""

    def start(self) -> None: ...
    def stop(self) -> Audio: ...


class SoundDeviceRecorder:
    """Nagrywanie z domyślnego mikrofonu (mono, int16, 16 kHz) przez sounddevice."""

    def __init__(self, sample_rate: int = SAMPLE_RATE, sd: Any = None) -> None:
        self._sample_rate = sample_rate
        self._sd = sd
        self._stream: Any = None
        self._chunks: list[bytes] = []

    def start(self) -> None:
        """Otwórz mikrofon i zacznij zbierać próbki."""
        sd = self._sounddevice()
        self._chunks = []
        try:
            self._stream = sd.RawInputStream(
                samplerate=self._sample_rate,
                channels=1,
                dtype="int16",
                callback=self._collect,
            )
            self._stream.start()
        except sd.PortAudioError as exc:
            self._stream = None
            raise MicrophoneError(f"{NO_MICROPHONE_TEXT}: {exc}") from None

    def stop(self) -> Audio:
        """Zatrzymaj nagranie i zwróć zebrane audio."""
        if self._stream is not None:
            stream, self._stream = self._stream, None
            stream.stop()
            stream.close()
        return Audio(b"".join(self._chunks), self._sample_rate)

    def _collect(self, indata: Any, frames: int, time: Any, status: Any) -> None:
        """Callback strumienia: dopisz blok próbek."""
        self._chunks.append(bytes(indata))

    def _sounddevice(self) -> Any:
        """Moduł sounddevice (leniwie); brak PortAudio → `MicrophoneError`."""
        if self._sd is None:
            try:
                import sounddevice
            except OSError as exc:
                raise MicrophoneError(f"{NO_MICROPHONE_TEXT}: {exc}") from None
            self._sd = sounddevice
        return self._sd


@dataclass
class VoiceLoop:
    """Pętla push-to-talk; błędy usługi, mikrofonu i STT przerywają ją wyjątkiem."""

    chat: Callable[[str, str | None], dict[str, Any]]
    transcribe: Callable[[Audio], str]
    speak: Callable[[str], None]
    recorder: Recorder
    prompt: Callable[[str], str] = input
    echo: Callable[[str], None] = print

    def run(self, session_id: str | None = None) -> str | None:
        """Tury do „koniec” albo końca wejścia; zwraca id ostatniej sesji."""
        self.echo(INTRO_TEXT)
        while True:
            try:
                key = self.prompt(IDLE_PROMPT)
            except EOFError:
                return session_id
            if key.strip().lower() in EXIT_WORDS:
                return session_id
            session_id = self.turn(session_id)

    def turn(self, session_id: str | None) -> str | None:
        """Jedna tura: nagranie → tekst → usługa → głos. Zwraca id sesji."""
        text = self._transcribe(self._record())
        if not text:
            self.echo(NOTHING_HEARD_TEXT)
            return session_id
        self.echo(f"Ty: {text}")
        reply = self.chat(text, session_id)
        self.echo(f"Jarvis: {reply['text']}")
        try:
            self.speak(reply["text"])
        except TtsError as exc:  # tekst już wypisany, rozmowa może trwać dalej
            self.echo(str(exc))
        return reply.get("session_id") or session_id

    def _record(self) -> Audio:
        """Nagrywaj do naciśnięcia Enter (mikrofon zamykany także przy przerwaniu)."""
        self.recorder.start()
        try:
            self.prompt(RECORDING_PROMPT)
        except EOFError:
            pass
        finally:
            audio = self.recorder.stop()
        return audio

    def _transcribe(self, audio: Audio) -> str:
        """Tekst z nagrania; puste nagranie daje pusty tekst."""
        if not audio.pcm:
            return ""
        return self.transcribe(audio).strip()
