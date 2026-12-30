"""Testy bota Telegram z atrapą API (`FakeSession`), bez sieci i bez prawdziwego tokenu."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncGenerator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import (
    ClientDecodeError,
    TelegramNetworkError,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.methods import (
    DeleteWebhook,
    GetFile,
    GetMe,
    GetUpdates,
    SendChatAction,
    SendMessage,
    SendVoice,
    TelegramMethod,
)
from aiogram.types import File, Update, User
from aiohttp import ClientError as HttpError
from typer.testing import CliRunner

from jarvis import cli, telegram
from jarvis.client import SERVICE_DOWN_TEXT, ClientError, JarvisClient, TransientError
from jarvis.log import LOGGER_NAME, TELEGRAM_LOG_FILE_NAME, close_logging, setup_logging
from jarvis.secret_filter import HIDDEN, SecretFilter
from jarvis.session import SessionIdle
from jarvis.telegram_base import MESSAGE_LIMIT
from jarvis.telegram_events import RunNotifier
from jarvis.telegram_inbox import InboxPanel
from jarvis.voice import tts
from jarvis.voice.ogg import decode_ogg, encode_ogg
from jarvis.voice.stt import Stt, SttError
from jarvis.voice.tts import Audio, NoSpeechError, Tts, TtsError, voice_path

# Głos, na którym powstały testy z prawdziwymi modelami (niezależny od domyślnego).
REFERENCE_VOICE = voice_path("pl_PL-darkman-medium")
TOKEN = "123456:bardzo-tajny-token"
OWNER = 42
STRANGER = 666
SECRET_TEXT = "prywatna treść wiadomości"


class FakeSession(BaseSession):
    """Zapisuje wywołane metody; `respond` może zwrócić wynik albo rzucić wyjątek."""

    def __init__(self, respond: Callable[[TelegramMethod[Any]], Any] = lambda method: True) -> None:
        super().__init__()
        self.calls: list[TelegramMethod[Any]] = []
        self.closed = False
        self.file: bytes | Exception = b""  # treść pobieranego pliku albo błąd
        self._respond = respond

    async def close(self) -> None:
        self.closed = True

    async def make_request(
        self, bot: Bot, method: TelegramMethod[Any], timeout: int | None = None
    ) -> Any:
        self.calls.append(method)
        return self._respond(method)

    async def stream_content(self, *args: Any, **kwargs: Any) -> AsyncGenerator[bytes, None]:
        if isinstance(self.file, Exception):
            raise self.file
        yield self.file

    @property
    def sent(self) -> list[tuple[int | str, str]]:
        """Wysłane wiadomości: `(chat_id, tekst)`."""
        return [(c.chat_id, c.text) for c in self.calls if isinstance(c, SendMessage)]


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    library = logging.getLogger("aiogram")
    handlers, propagate = library.handlers, library.propagate
    yield
    library.handlers, library.propagate = handlers, propagate
    close_logging()
    logging.getLogger(LOGGER_NAME).setLevel(logging.NOTSET)


def _user(user_id: int) -> dict[str, Any]:
    return {"id": user_id, "is_bot": False, "first_name": "Ktoś"}


def _message(text: str, user_id: int | None = OWNER, chat_type: str = "private") -> Update:
    message: dict[str, Any] = {
        "message_id": 1,
        "date": 0,
        "chat": {"id": user_id or -100, "type": chat_type},
        "text": text,
    }
    if user_id is not None:
        message["from"] = _user(user_id)
    return Update.model_validate({"update_id": 1, "message": message})


def no_chat(message: str, session_id: str | None) -> dict[str, Any]:
    """Usługa, której dany test nie powinien wołać."""
    raise AssertionError("nieoczekiwane wywołanie /chat")


def _no_transcription(data: bytes) -> str:
    raise AssertionError("nieoczekiwane rozpoznawanie mowy")


NO_VOICE = telegram.VoiceMessages(transcribe=_no_transcription)


def no_service() -> JarvisClient:
    """Klient usługi, która nie działa."""

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("brak")

    return JarvisClient("http://127.0.0.1:8765", "t", httpx.MockTransport(refuse))


def no_inbox() -> InboxPanel:
    """Inbox bez działającej usługi, dla testów, które go nie używają."""
    return InboxPanel(no_service())


def no_notifier() -> RunNotifier:
    """Powiadomienia bez działającej usługi, dla testów, które ich nie używają."""
    return RunNotifier(no_service(), Path("nieużywany"))


async def no_watch() -> None:
    """Zadanie w tle, które od razu się kończy."""


class FakeChat:
    """Zapisuje wywołania `/chat`; odpowiada kolejnymi `replies` (słownik albo wyjątek)."""

    def __init__(self, *replies: dict[str, Any] | Exception) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.modes: list[str | None] = []
        self._replies = iter(replies)

    def __call__(
        self, message: str, session_id: str | None, mode: str | None = None
    ) -> dict[str, Any]:
        self.calls.append((message, session_id))
        self.modes.append(mode)
        reply = next(self._replies)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _reply(text: str = "ok", session_id: str | None = "s-1") -> dict[str, Any]:
    return {"session_id": session_id, "text": text, "outcome": "ok"}


def _feed(
    update: Update,
    conversation: telegram.Conversation | None = None,
    chat: telegram.ChatCall = no_chat,
    session: FakeSession | None = None,
    voice: telegram.VoiceMessages | None = None,
) -> FakeSession:
    """Przepuść aktualizację przez cały tor bota i zwróć atrapę z wywołaniami."""
    session = session or FakeSession()
    dispatcher = telegram.build_dispatcher(
        OWNER, conversation or telegram.Conversation(), chat, voice or NO_VOICE, no_inbox()
    )
    asyncio.run(dispatcher.feed_update(Bot(TOKEN, session=session), update))
    return session


# --- komendy ---


@pytest.mark.parametrize(
    ("command", "reply"),
    [
        ("/start", telegram.START_TEXT),
        ("/pomoc", telegram.HELP_TEXT),
        ("/nowa", telegram.NEW_CONVERSATION_TEXT),
    ],
)
def test_owner_command_gets_reply(command: str, reply: str) -> None:
    assert _feed(_message(command)).sent == [(OWNER, reply)]


def test_help_lists_every_command() -> None:
    for command in ("/start", "/pomoc", "/nowa", "/inbox"):
        assert command in telegram.HELP_TEXT


def test_new_conversation_forgets_session() -> None:
    conversation = telegram.Conversation(session_id="s-1")
    _feed(_message("/nowa"), conversation)
    assert conversation.session_id is None


def test_other_commands_keep_session() -> None:
    conversation = telegram.Conversation(session_id="s-1")
    _feed(_message("/pomoc"), conversation)
    assert conversation.session_id == "s-1"


def test_unknown_command_does_not_reach_model() -> None:
    assert _feed(_message("/clear")).sent == [(OWNER, telegram.UNKNOWN_COMMAND_TEXT)]


# --- rozmowa ---


def test_message_goes_to_chat_and_session_continues() -> None:
    chat = FakeChat(_reply("Cześć!"), _reply("Dobrze."))
    conversation = telegram.Conversation()
    assert _feed(_message("Hej"), conversation, chat).sent == [(OWNER, "Cześć!")]
    assert _feed(_message("Co tam?"), conversation, chat).sent == [(OWNER, "Dobrze.")]
    assert chat.calls == [("Hej", None), ("Co tam?", "s-1")]


def test_session_expires_after_idle_time() -> None:
    now = [0.0]
    conversation = telegram.Conversation(idle=SessionIdle(30, clock=lambda: now[0]))
    chat = FakeChat(_reply(), _reply(), _reply(session_id="s-2"))
    _feed(_message("a"), conversation, chat)
    now[0] += 29 * 60
    _feed(_message("b"), conversation, chat)
    now[0] += 30 * 60
    _feed(_message("c"), conversation, chat)
    assert [session_id for _, session_id in chat.calls] == [None, "s-1", None]
    assert conversation.session_id == "s-2"


def test_new_conversation_starts_without_session() -> None:
    chat = FakeChat(_reply(), _reply())
    conversation = telegram.Conversation()
    _feed(_message("a"), conversation, chat)
    _feed(_message("/nowa"), conversation, chat)
    _feed(_message("b"), conversation, chat)
    assert chat.calls[-1] == ("b", None)


def test_late_reply_does_not_undo_new_conversation() -> None:
    conversation = telegram.Conversation(session_id="s-1")

    def chat(message: str, session_id: str | None) -> dict[str, Any]:
        conversation.reset()  # /nowa przyszło, zanim model odpowiedział
        return _reply("spóźniona")

    assert _feed(_message("a"), conversation, chat).sent == [(OWNER, "spóźniona")]
    assert conversation.session_id is None


def test_messages_are_handled_one_at_a_time() -> None:
    active: list[str] = []
    calls: list[tuple[str, str | None]] = []

    def chat(message: str, session_id: str | None) -> dict[str, Any]:
        assert active == []
        active.append(message)
        time.sleep(0.05)
        active.remove(message)
        calls.append((message, session_id))
        return _reply(message.upper())

    session = FakeSession()
    dispatcher = telegram.build_dispatcher(
        OWNER, telegram.Conversation(), chat, NO_VOICE, no_inbox()
    )
    bot = Bot(TOKEN, session=session)

    async def feed_both() -> None:
        await asyncio.gather(*(dispatcher.feed_update(bot, _message(text)) for text in "ab"))

    asyncio.run(feed_both())
    assert calls == [("a", None), ("b", "s-1")]
    assert session.sent == [(OWNER, "A"), (OWNER, "B")]


def test_typing_is_repeated_until_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telegram, "TYPING_INTERVAL_S", 0.001)
    seen_twice = threading.Event()
    actions: list[SendChatAction] = []

    def respond(method: TelegramMethod[Any]) -> Any:
        if isinstance(method, SendChatAction):
            actions.append(method)
            if len(actions) == 2:
                seen_twice.set()
        return True

    def chat(message: str, session_id: str | None) -> dict[str, Any]:
        assert seen_twice.wait(5)
        return _reply()

    session = _feed(_message("a"), chat=chat, session=FakeSession(respond))
    assert (actions[0].chat_id, actions[0].action) == (OWNER, "typing")
    assert isinstance(session.calls[-1], SendMessage)


def test_typing_failure_does_not_lose_reply() -> None:
    def respond(method: TelegramMethod[Any]) -> Any:
        if isinstance(method, SendChatAction):
            raise TelegramNetworkError(method, "brak")
        return True

    session = _feed(_message("a"), chat=FakeChat(_reply()), session=FakeSession(respond))
    assert session.sent == [(OWNER, "ok")]


@pytest.mark.parametrize(
    "error", [TransientError(SERVICE_DOWN_TEXT), ClientError("Błędny token usługi.")]
)
def test_service_error_is_reported_and_keeps_session(
    error: ClientError, caplog: pytest.LogCaptureFixture
) -> None:
    conversation = telegram.Conversation(session_id="s-1")
    session = _feed(_message(SECRET_TEXT), conversation, FakeChat(error))
    assert session.sent == [(OWNER, str(error))]
    assert conversation.session_id == "s-1"
    assert type(error).__name__ in caplog.text
    assert SECRET_TEXT not in caplog.text


def test_long_reply_is_sent_in_parts() -> None:
    text = "a" * 4000 + "\n\n" + "b" * 4000
    session = _feed(_message("a"), chat=FakeChat(_reply(text)))
    assert session.sent == [(OWNER, "a" * 4000), (OWNER, "b" * 4000)]


def test_empty_reply_is_replaced() -> None:
    session = _feed(_message("a"), chat=FakeChat(_reply(" \n")))
    assert session.sent == [(OWNER, telegram.EMPTY_REPLY_TEXT)]


def test_waiting_for_model_does_not_block_exit() -> None:
    release = threading.Event()

    def chat(message: str, session_id: str | None) -> dict[str, Any]:
        release.wait(10)
        return _reply()

    dispatcher = telegram.build_dispatcher(
        OWNER, telegram.Conversation(), chat, NO_VOICE, no_inbox()
    )
    bot = Bot(TOKEN, session=FakeSession())

    async def interrupted() -> None:
        async with asyncio.timeout(0.05):
            await dispatcher.feed_update(bot, _message("a"))

    started = time.monotonic()
    with pytest.raises(TimeoutError):
        asyncio.run(interrupted())
    assert time.monotonic() - started < 5
    release.set()


# --- głosówki ---

TONE = Audio((np.sin(np.arange(16000) / 6) * 8000).astype(np.int16).tobytes(), 16000)
OGG = encode_ogg(TONE)


def _voice(user_id: int = OWNER, duration: int = 2) -> Update:
    voice = {"file_id": "f-1", "file_unique_id": "u-1", "duration": duration}
    message = {
        "message_id": 1,
        "date": 0,
        "chat": {"id": user_id, "type": "private"},
        "from": _user(user_id),
        "voice": voice,
    }
    return Update.model_validate({"update_id": 1, "message": message})


def _voice_session(file: bytes | Exception = OGG) -> FakeSession:
    """Atrapa, z której można pobrać głosówkę o podanej treści."""

    def respond(method: TelegramMethod[Any]) -> Any:
        if isinstance(method, GetFile):
            return File(file_id="f-1", file_unique_id="u-1", file_path="voice/f.oga")
        return True

    session = FakeSession(respond)
    session.file = file
    return session


def _raising(error: Exception) -> Callable[[Any], Any]:
    def call(argument: Any) -> Any:
        raise error

    return call


def _sent_voices(session: FakeSession) -> list[bytes]:
    return [c.voice.data for c in session.calls if isinstance(c, SendVoice)]


def test_voice_message_is_transcribed_and_answered_with_text() -> None:
    received: list[bytes] = []

    def transcribe(data: bytes) -> str:
        received.append(data)
        return " Która godzina? "

    chat = FakeChat(_reply("Piąta."))
    conversation = telegram.Conversation(session_id="s-0")
    session = _feed(
        _voice(), conversation, chat, _voice_session(), telegram.VoiceMessages(transcribe)
    )
    assert received == [OGG]
    assert chat.calls == [("Która godzina?", "s-0")]
    assert conversation.session_id == "s-1"
    assert session.sent == [(OWNER, "Piąta.")]
    assert _sent_voices(session) == []
    assert any(isinstance(call, SendChatAction) for call in session.calls)


def test_only_voice_messages_use_voice_mode() -> None:
    chat = FakeChat(_reply(), _reply())
    voice = telegram.VoiceMessages(lambda data: "Hej")
    _feed(_voice(), chat=chat, session=_voice_session(), voice=voice)
    _feed(_message("Hej"), chat=chat)
    assert chat.modes == ["voice", None]  # `None`: domyślny tryb klienta, czyli `text`


def test_voice_reply_follows_text() -> None:
    voice = telegram.VoiceMessages(lambda data: "Hej", lambda text: text.encode())
    session = _feed(
        _voice(), chat=FakeChat(_reply("Cześć!")), session=_voice_session(), voice=voice
    )
    assert session.sent == [(OWNER, "Cześć!")]
    assert _sent_voices(session) == ["Cześć!".encode()]
    assert isinstance(session.calls[-1], SendVoice)


def test_text_message_gets_no_voice_reply() -> None:
    voice = telegram.VoiceMessages(_no_transcription, _raising(AssertionError("synteza")))
    session = _feed(_message("Hej"), chat=FakeChat(_reply()), voice=voice)
    assert session.sent == [(OWNER, "ok")]


def test_service_error_is_not_spoken() -> None:
    voice = telegram.VoiceMessages(lambda data: "Hej", _raising(AssertionError("synteza")))
    chat = FakeChat(TransientError(SERVICE_DOWN_TEXT))
    session = _feed(_voice(), chat=chat, session=_voice_session(), voice=voice)
    assert session.sent == [(OWNER, SERVICE_DOWN_TEXT)]


@pytest.mark.parametrize(
    ("error", "extra"),
    [(NoSpeechError("Brak tekstu."), []), (TtsError("Brak modelu."), [(OWNER, "Brak modelu.")])],
)
def test_failed_synthesis_keeps_text_reply(error: TtsError, extra: list[Any]) -> None:
    voice = telegram.VoiceMessages(lambda data: "Hej", _raising(error))
    session = _feed(_voice(), chat=FakeChat(_reply()), session=_voice_session(), voice=voice)
    assert session.sent == [(OWNER, "ok"), *extra]


def test_silent_voice_message_does_not_reach_model() -> None:
    voice = telegram.VoiceMessages(lambda data: " ")
    session = _feed(_voice(), session=_voice_session(), voice=voice)
    assert session.sent == [(OWNER, telegram.NOTHING_HEARD_TEXT)]


def test_unrecognised_voice_message_is_reported() -> None:
    voice = telegram.VoiceMessages(_raising(SttError("Nie udało się.")))
    session = _feed(_voice(), session=_voice_session(), voice=voice)
    assert session.sent == [(OWNER, "Nie udało się.")]


@pytest.mark.parametrize("error", [HttpError(TOKEN), TimeoutError(TOKEN)])
def test_failed_download_is_reported_without_token(
    error: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    session = _feed(_voice(), session=_voice_session(error))
    assert session.sent == [(OWNER, telegram.DOWNLOAD_FAILED_TEXT)]
    assert type(error).__name__ in caplog.text
    assert TOKEN not in caplog.text


def test_too_long_voice_message_is_not_downloaded() -> None:
    session = _feed(_voice(duration=telegram.MAX_VOICE_S + 1))
    assert session.sent == [(OWNER, telegram.VOICE_TOO_LONG_TEXT.format(minutes=10))]
    assert not any(isinstance(call, GetFile) for call in session.calls)


def test_stranger_voice_message_is_ignored() -> None:
    assert _feed(_voice(user_id=STRANGER)).calls == []


def _voice_settings(private_dir: Path, voice_reply: bool = True) -> Any:
    return SimpleNamespace(
        private_dir=private_dir,
        stt_model="small",
        stt_device="cpu",
        stt_compute_type=None,
        tts_voice=REFERENCE_VOICE.stem,
        telegram_voice_reply=voice_reply,
    )


def test_voice_messages_use_stt_cleaning_and_pronunciation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    heard: list[Audio] = []
    spoken: list[str] = []
    models: list[Path] = []

    def transcribe(self: Stt, audio: Audio) -> str:
        heard.append(audio)
        return "tekst"

    def synthesize(self: Tts, text: str) -> Audio:
        spoken.append(text)
        models.append(self._model_path)
        return TONE

    monkeypatch.setattr(Stt, "transcribe", transcribe)
    monkeypatch.setattr(tts.Tts, "synthesize", synthesize)
    (tmp_path / "pronunciation.txt").write_text("GitHub = githab", encoding="utf-8")
    voice = cli.build_voice_messages(_voice_settings(tmp_path))
    assert voice.transcribe(OGG) == "tekst"
    assert heard[0].duration_s == pytest.approx(TONE.duration_s, abs=0.05)
    assert voice.synthesize is not None
    assert decode_ogg(voice.synthesize("To **GitHub**.")).pcm
    assert spoken == ["To githab."]
    assert models == [REFERENCE_VOICE]  # głos z ustawień


def test_voice_reply_can_be_disabled(tmp_path: Path) -> None:
    assert cli.build_voice_messages(_voice_settings(tmp_path, False)).synthesize is None


@pytest.mark.slow
def test_whole_voice_path_with_real_models(tmp_path: Path) -> None:
    if not REFERENCE_VOICE.is_file():
        pytest.fail("Brak modelu: uruchom uv run python scripts/download_models.py")
    question = encode_ogg(Tts(REFERENCE_VOICE).synthesize("Utwórz zadanie testowe."))
    voice = cli.build_voice_messages(_voice_settings(tmp_path))
    chat = FakeChat(_reply("Zadanie zostało utworzone."))
    session = _feed(_voice(), chat=chat, session=_voice_session(question), voice=voice)
    [(heard, _)] = chat.calls
    assert "zadanie" in heard.lower()
    assert session.sent == [(OWNER, "Zadanie zostało utworzone.")]
    [reply] = _sent_voices(session)
    assert "zadanie" in voice.transcribe(reply).lower()


# --- podział wiadomości ---


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        ("", []),
        ("  \n ", []),
        ("krótki", ["krótki"]),
        ("0123456789", ["0123456789"]),
        ("aa bb\n\ncc dd ee", ["aa bb", "cc dd ee"]),
        ("aa bb\ncc dd ee", ["aa bb", "cc dd ee"]),
        ("aaaa bbbb cccc", ["aaaa bbbb", "cccc"]),
        ("0123456789 abc", ["0123456789", "abc"]),
        ("0123456789abc", ["0123456789", "abc"]),
        ("aaaaaaaa\n  bbbb", ["aaaaaaaa", "  bbbb"]),
        ("a" + " " * 30 + "b", ["a", "b"]),
    ],
)
def test_split_message(text: str, parts: list[str]) -> None:
    assert telegram.split_message(text, limit=10) == parts


def test_split_counts_emoji_as_two_units() -> None:
    parts = telegram.split_message("😀" * 5000)
    assert "".join(parts) == "😀" * 5000
    assert all(len(p.encode("utf-16-le")) // 2 <= MESSAGE_LIMIT for p in parts)


# --- tylko właściciel ---


@pytest.mark.parametrize("command", ["/start", "/pomoc", "/nowa", "zwykły tekst"])
def test_stranger_is_ignored(command: str) -> None:
    conversation = telegram.Conversation(session_id="s-1")
    session = _feed(_message(command, user_id=STRANGER), conversation)
    assert session.calls == []
    assert conversation.session_id == "s-1"


def test_stranger_is_logged_without_content(caplog: pytest.LogCaptureFixture) -> None:
    _feed(_message(f"/start {SECRET_TEXT}", user_id=STRANGER))
    assert "obcego użytkownika" in caplog.text
    assert str(STRANGER) in caplog.text
    assert SECRET_TEXT not in caplog.text


def test_update_without_sender_is_ignored() -> None:
    assert _feed(_message("/start", user_id=None, chat_type="group")).calls == []


def test_owner_in_group_is_ignored() -> None:
    assert _feed(_message("/start", chat_type="group")).calls == []


def _click(user_id: int) -> tuple[FakeSession, list[str]]:
    """Kliknięcie przycisku: filtr ma objąć też handlery dodane później."""
    clicks: list[str] = []
    dispatcher = telegram.build_dispatcher(
        OWNER, telegram.Conversation(), no_chat, NO_VOICE, no_inbox()
    )

    @dispatcher.callback_query()
    async def on_click(query: Any) -> None:
        clicks.append(query.data)

    message = _message("x", user_id=user_id).message
    assert message is not None
    update = Update.model_validate(
        {
            "update_id": 2,
            "callback_query": {
                "id": "1",
                "from": _user(user_id),
                "chat_instance": "1",
                "data": "ok",
                "message": message.model_dump(by_alias=True, exclude_none=True),
            },
        }
    )
    session = FakeSession()
    asyncio.run(dispatcher.feed_update(Bot(TOKEN, session=session), update))
    return session, clicks


def test_filter_covers_buttons() -> None:
    assert _click(STRANGER)[1] == []
    assert _click(OWNER)[1] == ["ok"]


# --- polling i logi ---


def test_polling_answers_and_keeps_token_and_content_out_of_logs(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    dispatcher: Dispatcher = telegram.build_dispatcher(
        OWNER, telegram.Conversation(), no_chat, NO_VOICE, no_inbox()
    )
    batches = iter([[_message("/start"), _message("/start", user_id=STRANGER)]])

    def respond(method: TelegramMethod[Any]) -> Any:
        if isinstance(method, GetMe):
            return User(id=1, is_bot=True, first_name="Jarvis", username="jarvis_bot")
        if isinstance(method, GetUpdates):
            batch = next(batches, None)
            if batch is not None:
                return batch
            asyncio.get_running_loop().create_task(dispatcher.stop_polling())
            raise ClientDecodeError("błąd", ValueError(TOKEN), f"{TOKEN} {SECRET_TEXT}")
        return True

    session = FakeSession(respond)
    log_file = setup_logging(tmp_path, "DEBUG", file_name=TELEGRAM_LOG_FILE_NAME)
    telegram.redirect_library_logs()
    asyncio.run(telegram.poll(Bot(TOKEN, session=session), dispatcher, no_watch))

    assert isinstance(session.calls[0], DeleteWebhook)
    assert session.sent == [(OWNER, telegram.START_TEXT)]
    assert session.closed
    log = log_file.read_text(encoding="utf-8")
    assert "obcego użytkownika" in log
    assert "ClientDecodeError" in log
    captured = capfd.readouterr()
    for output in (log, captured.out, captured.err):
        assert TOKEN not in output
        assert SECRET_TEXT not in output


def test_failed_reply_is_logged_without_details(tmp_path: Path) -> None:
    def respond(method: TelegramMethod[Any]) -> Any:
        raise TelegramNetworkError(method, f"{TOKEN} {SECRET_TEXT}")

    log_file = setup_logging(tmp_path)
    telegram.redirect_library_logs()
    dispatcher = telegram.build_dispatcher(
        OWNER, telegram.Conversation(), no_chat, NO_VOICE, no_inbox()
    )
    bot = Bot(TOKEN, session=FakeSession(respond))
    asyncio.run(dispatcher._process_update(bot, _message("/start")))
    log = log_file.read_text(encoding="utf-8")
    assert "TelegramNetworkError" in log
    assert TOKEN not in log
    assert SECRET_TEXT not in log


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (TelegramUnauthorizedError, telegram.BAD_TOKEN_TEXT),
        (TelegramNetworkError, telegram.NO_CONNECTION_TEXT),
        (TelegramServerError, "TelegramServerError"),
    ],
)
def test_start_errors_are_readable_and_hide_token(error: type[Exception], text: str) -> None:
    def respond(method: TelegramMethod[Any]) -> Any:
        raise error(method, TOKEN)

    session = FakeSession(respond)
    with pytest.raises(telegram.TelegramBotError) as raised:
        telegram.run_bot(
            TOKEN,
            OWNER,
            no_chat,
            SessionIdle(),
            NO_VOICE,
            no_inbox(),
            no_notifier(),
            SecretFilter(),
            session,
        )
    assert text in str(raised.value)
    assert TOKEN not in str(raised.value)
    assert session.closed


def test_malformed_token_is_not_revealed() -> None:
    with pytest.raises(telegram.TelegramBotError) as raised:
        telegram.run_bot(
            "zly-token",
            OWNER,
            no_chat,
            SessionIdle(),
            NO_VOICE,
            no_inbox(),
            no_notifier(),
            SecretFilter(),
            FakeSession(),
        )
    assert str(raised.value) == telegram.BAD_TOKEN_TEXT


# --- komenda `jarvis telegram` ---


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., list[Any]]:
    """Podmień usługę, konfigurację i start bota; zwraca listę wywołań `run_bot`."""

    def _install(
        token: str | None = TOKEN,
        user_id: int | None = OWNER,
        service_up: bool = True,
        error: BaseException | None = None,
    ) -> list[Any]:
        def handler(request: httpx.Request) -> httpx.Response:
            if not service_up:
                raise httpx.ConnectError("brak")
            return httpx.Response(200, json={"status": "ok"})

        started: list[Any] = []

        def run_bot(*args: Any) -> None:
            started.append(args)
            if error is not None:
                raise error

        settings = SimpleNamespace(
            telegram_bot_token=token,
            telegram_allowed_user_id=user_id,
            log_dir=tmp_path,
            log_level="INFO",
            session_idle_min=30,
            private_dir=tmp_path,
            stt_model="small",
            stt_device="cpu",
            stt_compute_type=None,
            tts_voice=REFERENCE_VOICE.stem,
            telegram_voice_reply=False,
            secret_values=frozenset({TOKEN}),
        )
        client = JarvisClient("http://127.0.0.1:8765", "t", httpx.MockTransport(handler))
        monkeypatch.setattr(cli, "make_client", lambda: client)
        monkeypatch.setattr(cli, "load_settings", lambda: settings)
        monkeypatch.setattr(telegram, "run_bot", run_bot)
        return started

    return _install


def test_command_starts_bot(install, tmp_path: Path) -> None:
    started = install()
    result = CliRunner().invoke(cli.app, ["telegram"])
    assert result.exit_code == 0, result.output
    [(token, user_id, chat, idle, voice, inbox, notifier, secrets)] = started
    assert (token, user_id) == (TOKEN, OWNER)
    assert chat.__func__ is JarvisClient.chat
    assert chat.__self__.source == "telegram"
    assert isinstance(idle, SessionIdle)
    assert voice.synthesize is None
    assert isinstance(inbox, InboxPanel)
    assert isinstance(notifier, RunNotifier)
    assert secrets.clean(f"a {TOKEN} b") == f"a {HIDDEN} b"
    assert (tmp_path / TELEGRAM_LOG_FILE_NAME).exists()
    assert TOKEN not in result.output


@pytest.mark.parametrize("missing", [{"token": None}, {"user_id": None}])
def test_command_requires_configuration(install, missing: dict[str, None]) -> None:
    started = install(**missing)
    result = CliRunner().invoke(cli.app, ["telegram"])
    assert result.exit_code == 1
    assert cli.MISSING_TELEGRAM_TEXT in result.output
    assert started == []


def test_command_warns_when_service_is_down(install) -> None:
    started = install(service_up=False)
    result = CliRunner().invoke(cli.app, ["telegram"])
    assert result.exit_code == 0, result.output
    assert SERVICE_DOWN_TEXT in result.stderr
    assert len(started) == 1


def test_command_reports_bot_error(install) -> None:
    install(error=telegram.TelegramBotError(telegram.BAD_TOKEN_TEXT))
    result = CliRunner().invoke(cli.app, ["telegram"])
    assert result.exit_code == 1
    assert telegram.BAD_TOKEN_TEXT in result.stderr


def test_command_ctrl_c_exits_cleanly(install) -> None:
    install(error=KeyboardInterrupt())
    result = CliRunner().invoke(cli.app, ["telegram"])
    assert result.exit_code == 0, result.output
