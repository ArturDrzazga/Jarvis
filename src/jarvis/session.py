"""Wygasanie sesji rozmowy: po dłuższej przerwie klient zaczyna nową zamiast wznawiać starą."""

from __future__ import annotations

import time
from collections.abc import Callable

from jarvis.config import DEFAULT_SESSION_IDLE_MIN


class SessionIdle:
    """Pilnuje przerwy w jednej rozmowie; id sesji trzyma klient.

    Przed turą klient bierze id z `current`, a po odpowiedzi usługi woła `touch`.
    Zegar ścienny, a nie monotoniczny, bo uśpienie komputera też jest przerwą.
    """

    def __init__(
        self,
        idle_min: int = DEFAULT_SESSION_IDLE_MIN,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._idle_s = idle_min * 60
        self._clock = clock
        self._last: float | None = None  # czas ostatniej odpowiedzi

    def current(self, session_id: str | None) -> str | None:
        """Id sesji do wznowienia albo `None` (nowa rozmowa), gdy przerwa była za długa.

        Przed pierwszą odpowiedzią nie ma czego mierzyć, więc id podane na starcie zostaje.
        """
        if self._last is not None and self._clock() - self._last >= self._idle_s:
            return None
        return session_id

    def touch(self) -> None:
        """Zapamiętaj, że rozmowa właśnie trwa."""
        self._last = self._clock()
