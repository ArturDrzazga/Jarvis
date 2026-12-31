"""Bot Telegram (`jarvis telegram`): rozmowa, Inbox i powiadomienia, tylko dla właściciela."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from aiogram import Bot, Dispatcher, F
from aiogram.client.session.base import BaseSession
from aiogram.enums import ChatAction, ChatType
from aiogram.exceptions import AiogramError, TelegramNetworkError, TelegramUnauthorizedError
from aiogram.filters import Command, CommandStart
from aiogram.types import BufferedInputFile, CallbackQuery, Message, TelegramObject
from aiogram.utils.token import TokenValidationError
from aiohttp import ClientError as HttpError

from jarvis.client import ClientError
from jarvis.secret_filter import SecretFilter
from jarvis.session import SessionIdle
from jarvis.telegram_base import in_thread, split_message
from jarvis.telegram_events import RunNotifier
from jarvis.telegram_guard import OutgoingGuard
from jarvis.telegram_inbox import InboxAction, InboxPanel
from jarvis.voice.stt import SttError
from jarvis.voice.tts import NoSpeechError, TtsError

START_TEXT = "Cześć, tu Jarvis. Lista komend: /pomoc"
HELP_TEXT = (
    "/start – powitanie\n"
    "/pomoc – ta lista\n"
    "/nowa – nowa rozmowa\n"
    "/inbox – propozycje czekające na decyzję"
)
NEW_CONVERSATION_TEXT = "Zaczynamy nową rozmowę."
UNKNOWN_COMMAND_TEXT = "Nie znam tej komendy. Lista komend: /pomoc"
EMPTY_REPLY_TEXT = "Jarvis nie podał odpowiedzi. Spróbuj ponownie."
NOTHING_HEARD_TEXT = "Nic nie usłyszałem w tej głosówce. Spróbuj jeszcze raz."
VOICE_TOO_LONG_TEXT = "Głosówka jest za długa. Limit to {minutes} minut."
DOWNLOAD_FAILED_TEXT = "Nie udało się pobrać głosówki. Spróbuj ponownie."

MAX_VOICE_S = 600  # dłuższe nagranie na długo zajęłoby procesor
TYPING_INTERVAL_S = 4.0  # „pisze…” znika samo po 5 s

BAD_TOKEN_TEXT = "Telegram odrzucił token. Sprawdź TELEGRAM_BOT_TOKEN w pliku .env."
NO_CONNECTION_TEXT = "Brak połączenia z Telegramem. Sprawdź internet i spróbuj ponownie."
API_ERROR_TEXT = "Błąd Telegrama ({name}). Spróbuj ponownie."

logger = logging.getLogger(__name__)

# `JarvisClient.chat`: wiadomość, id sesji i opcjonalnie `mode` (głosówki: `voice`)
type ChatCall = Callable[..., dict[str, Any]]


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
        reply = await in_thread(lambda: chat(text, session_id))
        if self._resets == resets:
            self.session_id = reply.get("session_id") or session_id
            self.idle.touch()
        return reply["text"]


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
    message: Message, text: str, conversation: Conversation, chat: ChatCall, secrets: SecretFilter
) -> str | None:
    """Wyślij odpowiedź usługi bez sekretów i ją zwróć; błąd to krótki komunikat i `None`."""
    try:
        async with _typing(message):
            reply = secrets.clean(await conversation.ask(chat, text))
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
            text = (await in_thread(lambda: voice.transcribe(data))).strip()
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
            data = await in_thread(lambda: synthesize(text))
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
    allowed_user_id: int,
    conversation: Conversation,
    chat: ChatCall,
    voice: VoiceMessages,
    inbox: InboxPanel,
    secrets: SecretFilter | None = None,
) -> Dispatcher:
    """Komendy, rozmowa i przyciski; filtr przepuszcza tylko właściciela w czacie prywatnym.

    `secrets` czyści odpowiedzi Jarvisa; bez niego działają same wzorce sekretów.
    """
    secrets = secrets or SecretFilter()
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

    @dispatcher.message(Command("inbox"))
    async def show_inbox(message: Message) -> None:
        await inbox.show_pending(message)

    # Bez `conversation.lock`: przyciski działają też, gdy Jarvis pisze odpowiedź.
    @dispatcher.callback_query(InboxAction.filter())
    async def decide(query: CallbackQuery, callback_data: InboxAction) -> None:
        await inbox.decide(query, callback_data)

    @dispatcher.message(F.text.startswith("/"))
    async def unknown_command(message: Message) -> None:
        await message.answer(UNKNOWN_COMMAND_TEXT)

    @dispatcher.message(F.text)
    async def talk(message: Message) -> None:
        async with conversation.lock:
            await _answer(message, message.text or "", conversation, chat, secrets)

    @dispatcher.message(F.voice)
    async def talk_by_voice(message: Message) -> None:
        async with conversation.lock:
            text = await _hear(message, voice)
            if not text:
                return
            voice_chat = partial(chat, mode="voice")
            reply = await _answer(message, text, conversation, voice_chat, secrets)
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


async def poll(
    bot: Bot, dispatcher: Dispatcher, watch: Callable[[], Coroutine[Any, Any, None]]
) -> None:
    """Odbieraj wiadomości przez long polling aż do zatrzymania; na końcu zamknij sesję bota.

    `watch` działa w tle przez cały ten czas (wysyłanie propozycji i wyników zadań).
    """
    async with bot:
        await bot.delete_webhook()  # z ustawionym webhookiem getUpdates nie działa
        watcher = asyncio.create_task(watch())
        try:
            await dispatcher.start_polling(bot, close_bot_session=False)
        finally:
            watcher.cancel()


def run_bot(
    token: str,
    allowed_user_id: int,
    chat: ChatCall,
    idle: SessionIdle,
    voice: VoiceMessages,
    inbox: InboxPanel,
    notifier: RunNotifier,
    secrets: SecretFilter,
    session: BaseSession | None = None,
) -> None:
    """Uruchom bota do Ctrl+C. `session` podmienia połączenie z Telegramem w testach.

    `chat` wysyła wiadomość do usługi Jarvisa, `idle` wygasza rozmowę po przerwie,
    `voice` zamienia głosówki na tekst i odwrotnie, `inbox` obsługuje propozycje,
    a `notifier` wysyła wyniki zadań. Wszystko, co bot wysyła, przechodzi przez `OutgoingGuard`
    z filtrem `secrets`.

    Błędy startu zamienia na `TelegramBotError`; ich oryginalna treść jest pomijana.
    """
    redirect_library_logs()
    try:
        bot = Bot(token, session=session)
        bot.session.middleware(OutgoingGuard(secrets))
        dispatcher = build_dispatcher(
            allowed_user_id, Conversation(idle=idle), chat, voice, inbox, secrets
        )

        async def watch() -> None:
            await asyncio.gather(
                inbox.watch(bot, allowed_user_id), notifier.watch(bot, allowed_user_id)
            )

        asyncio.run(poll(bot, dispatcher, watch))
    except (TokenValidationError, TelegramUnauthorizedError):
        raise TelegramBotError(BAD_TOKEN_TEXT) from None
    except TelegramNetworkError:
        raise TelegramBotError(NO_CONNECTION_TEXT) from None
    except AiogramError as exc:
        raise TelegramBotError(API_ERROR_TEXT.format(name=type(exc).__name__)) from None
