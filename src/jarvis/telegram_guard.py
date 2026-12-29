"""Ostatnia kontrola przed wysłaniem do Telegrama: filtr sekretów i limit wiadomości."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import Bot
from aiogram.client.session.middlewares.base import (
    BaseRequestMiddleware,
    NextRequestMiddlewareType,
)
from aiogram.methods import SendMessage, SendVoice, TelegramMethod

from jarvis.secret_filter import SecretFilter

MESSAGES_PER_MINUTE = 20
WINDOW_S = 60.0
TEXT_FIELDS = ("text", "caption")

logger = logging.getLogger(__name__)


class RateLimiter:
    """Najwyżej `limit` wysłań w każdych `WINDOW_S` sekundach; kolejne czekają w kolejce."""

    def __init__(
        self,
        limit: int = MESSAGES_PER_MINUTE,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._limit = limit
        self._clock = clock
        self._sleep = sleep
        self._sent: deque[float] = deque()
        self._lock = asyncio.Lock()  # zachowuje kolejność czekających wiadomości

    async def wait(self) -> None:
        """Poczekaj na wolne miejsce w limicie i je zajmij."""
        async with self._lock:
            if len(self._sent) >= self._limit:
                delay = self._sent[0] + WINDOW_S - self._clock()
                if delay > 0:
                    logger.warning("Limit wiadomości na minutę: czekam %.0f s", delay)
                    await self._sleep(delay)
                self._sent.popleft()
            self._sent.append(self._clock())


class OutgoingGuard(BaseRequestMiddleware):
    """Middleware sesji bota: obejmuje każde zapytanie, także z kodu dodanego później."""

    def __init__(self, secrets: SecretFilter, limiter: RateLimiter | None = None) -> None:
        self._secrets = secrets
        self._limiter = limiter or RateLimiter()

    async def __call__(
        self, make_request: NextRequestMiddlewareType[Any], bot: Bot, method: TelegramMethod[Any]
    ) -> Any:
        """Wyczyść teksty zapytania i, jeśli to nowa wiadomość, poczekaj na limit."""
        texts = {name: getattr(method, name, None) for name in TEXT_FIELDS}
        cleaned = {k: self._secrets.clean(v) for k, v in texts.items() if isinstance(v, str)}
        if any(cleaned[name] != texts[name] for name in cleaned):
            method = method.model_copy(update=cleaned)
        if isinstance(method, SendMessage | SendVoice):
            await self._limiter.wait()
        return await make_request(bot, method)
