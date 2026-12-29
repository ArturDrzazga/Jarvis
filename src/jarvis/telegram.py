"""Bot Telegram (`jarvis telegram`): long polling, komendy i dostęp tylko dla właściciela."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.enums import ChatType
from aiogram.exceptions import AiogramError, TelegramNetworkError, TelegramUnauthorizedError
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, TelegramObject
from aiogram.utils.token import TokenValidationError

START_TEXT = "Cześć, tu Jarvis. Lista komend: /pomoc"
HELP_TEXT = "/start – powitanie\n/pomoc – ta lista\n/nowa – nowa rozmowa"
NEW_CONVERSATION_TEXT = "Zaczynamy nową rozmowę."

BAD_TOKEN_TEXT = "Telegram odrzucił token. Sprawdź TELEGRAM_BOT_TOKEN w pliku .env."
NO_CONNECTION_TEXT = "Brak połączenia z Telegramem. Sprawdź internet i spróbuj ponownie."
API_ERROR_TEXT = "Błąd Telegrama ({name}). Spróbuj ponownie."

logger = logging.getLogger(__name__)


class TelegramBotError(Exception):
    """Błąd bota z komunikatem dla użytkownika (po polsku), zawsze bez tokenu."""


@dataclass
class Conversation:
    """Stan jedynej rozmowy bota: id sesji Jarvisa albo `None` przed pierwszą wiadomością."""

    session_id: str | None = None

    def reset(self) -> None:
        """Zapomnij sesję; następna wiadomość zacznie nową rozmowę."""
        self.session_id = None


class LibraryLogHandler(logging.Handler):
    """Przepisuje błędy `aiogram` do logu Jarvisa jako same nazwy wyjątków.

    Oryginalne wpisy mogą zawierać surową odpowiedź Telegrama, czyli treść wiadomości.
    """

    def __init__(self) -> None:
        super().__init__(logging.ERROR)

    def emit(self, record: logging.LogRecord) -> None:
        """Zapisz źródło i nazwę wyjątku, bez treści wpisu i śladu stosu."""
        args = record.args if isinstance(record.args, tuple) else ()
        names = [type(arg).__name__ for arg in args if isinstance(arg, BaseException)]
        logger.error("Błąd %s: %s", record.name, ", ".join(names) or "bez szczegółów")


def redirect_library_logs() -> None:
    """Skieruj logi `aiogram` wyłącznie przez `LibraryLogHandler` (także z dala od konsoli)."""
    library = logging.getLogger("aiogram")
    library.handlers = [LibraryLogHandler()]
    library.propagate = False


def build_dispatcher(allowed_user_id: int, conversation: Conversation) -> Dispatcher:
    """Komendy bota za filtrem, który przepuszcza tylko właściciela w czacie prywatnym."""
    dispatcher = Dispatcher()
    dispatcher.update.outer_middleware(_owner_only(allowed_user_id))

    @dispatcher.message(CommandStart())
    async def start(message: Message) -> None:
        await message.answer(START_TEXT)

    @dispatcher.message(Command("pomoc"))
    async def show_help(message: Message) -> None:
        await message.answer(HELP_TEXT)

    @dispatcher.message(Command("nowa"))
    async def new_conversation(message: Message) -> None:
        conversation.reset()
        await message.answer(NEW_CONVERSATION_TEXT)

    return dispatcher


type _Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]


def _owner_only(
    allowed_user_id: int,
) -> Callable[[_Handler, TelegramObject, dict[str, Any]], Awaitable[Any]]:
    """Middleware dla wszystkich typów aktualizacji; w logu nie ma treści wiadomości."""

    async def middleware(handler: _Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        if user is None or user.id != allowed_user_id:
            logger.warning(
                "Zignorowano aktualizację od obcego użytkownika (id: %s)",
                user.id if user is not None else "brak",
            )
            return None
        if chat is None or chat.type != ChatType.PRIVATE:
            logger.warning("Zignorowano aktualizację właściciela spoza czatu prywatnego")
            return None
        return await handler(event, data)

    return middleware


async def poll(bot: Bot, dispatcher: Dispatcher) -> None:
    """Odbieraj wiadomości przez long polling aż do zatrzymania; na końcu zamknij sesję bota."""
    async with bot:
        await bot.delete_webhook()  # z ustawionym webhookiem getUpdates nie działa
        await dispatcher.start_polling(bot, close_bot_session=False)


def run_bot(token: str, allowed_user_id: int, session: BaseSession | None = None) -> None:
    """Uruchom bota do Ctrl+C. `session` podmienia połączenie z Telegramem w testach.

    Błędy startu zamienia na `TelegramBotError`; ich oryginalna treść jest pomijana.
    """
    redirect_library_logs()
    try:
        bot = Bot(token, session=session)
        asyncio.run(poll(bot, build_dispatcher(allowed_user_id, Conversation())))
    except (TokenValidationError, TelegramUnauthorizedError):
        raise TelegramBotError(BAD_TOKEN_TEXT) from None
    except TelegramNetworkError:
        raise TelegramBotError(NO_CONNECTION_TEXT) from None
    except AiogramError as exc:
        raise TelegramBotError(API_ERROR_TEXT.format(name=type(exc).__name__)) from None
