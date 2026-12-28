"""Tryb bez klawiatury: nasłuch → wake word → sygnał → nagranie → odpowiedź głosem → nasłuch.

Mikrofon detektora jest otwarty wyłącznie w stanie `LISTENING`, więc Jarvis nie obudzi się
od własnego głosu ani od sygnału. Chwilowy błąd usługi wraca do nasłuchu; tryb kończy
dopiero `MAX_SERVICE_ERRORS` takich błędów z rzędu.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum

import numpy as np

from jarvis.client import TransientError
from jarvis.voice.ptt import VoiceLoop
from jarvis.voice.tts import Audio, TtsError

WAKE_INTRO_TEXT = "Tryb głosowy bez klawiatury. Ctrl+C kończy."
LISTENING_TEXT = "Czekam na „hey Jarvis”…"
SERVICE_ERROR_TEXT = "Nie udało się, spróbuj jeszcze raz."
MAX_SERVICE_ERRORS = 3  # tyle chwilowych błędów usługi z rzędu kończy tryb
SIGNAL_HZ = 880
SIGNAL_S = 0.15
SIGNAL_FADE_S = 0.01  # łagodny początek i koniec, bez trzasku
SIGNAL_VOLUME = 0.3
SIGNAL_SAMPLE_RATE = 22_050


class HandsFreeState(Enum):
    """Stan trybu bez klawiatury."""

    LISTENING = "listening"  # jedyny stan, w którym działa detektor wake word
    SIGNAL = "signal"
    RECORDING = "recording"
    THINKING = "thinking"  # STT i odpowiedź usługi
    SPEAKING = "speaking"


def signal_tone() -> Audio:
    """Krótki sygnał „słucham” odtwarzany po wykryciu wake word."""
    time = np.arange(int(SIGNAL_S * SIGNAL_SAMPLE_RATE)) / SIGNAL_SAMPLE_RATE
    envelope = np.clip(np.minimum(time, SIGNAL_S - time) / SIGNAL_FADE_S, 0.0, 1.0)
    wave = np.sin(2 * np.pi * SIGNAL_HZ * time) * envelope * SIGNAL_VOLUME
    return Audio((wave * 32767).astype(np.int16).tobytes(), SIGNAL_SAMPLE_RATE)


@dataclass
class HandsFreeLoop:
    """Maszyna stanów trybu `--wake`; kroki tury (nagranie, usługa, głos) wykonuje `voice`.

    `wait_for_wake` blokuje do wykrycia wake word i zamyka po sobie mikrofon.
    """

    voice: VoiceLoop
    wait_for_wake: Callable[[], None]
    signal: Callable[[], None]
    session_id: str | None = None
    state: HandsFreeState = field(default=HandsFreeState.LISTENING, init=False)
    _audio: Audio | None = field(default=None, init=False)
    _reply: str = field(default="", init=False)
    _service_errors: int = field(default=0, init=False)  # z rzędu, zeruje je odpowiedź usługi

    def run(self) -> None:
        """Działaj do przerwania (Ctrl+C) albo błędu mikrofonu, modelu lub usługi.

        Chwilowe błędy usługi kończą tryb dopiero po `MAX_SERVICE_ERRORS` z rzędu.
        """
        self.voice.echo(WAKE_INTRO_TEXT)
        while True:
            self.step()

    def step(self) -> HandsFreeState:
        """Wykonaj bieżący stan i przejdź do następnego (zwracanego)."""
        match self.state:
            case HandsFreeState.LISTENING:
                self.state = self._listen()
            case HandsFreeState.SIGNAL:
                self.state = self._signal()
            case HandsFreeState.RECORDING:
                self._audio = self.voice.record()
                self.state = HandsFreeState.THINKING
            case HandsFreeState.THINKING:
                self.state = self._think()
            case HandsFreeState.SPEAKING:
                self.voice.say(self._reply)
                self.state = HandsFreeState.LISTENING
        return self.state

    def _listen(self) -> HandsFreeState:
        """Czekaj na wake word."""
        self.voice.echo(LISTENING_TEXT)
        self.wait_for_wake()
        return HandsFreeState.SIGNAL

    def _signal(self) -> HandsFreeState:
        """Daj znak, że można mówić; bez dźwięku zostaje komunikat na ekranie."""
        try:
            self.signal()
        except TtsError as exc:
            self.voice.echo(str(exc))
        return HandsFreeState.RECORDING

    def _think(self) -> HandsFreeState:
        """Zamień nagranie na odpowiedź; gdy nic nie słychać, wróć do nasłuchu."""
        audio, self._audio = self._audio, None
        assert audio is not None  # ustawione w stanie RECORDING
        self.session_id = self.voice.idle.current(self.session_id)
        try:
            reply = self.voice.ask(audio, self.session_id)
        except TransientError as exc:
            return self._service_failed(exc)
        if reply is None:
            return HandsFreeState.LISTENING
        self._service_errors = 0
        self._reply = reply["text"]
        self.session_id = reply.get("session_id") or self.session_id
        return HandsFreeState.SPEAKING

    def _service_failed(self, error: TransientError) -> HandsFreeState:
        """Powiedz o błędzie usługi i wróć do nasłuchu; ostatni dozwolony z rzędu przerywa tryb."""
        self._service_errors += 1
        if self._service_errors >= MAX_SERVICE_ERRORS:
            raise error
        self.voice.echo(str(error))
        self._reply = SERVICE_ERROR_TEXT
        return HandsFreeState.SPEAKING
