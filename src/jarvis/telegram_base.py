"""Wspólne funkcje bota Telegram: wywołania w wątku i podział długich tekstów."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from contextlib import suppress

MESSAGE_LIMIT = 4096  # limit Telegrama, liczony ostrożnie w jednostkach UTF-16


async def in_thread[T](call: Callable[[], T]) -> T:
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
