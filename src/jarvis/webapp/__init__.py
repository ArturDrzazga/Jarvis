"""Interfejs aplikacji pod `/app`: pliki statyczne bez sekretów, serwowane bez tokenu."""

from __future__ import annotations

import mimetypes
from pathlib import Path

from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

STATIC_DIR = Path(__file__).parent / "static"

HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'; object-src 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",  # po aktualizacji strona nie miesza starych plików z nowymi
}

# Windows bierze typy z rejestru, gdzie `.js` bywa `text/plain`; z `nosniff` skrypt by nie ruszył.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")


class WebApp(StaticFiles):
    """Pliki interfejsu z nagłówkami bezpieczeństwa."""

    def __init__(self) -> None:
        super().__init__(directory=STATIC_DIR, html=True)

    async def get_response(self, path: str, scope: Scope) -> Response:
        """Odpowiedź z plikiem i nagłówkami `HEADERS`."""
        response = await super().get_response(path, scope)
        response.headers.update(HEADERS)
        return response
