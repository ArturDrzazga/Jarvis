"""Bot Telegram (`jarvis telegram`): komendy, rozmowa i głosówki, tylko dla właściciela."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import Any

from aiogram import Bot, Dispatcher, F
from aiogram.client.session.base import BaseSession
from aiogram.enums import ChatAction, ChatType
from aiogram.exceptions import AiogramError, TelegramNetworkError, TelegramUnauthorizedError
from aiogram.filters import Command, CommandStart
from aiogram.types import BufferedInputFile, Message, TelegramObject
from aiogram.utils.token import TokenValidationError
from aiohttp import ClientError as HttpError

from jarvis.client import ClientError
from jarvis.session import SessionIdle
from jarvis.voice.stt import SttError
from jarvis.voice.tts import NoSpeechError, TtsError

START_TEXT = "Cześć, tu Jarvis. Lista komend: /pomoc"
HELP_TEXT = "/start – powitanie\n/pomoc – ta lista\n/nowa – nowa rozmowa"
NEW_CONVERSATION_TEXT = "Zaczynamy nową rozmowę."
UNKNOWN_COMMAND_TEXT = "Nie znam tej komendy. Lista komend: /pomoc"
EMPTY_REPLY_TEXT = "Jarvis nie podał odpowiedzi. Spróbuj ponownie."
NOTHING_HEARD_TEXT = "Nic nie usłyszałem w tej głosówce. Spróbuj jeszcze raz."
VOICE_TOO_LONG_TEXT = "Głosówka jest za długa. Limit to {minutes} minut."
DOWNLOAD_FAILED_TEXT = "Nie udało się pobrać głosówki. Spróbuj ponownie."

MAX_VOICE_S = 600  # dłuższe nagranie na długo zajęłoby procesor
MESSAGE_LIMIT = 4096  # limit Telegrama, liczony ostrożnie w jednostkach UTF-16
TYPING_INTERVAL_S = 4.0  # „pisze…” znika samo po 5 s

BAD_TOKEN_TEXT = "Telegram odrzucił token. Sprawdź TELEGRAM_BOT_TOKEN w pliku .env."
NO_CONNECTION_TEXT = "Brak połączenia z Telegramem. Sprawdź internet i spróbuj ponownie."
API_ERROR_TEXT = "Błąd Telegrama ({name}). Spróbuj ponownie."

logger = logging.getLogger(__name__)

type ChatCall = Callable[[str, str | None], dict[str, Any]]  # `JarvisClient.chat`


@dataclass(frozen=True)
class VoiceMessages:
    """Obsługa głosówek: OGG → tekst oraz tekst → OGG (`None`, gdy odpowiada sam tekst)."""

    transcribe: Callable[[bytes], str]
    synthesize: Callable[[str], bytes] | None = None


class TelegramBotError(Exception):
    """Błąd bota z komunikatem dla użytkownika (po polsku), zawsze bez tokenu."""


@dataclass
class Conversation:
    """Stan jedynej rozmowy bota: id sesji Jarvisa albo `None` przed pierwszą wiadomością.

    `lock` ustawia wiadomości w kolejce, bo aiogram obsługuje każdą w osobnym zadaniu.
    """

    session_id: str | None = None
    idle: SessionIdle = field(default_factory=SessionIdle)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _resets: int = 0

    def reset(self) -> None:
        """Zapomnij sesję; następna wiadomość zacznie nową rozmowę."""
        self.session_id = None
        self._resets += 1

    async def ask(self, chat: ChatCall, text: str) -> str:
        """Jedna tura rozmowy: wyślij tekst do usługi i zapamiętaj sesję.

        Po `reset` w trakcie tury jej spóźniona odpowiedź nie przywraca starej sesji.
        """
        resets = self._resets
        session_id = self.idle.current(self.session_id)
        reply = await _in_thread(lambda: chat(text, session_id))
        if self._resets == resets:
            self.session_id = reply.get("session_id") or session_id
            self.idle.touch()
        return reply["text"]


async def _in_thread[T](call: Callable[[], T]) -> T:
    """Wykonaj blokujące wywołanie w wątku, który nie wstrzymuje zamknięcia programu.

    `asyncio.to_thread` czekałoby po Ctrl+C na odpowiedź modelu, nawet kilka minut.
    """
    loop = asyncio.get_running_loop()
    future: asyncio.Future[T] = loop.create_future()

    def finish(result: T | None, error: Exception | None) -> None:
        if future.done():  # anulowane w trakcie wywołania
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)  # type: ignore[arg-type]

    def work() -> None:
        result, error = None, None
        try:
            result = call()
        except Exception as exc:  # przekazywany do czekającego zadania
            error = exc
        with suppress(RuntimeError):  # pętla już zamknięta: nikt nie czeka na wynik
            loop.call_soon_threadsafe(finish, result, error)

    threading.Thread(target=work, daemon=True).start()
    return await future


def split_message(text: str, limit: int = MESSAGE_LIMIT) -> list[str]:
    """Podziel tekst na wiadomości: na granicy akapitu, linii, słowa, a na końcu twardo.

    Pusty tekst daje pustą listę, bo Telegram nie przyjmuje pustych wiadomości.
    """
    parts: list[str] = []
    rest = text.strip()
    while rest:
        fits = _fitting_length(rest, limit)
        cut, separator = fits, ""
        if fits < len(rest):
            cut, separator = _cut_point(rest, fits)
        part = rest[:cut].rstrip()
        if part:
            parts.append(part)
        rest = rest[cut:]
        if separator:
            rest = rest.lstrip(separator)
    return parts


def _fitting_length(text: str, limit: int) -> int:
    """Ile początkowych znaków mieści się w `limit` jednostkach UTF-16 (emoji zajmuje dwie)."""
    used = 0
    for index, char in enumerate(text):
        used += 2 if ord(char) > 0xFFFF else 1
        if used > limit:
            return index
    return len(text)


def _cut_point(text: str, fits: int) -> tuple[int, str]:
    """Miejsce podziału w pierwszych `fits` znakach i separator, który tam stoi."""
    for separator in ("\n\n", "\n", " "):
        position = text.rfind(separator, 0, fits + len(separator))
        if position > 0:
            return position, separator
    return fits, ""


async def _keep_typing(message: Message) -> None:
    """Pokazuj „pisze…” aż do anulowania; błąd wskaźnika nie przerywa rozmowy."""
    while True:
        try:
            await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
        except AiogramError as exc:
            logger.warning("Nie udało się pokazać „pisze…”: %s", type(exc).__name__)
        await asyncio.sleep(TYPING_INTERVAL_S)


@asynccontextmanager
async def _typing(message: Message) -> AsyncIterator[None]:
    """W trakcie bloku pokazuj „pisze…”."""
    typing = asyncio.create_task(_keep_typing(message))
    try:
        yield
    finally:
        typing.cancel()


async def _answer(
    message: Message, text: str, conversation: Conversation, chat: ChatCall
) -> str | None:
    """Wyślij odpowiedź usługi i ją zwróć; błąd to krótki komunikat i `None`."""
    try:
        async with _typing(message):
            reply = await conversation.ask(chat, text)
    except ClientError as exc:
        logger.warning("Rozmowa nie powiodła się: %s", type(exc).__name__)
        await message.answer(str(exc))
        return None
    for part in split_message(reply) or [EMPTY_REPLY_TEXT]:
        await message.answer(part)
    return reply


async def _hear(message: Message, voice: VoiceMessages) -> str | None:
    """Tekst głosówki; gdy się nie uda, wyślij krótki komunikat i zwróć `None`."""
    if message.voice.duration > MAX_VOICE_S:
        await message.answer(VOICE_TOO_LONG_TEXT.format(minutes=MAX_VOICE_S // 60))
        return None
    try:
        async with _typing(message):
            data = (await message.bot.download(message.voice)).read()
            text = (await _in_thread(lambda: voice.transcribe(data))).strip()
    except (AiogramError, HttpError, TimeoutError) as exc:
        logger.warning("Nie udało się pobrać głosówki: %s", type(exc).__name__)
        await message.answer(DOWNLOAD_FAILED_TEXT)
        return None
    except SttError as exc:
        logger.warning("Nie udało się rozpoznać głosówki: %s", type(exc).__name__)
        await message.answer(str(exc))
        return None
    if not text:
        await message.answer(NOTHING_HEARD_TEXT)
    return text or None


async def _speak(message: Message, text: str, synthesize: Callable[[str], bytes]) -> None:
    """Wyślij odpowiedź także jako głosówkę; jej tekst właściciel już dostał."""
    try:
        async with _typing(message):
            data = await _in_thread(lambda: synthesize(text))
    except NoSpeechError:  # np. odpowiedź z samego kodu
        return
    except TtsError as exc:
        logger.warning("Nie udało się przygotować głosówki: %s", type(exc).__name__)
        await message.answer(str(exc))
        return
    await message.answer_voice(BufferedInputFile(data, filename="odpowiedz.ogg"))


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


def build_dispatcher(
    allowed_user_id: int, conversation: Conversation, chat: ChatCall, voice: VoiceMessages
) -> Dispatcher:
    """Komendy i rozmowa za filtrem, który przepuszcza tylko właściciela w czacie prywatnym."""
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

    @dispatcher.message(F.text.startswith("/"))
    async def unknown_command(message: Message) -> None:
        await message.answer(UNKNOWN_COMMAND_TEXT)

    @dispatcher.message(F.text)
    async def talk(message: Message) -> None:
        async with conversation.lock:
            await _answer(message, message.text or "", conversation, chat)

    @dispatcher.message(F.voice)
    async def talk_by_voice(message: Message) -> None:
        async with conversation.lock:
            text = await _hear(message, voice)
            reply = await _answer(message, text, conversation, chat) if text else None
            if reply and voice.synthesize:
                await _speak(message, reply, voice.synthesize)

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


def run_bot(
    token: str,
    allowed_user_id: int,
    chat: ChatCall,
    idle: SessionIdle,
    voice: VoiceMessages,
    session: BaseSession | None = None,
) -> None:
    """Uruchom bota do Ctrl+C. `session` podmienia połączenie z Telegramem w testach.

    `chat` wysyła wiadomość do usługi Jarvisa, `idle` wygasza rozmowę po przerwie,
    a `voice` zamienia głosówki na tekst i odwrotnie.

    Błędy startu zamienia na `TelegramBotError`; ich oryginalna treść jest pomijana.
    """
    redirect_library_logs()
    try:
        bot = Bot(token, session=session)
        dispatcher = build_dispatcher(allowed_user_id, Conversation(idle=idle), chat, voice)
        asyncio.run(poll(bot, dispatcher))
    except (TokenValidationError, TelegramUnauthorizedError):
        raise TelegramBotError(BAD_TOKEN_TEXT) from None
    except TelegramNetworkError:
        raise TelegramBotError(NO_CONNECTION_TEXT) from None
    except AiogramError as exc:
        raise TelegramBotError(API_ERROR_TEXT.format(name=type(exc).__name__)) from None
