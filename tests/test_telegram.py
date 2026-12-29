"""Testy bota Telegram z atrapą API (`FakeSession`), bez sieci i bez prawdziwego tokenu."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import (
    ClientDecodeError,
    TelegramNetworkError,
    TelegramServerError,
    TelegramUnauthorizedError,
)
from aiogram.methods import DeleteWebhook, GetMe, GetUpdates, SendMessage, TelegramMethod
from aiogram.types import Update, User
from typer.testing import CliRunner

from jarvis import cli, telegram
from jarvis.client import SERVICE_DOWN_TEXT, JarvisClient
from jarvis.log import LOGGER_NAME, TELEGRAM_LOG_FILE_NAME, close_logging, setup_logging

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
        self._respond = respond

    async def close(self) -> None:
        self.closed = True

    async def make_request(
        self, bot: Bot, method: TelegramMethod[Any], timeout: int | None = None
    ) -> Any:
        self.calls.append(method)
        return self._respond(method)

    async def stream_content(self, *args: Any, **kwargs: Any) -> AsyncGenerator[bytes, None]:
        yield b""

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


def _feed(update: Update, conversation: telegram.Conversation | None = None) -> FakeSession:
    """Przepuść aktualizację przez cały tor bota i zwróć atrapę z wywołaniami."""
    session = FakeSession()
    dispatcher = telegram.build_dispatcher(OWNER, conversation or telegram.Conversation())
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
    for command in ("/start", "/pomoc", "/nowa"):
        assert command in telegram.HELP_TEXT


def test_new_conversation_forgets_session() -> None:
    conversation = telegram.Conversation(session_id="s-1")
    _feed(_message("/nowa"), conversation)
    assert conversation.session_id is None


def test_other_commands_keep_session() -> None:
    conversation = telegram.Conversation(session_id="s-1")
    _feed(_message("/pomoc"), conversation)
    assert conversation.session_id == "s-1"


# --- tylko właściciel ---


@pytest.mark.parametrize("command", ["/start", "/pomoc", "/nowa"])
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
    dispatcher = telegram.build_dispatcher(OWNER, telegram.Conversation())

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
    dispatcher: Dispatcher = telegram.build_dispatcher(OWNER, telegram.Conversation())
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
    asyncio.run(telegram.poll(Bot(TOKEN, session=session), dispatcher))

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
    dispatcher = telegram.build_dispatcher(OWNER, telegram.Conversation())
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
        telegram.run_bot(TOKEN, OWNER, session)
    assert text in str(raised.value)
    assert TOKEN not in str(raised.value)
    assert session.closed


def test_malformed_token_is_not_revealed() -> None:
    with pytest.raises(telegram.TelegramBotError) as raised:
        telegram.run_bot("zly-token", OWNER, FakeSession())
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
    assert started == [(TOKEN, OWNER)]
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
