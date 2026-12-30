"""Tryb bez klawiatury: wake word → sygnał → rozmowa (nagranie → odpowiedź głosem)… → sen.

Treść powiedziana od razu po imieniu („Jarvis, jaka jutro pogoda”) jest pierwszą wypowiedzią.
Po wybudzeniu kolejne wypowiedzi nie wymagają wake worda. Jarvis zasypia po dłuższej ciszy
albo na słowo kończące („kończymy”); uśpienie nie zmienia sesji rozmowy.

Wypowiedź Jarvisa można przerwać słowem startowym albo spacją (`voice.speak`, zob. `barge`):
wtedy jest sygnał i nagranie nowej wypowiedzi. Podczas sygnałów mikrofon jest zamknięty.

Chwilowy błąd usługi nie przerywa rozmowy; tryb kończy dopiero `MAX_SERVICE_ERRORS` takich
błędów z rzędu.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from enum import Enum

import numpy as np

from jarvis.client import TransientError
from jarvis.config import DEFAULT_AWAKE_TIMEOUT_S, DEFAULT_SLEEP_WORDS
from jarvis.voice.ptt import VoiceLoop
from jarvis.voice.speech import plain_words
from jarvis.voice.tts import Audio, TtsError
from jarvis.voice.wake import fold

WAKE_INTRO_TEXT = "Tryb głosowy bez klawiatury. Spacja przerywa mówienie, Ctrl+C kończy."
LISTENING_TEXT = "Czekam na „{phrase}”…"
DEFAULT_WAKE_PHRASE = "Jarvis"
OPENWAKEWORD_PHRASE = "hey Jarvis"
SERVICE_ERROR_TEXT = "Nie udało się, spróbuj jeszcze raz."
MAX_SERVICE_ERRORS = 3  # tyle chwilowych błędów usługi z rzędu kończy tryb
# Imię przed słowem kończącym, także w pisowni Whispera („Dżarwis”), po `fold`.
NAME_PREFIX = re.compile(r"^(?:j|dz)ar[vw]is ")
SLEEP_REPLY_TEXT = "Dobrze."
MIN_SPEECH_MS = 250  # krótszy fragment to szum, chyba że to „kończymy” albo „tak” po „Rozwinąć?”
SIGNAL_HZ = 880
SLEEP_SIGNAL_HZ = 440  # niżej niż przy wybudzeniu
SIGNAL_S = 0.15
SIGNAL_FADE_S = 0.01  # łagodny początek i koniec, bez trzasku
SIGNAL_VOLUME = 0.3
SIGNAL_SAMPLE_RATE = 22_050


class HandsFreeState(Enum):
    """Stan trybu bez klawiatury."""

    LISTENING = "listening"  # czeka na wake word
    SIGNAL = "signal"
    RECORDING = "recording"
    THINKING = "thinking"  # STT i odpowiedź usługi
    SPEAKING = "speaking"  # wake word albo spacja przerywa
    SLEEP = "sleep"  # sygnał zaśnięcia, potem znów LISTENING


def is_sleep_command(text: str, sleep_words: Collection[str] = DEFAULT_SLEEP_WORDS) -> bool:
    """Czy cała wypowiedź to słowo kończące, także po imieniu („Jarvis, kończymy”).

    Wielkość liter, polskie znaki i interpunkcja nie mają znaczenia.
    """
    said = plain_words(fold(text))
    commands = {plain_words(fold(word)) for word in sleep_words}
    return said in commands or NAME_PREFIX.sub("", said, count=1) in commands


def signal_tone(frequency: int = SIGNAL_HZ) -> Audio:
    """Krótki sygnał: domyślnie „słucham”, z `SLEEP_SIGNAL_HZ` „zasypiam”."""
    t = np.arange(int(SIGNAL_S * SIGNAL_SAMPLE_RATE)) / SIGNAL_SAMPLE_RATE
    envelope = np.clip(np.minimum(t, SIGNAL_S - t) / SIGNAL_FADE_S, 0.0, 1.0)
    wave = np.sin(2 * np.pi * frequency * t) * envelope * SIGNAL_VOLUME
    return Audio((wave * 32767).astype(np.int16).tobytes(), SIGNAL_SAMPLE_RATE)


@dataclass
class HandsFreeLoop:
    """Maszyna stanów trybu `--wake`; kroki tury (nagranie, usługa, głos) wykonuje `voice`.

    `wait_for_wake` blokuje do wykrycia wake word, zamyka po sobie mikrofon i zwraca treść
    wypowiedzianą razem z nim (pustą, gdy trzeba dopiero nagrać wypowiedź). Czuwanie trwa
    `awake_timeout_s` od wybudzenia albo od końca ostatniej odpowiedzi.
    """

    voice: VoiceLoop
    wait_for_wake: Callable[[], str]
    signal: Callable[[], None]
    sleep_signal: Callable[[], None]
    awake_timeout_s: float = DEFAULT_AWAKE_TIMEOUT_S
    clock: Callable[[], float] = time.monotonic
    session_id: str | None = None
    wake_phrase: str = DEFAULT_WAKE_PHRASE  # do komunikatu na ekranie
    sleep_words: Collection[str] = DEFAULT_SLEEP_WORDS
    state: HandsFreeState = field(default=HandsFreeState.LISTENING, init=False)
    _audio: Audio | None = field(default=None, init=False)
    _command: str = field(default="", init=False)  # treść wypowiedziana razem z wake wordem
    _sleep_heard: bool = field(default=False, init=False)  # słowo kończące, krótki fragment
    _reply: str = field(default="", init=False)
    _after_reply: HandsFreeState = field(default=HandsFreeState.RECORDING, init=False)
    _awake_until: float = field(default=0.0, init=False)  # według `clock`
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
                self._play(self.signal)
                self.state = self._stay_awake()
            case HandsFreeState.RECORDING:
                self.state = self._record()
            case HandsFreeState.THINKING:
                self.state = self._think()
            case HandsFreeState.SPEAKING:
                interrupted = self.voice.say(self._reply)
                self._stay_awake()
                self.state = HandsFreeState.SIGNAL if interrupted else self._after_reply
            case HandsFreeState.SLEEP:
                self.voice.rest = ""  # po śnie „tak” nie dotyczy już dawnej odpowiedzi
                self._play(self.sleep_signal)
                self.state = HandsFreeState.LISTENING
        return self.state

    def _listen(self) -> HandsFreeState:
        """Czekaj na wake word; wypowiedziana z nim treść nie wymaga sygnału ani nagrania."""
        self.voice.echo(LISTENING_TEXT.format(phrase=self.wake_phrase))
        self._command = self.wait_for_wake()
        return HandsFreeState.THINKING if self._command else HandsFreeState.SIGNAL

    def _play(self, signal: Callable[[], None]) -> None:
        """Odtwórz sygnał; bez dźwięku zostaje komunikat na ekranie."""
        try:
            signal()
        except TtsError as exc:
            self.voice.echo(str(exc))

    def _stay_awake(self) -> HandsFreeState:
        """Zacznij odliczać czuwanie od nowa i słuchaj wypowiedzi."""
        self._awake_until = self.clock() + self.awake_timeout_s
        return HandsFreeState.RECORDING

    def _record(self) -> HandsFreeState:
        """Nagraj wypowiedź; zaśnij, gdy do końca czuwania nikt się nie odezwał."""
        remaining_s = self._awake_until - self.clock()
        if remaining_s <= 0:
            return HandsFreeState.SLEEP
        self._sleep_heard = False
        audio = self.voice.record(remaining_s, MIN_SPEECH_MS, self._accept_short)
        if self._sleep_heard:
            return self._say(SLEEP_REPLY_TEXT, then=HandsFreeState.SLEEP)
        if not audio.pcm:
            return HandsFreeState.SLEEP
        self._audio = audio
        return HandsFreeState.THINKING

    def _accept_short(self, audio: Audio) -> bool:
        """Czy fragment krótszy niż `MIN_SPEECH_MS` to słowo kończące albo prośba o resztę.

        Inny tekst to szum, więc przepada.
        """
        text = self.voice.transcribe(audio).strip()
        self._sleep_heard = is_sleep_command(text, self.sleep_words)
        if self._sleep_heard:
            self.voice.echo(f"Ty: {text}")
        return self._sleep_heard or self.voice.wants_rest(text)

    def _think(self) -> HandsFreeState:
        """Zamień wypowiedź na odpowiedź; pusty tekst pomiń, bez przedłużania czuwania."""
        text = self._heard_text()
        if not text:
            return HandsFreeState.RECORDING
        if is_sleep_command(text, self.sleep_words):
            return self._say(SLEEP_REPLY_TEXT, then=HandsFreeState.SLEEP)
        if rest := self.voice.take_rest(text):
            return self._say(rest)
        self.session_id = self.voice.idle.current(self.session_id)
        try:
            reply = self.voice.answer(text, self.session_id)
        except TransientError as exc:
            return self._service_failed(exc)
        self._service_errors = 0
        self.session_id = reply.get("session_id") or self.session_id
        return self._say(self.voice.shorten(reply["text"]))

    def _heard_text(self) -> str:
        """Tekst wypowiedzi: treść spod wake worda (już rozpoznana) albo nagranie."""
        if self._command:
            text, self._command = self._command, ""
            self.voice.echo(f"Ty: {text}")
            return text
        audio, self._audio = self._audio, None
        assert audio is not None  # ustawione w stanie RECORDING
        return self.voice.hear(audio)

    def _say(self, text: str, then: HandsFreeState = HandsFreeState.RECORDING) -> HandsFreeState:
        """Zaplanuj wypowiedź i stan po niej."""
        self._reply = text
        self._after_reply = then
        return HandsFreeState.SPEAKING

    def _service_failed(self, error: TransientError) -> HandsFreeState:
        """Powiedz o błędzie usługi i słuchaj dalej; ostatni dozwolony z rzędu przerywa tryb."""
        self._service_errors += 1
        if self._service_errors >= MAX_SERVICE_ERRORS:
            raise error
        self.voice.echo(str(error))
        return self._say(SERVICE_ERROR_TEXT)
