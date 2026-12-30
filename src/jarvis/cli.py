"""Wiersz poleceń `jarvis`: usługa (`serve`) i klient, który rozmawia z nią tylko przez API."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, NoReturn

import typer

from jarvis.client import ClientError, JarvisClient, TransientError
from jarvis.config import (
    DEFAULT_ENV_FILE,
    ConfigError,
    Settings,
    load_private_dir,
    load_session_idle_min,
    load_settings,
    load_tts_voice,
)
from jarvis.guard import ensure_subscription_only
from jarvis.log import TELEGRAM_LOG_FILE_NAME, setup_logging
from jarvis.session import SessionIdle

if TYPE_CHECKING:
    from jarvis.telegram import VoiceMessages
    from jarvis.voice.barge import BargeIn
    from jarvis.voice.handsfree import HandsFreeLoop
    from jarvis.voice.ptt import VoiceLoop
    from jarvis.voice.stt import Stt
    from jarvis.voice.tts import Audio
    from jarvis.voice.wake import WhisperNameDetector, WhisperWakeDetector

MISSING_TOKEN_TEXT = "Brak JARVIS_LOCAL_TOKEN w pliku .env. Klient potrzebuje tokenu usługi."
MISSING_TELEGRAM_TEXT = (
    "Brak TELEGRAM_BOT_TOKEN lub TELEGRAM_ALLOWED_USER_ID w pliku .env (wzór w .env.example)."
)
EXIT_WORDS = frozenset({"koniec", "exit", "quit"})
POLL_INTERVAL_S = 2.0
MAX_POLL_ERRORS = 3  # tyle chwilowych błędów z rzędu kończy odpytywanie w `run`
EXIT_INTERRUPTED = 130  # Ctrl+C: wynik zadania nieznany
RUN_LOST_TEXT = (
    "Usługa nie pamięta tego uruchomienia (np. po restarcie). "
    "Sprawdź: `jarvis task show {task_id}`."
)
RUN_LEFT_TEXT = (
    "Koniec czekania, ale {task_id} zostaje w usłudze i Friday je wykona. "
    "Wynik: `jarvis task show {task_id}`."
)
TASK_SECTIONS = (
    ("goal", "Cel"),
    ("criteria", "Kryteria ukończenia"),
    ("notes", "Notatki"),
    ("log", "Log wykonania"),
)

app = typer.Typer(help="Jarvis — lokalny asystent.", no_args_is_help=True)
task_app = typer.Typer(help="Zadania w vaulcie.", no_args_is_help=True)
app.add_typer(task_app, name="task")
report_app = typer.Typer(help="Raporty w vaulcie.", no_args_is_help=True)
app.add_typer(report_app, name="report")


@app.callback()
def main() -> None:
    """Jarvis — lokalny asystent."""


@app.command()
def serve() -> None:
    """Uruchom usługę Jarvisa na 127.0.0.1."""
    from jarvis.api import serve as run_service  # import tu: CLI nie ładuje silnika

    run_service()


@app.command("app")
def desktop_app() -> None:
    """Otwórz okno aplikacji z ikoną w zasobniku; bez działającej usługi uruchom też ją."""
    from jarvis.desktop import DesktopError, run_app  # import tu: biblioteka okna

    client = make_client()
    try:
        settings = load_settings()
        run_app(client, f"http://{settings.host}:{settings.port}", settings.local_token or "")
    except DesktopError as exc:
        _fail(exc)
    except KeyboardInterrupt:
        typer.echo("")
    finally:
        client.close()


def make_client(
    environ: Mapping[str, str] | None = None, env_file: Path | None = DEFAULT_ENV_FILE
) -> JarvisClient:
    """Klient usługi z adresem i tokenem z konfiguracji (po sprawdzeniu strażnika)."""
    ensure_subscription_only(environ, env_file)
    try:
        settings = load_settings(environ, env_file)
    except ConfigError as exc:
        raise SystemExit(str(exc)) from None
    if not settings.local_token:
        raise SystemExit(MISSING_TOKEN_TEXT)
    return JarvisClient(f"http://{settings.host}:{settings.port}", settings.local_token)


@app.command()
def chat(
    message: Annotated[str | None, typer.Argument(help="Wiadomość; bez niej tryb rozmowy.")] = None,
    session: Annotated[str | None, typer.Option(help="Kontynuuj rozmowę o tym id.")] = None,
) -> None:
    """Porozmawiaj z Jarvisem: jedna wiadomość albo rozmowa do „koniec”."""
    client = make_client()
    try:
        if message is not None:
            reply = client.chat(message, session)
            typer.echo(reply["text"])
            if reply.get("session_id"):
                typer.echo(f"(sesja: {reply['session_id']})", err=True)
        else:
            _conversation(client, session, SessionIdle(load_session_idle_min()))
    except ClientError as exc:
        _fail(exc)
    finally:
        client.close()


def _conversation(client: JarvisClient, session_id: str | None, idle: SessionIdle) -> None:
    """Pętla rozmowy; pusta linia, „koniec” albo koniec wejścia kończy.

    Po przerwie dłuższej niż limit w `idle` zaczyna się nowa sesja.
    """
    typer.echo("Rozmowa z Jarvisem. Napisz „koniec”, aby zakończyć.")
    while True:
        try:
            line = input("Ty: ").strip()
        except EOFError:
            return
        if not line or line.lower() in EXIT_WORDS:
            return
        session_id = idle.current(session_id)
        reply = client.chat(line, session_id)
        idle.touch()
        session_id = reply.get("session_id") or session_id
        typer.echo(f"Jarvis: {reply['text']}")


@task_app.command("list")
def task_list(
    status: Annotated[str | None, typer.Option(help="Tylko zadania o tym statusie.")] = None,
) -> None:
    """Lista zadań."""
    tasks = _call(lambda client: client.list_tasks(status))
    if not tasks:
        typer.echo("Brak zadań.")
    for task in tasks:
        typer.echo(f"{task['id']}  [{task['status']}]  {task['title']}  ({task['priority']})")


@task_app.command("show")
def task_show(task_id: Annotated[str, typer.Argument(help="Id zadania, np. T-0001.")]) -> None:
    """Pełne zadanie z treścią sekcji."""
    task = _call(lambda client: client.show_task(task_id))
    typer.echo(f"{task['id']} — {task['title']}")
    typer.echo(f"Status: {task['status']}  Priorytet: {task['priority']}  Agent: {task['agent']}")
    typer.echo(f"Utworzono: {task['created']}  Zmieniono: {task['updated']}")
    for key, heading in TASK_SECTIONS:
        typer.echo(f"\n## {heading}\n{task.get(key) or '(brak)'}")


@task_app.command("unblock")
def task_unblock(task_id: Annotated[str, typer.Argument(help="Id zadania, np. T-0001.")]) -> None:
    """Odblokuj zadanie: `blocked` → `todo`."""
    task = _call(lambda client: client.unblock_task(task_id))
    typer.echo(f"{task['id']}: status {task['status']}")


@app.command()
def run(task_id: Annotated[str, typer.Argument(help="Id zadania, np. T-0001.")]) -> None:
    """Przekaż zadanie `todo` Fridayowi i czekaj na wynik (Ctrl+C kończy tylko czekanie)."""
    result = _call(lambda client: _run_and_wait(client, task_id))
    status = f"status {result['status']}" if result["status"] else "bez wyniku"
    typer.echo(f"{result['task_id']}: {status} ({result['outcome']})")
    typer.echo(result["text"])
    if result["outcome"] != "ok":
        raise typer.Exit(1)


def _run_and_wait(client: JarvisClient, task_id: str) -> dict[str, Any]:
    """Zgłoś zadanie i odpytuj usługę o wynik; Ctrl+C nie przerywa pracy Fridaya."""
    accepted = client.run_task(task_id)
    if accepted["position"]:
        text = f"{task_id} czeka w kolejce, zadań przed nim: {accepted['position']}."
    else:
        text = f"Friday pracuje nad {task_id}. To może potrwać."
    try:
        typer.echo(f"{text} Ctrl+C kończy tylko czekanie.", err=True)
        return _wait_for_result(client, accepted["run_id"], task_id)
    except KeyboardInterrupt:
        typer.echo(RUN_LEFT_TEXT.format(task_id=task_id), err=True)
        raise typer.Exit(EXIT_INTERRUPTED) from None


def _wait_for_result(client: JarvisClient, run_id: str, task_id: str) -> dict[str, Any]:
    """Odpytuj `GET /runner`, aż uruchomienie `run_id` się skończy."""
    errors = 0
    while True:
        try:
            state = client.runner_state()
            errors = 0
        except TransientError:
            errors += 1
            if errors == MAX_POLL_ERRORS:
                raise
        else:
            for finished in state["finished"]:
                if finished["run_id"] == run_id:
                    return finished
            active = [*state["queue"], *([state["current"]] if state["current"] else [])]
            if all(item["run_id"] != run_id for item in active):
                raise ClientError(RUN_LOST_TEXT.format(task_id=task_id))
        time.sleep(POLL_INTERVAL_S)


@app.command()
def say(
    text: Annotated[str, typer.Argument(help="Tekst do wypowiedzenia.")],
    output: Annotated[
        Path | None, typer.Option(help="Zapisz audio do pliku WAV zamiast odtwarzać.")
    ] = None,
    voice_name: Annotated[
        str | None,
        typer.Option("--voice", help="Głos z `jarvis voices` (domyślnie JARVIS_TTS_VOICE)."),
    ] = None,
) -> None:
    """Wypowiedz tekst lokalnym głosem (Piper), bez usługi."""
    from jarvis.voice import pronunciation, speech, tts  # import tu: ciężkie biblioteki

    try:
        lexicon = pronunciation.load_pronunciation(load_private_dir())
        speaker = tts.Tts(tts.voice_path(voice_name or load_tts_voice()))
        audio = speaker.synthesize(lexicon.apply(speech.clean_for_speech(text)))
        if output is not None:
            audio.save_wav(output)
            typer.echo(f"Zapisano {output} ({audio.duration_s:.1f} s).")
        else:
            tts.play_sounddevice(audio)
    except (tts.TtsError, OSError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None


@app.command()
def voices() -> None:
    """Wypisz pobrane głosy i odtwórz każdy tym samym zdaniem."""
    from jarvis.voice import tts  # import tu: ciężkie biblioteki

    names = tts.available_voices()
    if not names:
        typer.echo(
            "Brak pobranych głosów. Uruchom: uv run python scripts/download_models.py", err=True
        )
        raise typer.Exit(1)
    current = load_tts_voice()
    try:
        for name in names:
            typer.echo(f"{name} (wybrany)" if name == current else name)
            tts.play_sounddevice(tts.Tts(tts.voice_path(name)).synthesize(tts.SAMPLE_SENTENCE))
    except tts.TtsError as exc:
        _fail(exc)
    except KeyboardInterrupt:
        typer.echo("")


@app.command()
def voice(
    vad: Annotated[
        bool, typer.Option("--vad", help="Kończ nagranie samo, gdy zamilkniesz.")
    ] = False,
    wake: Annotated[
        bool, typer.Option("--wake", help="Bez klawiatury: czekaj na „Jarvis” (zawiera --vad).")
    ] = False,
) -> None:
    """Rozmowa głosowa: Enter zaczyna i kończy nagranie (--vad: kończy je cisza)."""
    from jarvis.voice import ptt, stt  # import tu: głos ładuje ciężkie biblioteki
    from jarvis.voice.vad import VadError
    from jarvis.voice.wake import WakeWordError

    client = make_client()
    client.source = "voice"
    client.mode = "voice"
    try:
        client.health()
        if wake:
            build_hands_free_loop(client).run()
        else:
            build_voice_loop(client, vad).run()
    except (ClientError, ptt.MicrophoneError, stt.SttError, VadError, WakeWordError) as exc:
        _fail(exc)
    except KeyboardInterrupt:
        typer.echo("")
    finally:
        client.close()


def build_voice_loop(
    client: JarvisClient, vad: bool = False, barge_in: BargeIn | None = None
) -> VoiceLoop:
    """Pętla głosowa: mikrofon, STT z `.env`, usługa przez `client`, głos Piper, opcjonalnie VAD.

    `barge_in` pozwala przerwać mówienie.
    """
    from jarvis.voice import pronunciation, ptt, speech, stt, tts
    from jarvis.voice.vad import SpeechEndDetector

    settings = load_settings()
    speaker = tts.Tts(tts.voice_path(settings.tts_voice))
    lexicon = pronunciation.load_pronunciation(load_private_dir())

    def synthesize(sentence: str) -> tts.Audio:
        """Synteza zdania ze słownikiem wymowy; tekst na ekranie zostaje bez zmian."""
        return speaker.synthesize(lexicon.apply(sentence))

    def speak(text: str) -> bool:
        """Wypowiedz tekst; `True`, gdy ktoś go przerwał."""
        if barge_in is not None:
            return barge_in.speak(text, synthesize)
        return speech.speak_sentences(text, synthesize, tts.play_sounddevice)

    return ptt.VoiceLoop(
        chat=client.chat,
        transcribe=stt.Stt.from_settings(settings).transcribe,
        speak=speak,
        recorder=ptt.SoundDeviceRecorder(),
        echo=typer.echo,
        new_detector=(lambda: SpeechEndDetector(settings.vad_silence_ms)) if vad else None,
        idle=SessionIdle(load_session_idle_min()),
        max_sentences=settings.voice_max_sentences,
        expand_words=settings.expand_words,
    )


def build_hands_free_loop(client: JarvisClient) -> HandsFreeLoop:
    """Tryb `--wake`: detektor imienia, przerywanie i sygnał wokół pętli głosowej z VAD."""
    from jarvis.voice import barge, handsfree, ptt, tts, wake

    settings = load_settings()
    listener = ptt.SoundDeviceRecorder(keep_audio=False)
    detector: wake.WakeDetector
    if settings.wake_engine == "openwakeword":
        detector = wake.WakeWordDetector(settings.wake_threshold)
        # Osobny model: wątek przerywania może kończyć pracę, gdy zaczyna się czuwanie.
        interrupter = wake.WakeWordDetector(settings.wake_threshold)
        barge_in = barge.BargeIn(listener, interrupter, tts.play_sounddevice, echo=typer.echo)
        voice = build_voice_loop(client, vad=True, barge_in=barge_in)
        phrase = handsfree.OPENWAKEWORD_PHRASE
    else:
        light = load_wake_stt(settings)
        barge_in = barge.BargeIn(
            listener,
            build_whisper_interrupter(settings, light),
            tts.play_sounddevice,
            settings.wake_words,
            echo=typer.echo,
        )
        voice = build_voice_loop(client, vad=True, barge_in=barge_in)
        detector = build_whisper_wake(settings, light, voice.transcribe)
        phrase = settings.wake_words[0].capitalize()
    return handsfree.HandsFreeLoop(
        voice=voice,
        wait_for_wake=lambda: wake.wait_for_wake_word(listener, detector),
        signal=lambda: tts.play_sounddevice(handsfree.signal_tone()),
        sleep_signal=lambda: tts.play_sounddevice(handsfree.signal_tone(handsfree.SLEEP_SIGNAL_HZ)),
        awake_timeout_s=settings.awake_timeout_s,
        sleep_words=settings.sleep_words,
        wake_phrase=phrase,
    )


def load_wake_stt(settings: Settings) -> Stt:
    """Lekki model STT szukający imienia, wczytany od razu (pierwsze wezwanie nie czeka)."""
    from jarvis.voice import stt

    light = stt.Stt(settings.wake_stt_model, settings.stt_device, settings.stt_compute_type)
    light.load()
    return light


def build_whisper_interrupter(settings: Settings, light: Stt) -> WhisperNameDetector:
    """Detektor imienia działający w trakcie mówienia Jarvisa."""
    from jarvis.voice import vad, wake

    return wake.WhisperNameDetector(
        light.transcribe,
        lambda: vad.SpeechEndDetector(settings.vad_silence_ms),
        settings.wake_words,
    )


def build_whisper_wake(
    settings: Settings, light: Stt, transcribe_command: Callable[[Audio], str]
) -> WhisperWakeDetector:
    """Detektor imienia: szuka go lekki model, a treść po nim rozpoznaje `transcribe_command`."""
    from jarvis.voice import vad, wake

    return wake.WhisperWakeDetector(
        light.transcribe,
        transcribe_command,
        lambda: vad.SpeechEndDetector(settings.vad_silence_ms),
        settings.wake_words,
    )


@app.command()
def telegram() -> None:
    """Uruchom bota Telegram (osobny proces, działa do Ctrl+C)."""
    from jarvis.secret_filter import SecretFilter
    from jarvis.telegram import TelegramBotError, run_bot  # import tu: ciężka biblioteka
    from jarvis.telegram_events import CURSOR_FILE_NAME, RunNotifier
    from jarvis.telegram_inbox import InboxPanel

    client = make_client()
    client.source = "telegram"
    try:
        settings = load_settings()
        if not settings.telegram_bot_token or settings.telegram_allowed_user_id is None:
            raise SystemExit(MISSING_TELEGRAM_TEXT)
        setup_logging(settings.log_dir, settings.log_level, file_name=TELEGRAM_LOG_FILE_NAME)
        _warn_if_service_down(client)
        secrets = SecretFilter(settings.secret_values)
        typer.echo("Bot Telegram działa. Ctrl+C kończy.")
        run_bot(
            settings.telegram_bot_token,
            settings.telegram_allowed_user_id,
            client.chat,
            SessionIdle(settings.session_idle_min),
            build_voice_messages(settings),
            InboxPanel(client, secrets),
            RunNotifier(client, settings.log_dir / CURSOR_FILE_NAME, secrets),
            secrets,
        )
    except TelegramBotError as exc:
        _fail(exc)
    except KeyboardInterrupt:
        typer.echo("")
    finally:
        client.close()


def build_voice_messages(settings: Settings) -> VoiceMessages:
    """Głosówki bota: STT z `.env`, a przy `TELEGRAM_VOICE_REPLY` także głos Piper."""
    from jarvis.telegram import VoiceMessages
    from jarvis.voice import ogg, pronunciation, speech, stt, tts

    recognizer = stt.Stt.from_settings(settings)
    speaker = tts.Tts(tts.voice_path(settings.tts_voice))
    lexicon = pronunciation.load_pronunciation(settings.private_dir)

    def synthesize(text: str) -> bytes:
        """Synteza jak w `jarvis say`: czyszczenie tekstu, potem słownik wymowy."""
        return ogg.encode_ogg(speaker.synthesize(lexicon.apply(speech.clean_for_speech(text))))

    return VoiceMessages(
        transcribe=lambda data: recognizer.transcribe(ogg.decode_ogg(data)),
        synthesize=synthesize if settings.telegram_voice_reply else None,
    )


def _warn_if_service_down(client: JarvisClient) -> None:
    """Bot działa też bez usługi, bo można ją uruchomić później; wtedy tylko ostrzeż."""
    try:
        client.health()
    except ClientError as exc:
        typer.echo(f"Ostrzeżenie: {exc}", err=True)


@app.command()
def usage() -> None:
    """Licznik wywołań modelu."""
    data = _call(lambda client: client.usage())
    typer.echo(f"Wywołania modelu: {data['calls']}")
    for outcome, count in sorted(data["by_outcome"].items()):
        typer.echo(f"  {outcome}: {count}")


@report_app.callback()
def report() -> None:
    """Raporty w vaulcie."""


@report_app.command("daily")
def report_daily(
    day: Annotated[
        datetime | None,
        typer.Option("--date", formats=["%Y-%m-%d"], help="Dzień raportu; domyślnie dziś."),
    ] = None,
) -> None:
    """Zapisz raport dzienny: streszczenie rozmów i liczby o pracy agentów."""
    result = _call(lambda client: client.daily_report(day.date().isoformat() if day else None))
    typer.echo(f"Zapisano raport: {result['path']}")


@report_app.command("monthly")
def report_monthly(
    month: Annotated[
        datetime | None,
        typer.Option("--month", formats=["%Y-%m"], help="Miesiąc raportu; domyślnie poprzedni."),
    ] = None,
) -> None:
    """Zapisz raport miesięczny na podstawie raportów dziennych."""
    result = _call(lambda client: client.monthly_report(f"{month:%Y-%m}" if month else None))
    typer.echo(f"Zapisano raport: {result['path']}")


def _call[T](action: Callable[[JarvisClient], T]) -> T:
    """Wykonaj jedno wywołanie API; błąd → komunikat na stderr i kod wyjścia 1."""
    client = make_client()
    try:
        return action(client)
    except ClientError as exc:
        _fail(exc)
    finally:
        client.close()


def _fail(exc: Exception) -> NoReturn:
    """Wypisz komunikat błędu na stderr i zakończ z kodem 1."""
    typer.echo(str(exc), err=True)
    raise typer.Exit(1)
