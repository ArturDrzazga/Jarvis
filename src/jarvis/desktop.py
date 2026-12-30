"""Aplikacja desktopowa (`jarvis app`): okno ze stroną `/app`, ikona i usługa na ich czas."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Protocol
from urllib.parse import urlsplit

import webview
from webview.errors import WebViewException

from jarvis.client import ClientError, JarvisClient
from jarvis.tray import Tray

RENDERER = "edgechromium"  # WebView2; stary MSHTML nie obsłuży tej strony
APP_PATH = "/app/"
WINDOW_SIZE = (1100, 760)
WINDOW_MIN_SIZE = (400, 500)
BACKGROUND_COLOR = "#15282f"  # `--night` ze style.css, żeby okno nie błyskało na biało
START_TIMEOUT_S = 30.0
STOP_TIMEOUT_S = 30.0  # więcej niż SHUTDOWN_TIMEOUT_S usługi: potem przerywa ona jeszcze Fridaya
START_POLL_S = 0.05
START_FAILED_TEXT = "Nie udało się uruchomić usługi Jarvisa. Szczegóły pokaże `jarvis serve`."
NO_RENDERER_TEXT = (
    "Nie można otworzyć okna: brakuje Microsoft Edge WebView2 Runtime. Zainstaluj go "
    "ze strony Microsoftu albo otwórz {url} w przeglądarce przy działającym `jarvis serve`."
)
WINDOW_FAILED_TEXT = "Nie udało się otworzyć okna: {error}"

logger = logging.getLogger(__name__)


class DesktopError(Exception):
    """Błąd aplikacji desktopowej z komunikatem dla użytkownika (po polsku)."""


class Server(Protocol):
    """Usługa do uruchomienia w wątku; w praktyce `uvicorn.Server`."""

    started: bool
    should_exit: bool

    def run(self) -> None:
        """Działaj, dopóki `should_exit` nie jest ustawione."""


class AppBridge:
    """Jedyny obiekt Pythona widoczny dla strony; pola prywatne nie są jej udostępniane."""

    def __init__(self, base_url: str, token: str) -> None:
        self._origin = _origin(base_url)
        self._token = token
        self._window: Any = None

    def get_token(self) -> str | None:
        """Token usługi, ale tylko dla strony `/app/`: most dostaje każda strona otwarta w oknie.

        Sam adres usługi nie wystarcza, bo jej `/docs` wczytuje skrypty z obcego serwera.
        """
        url = self._window.get_current_url() if self._window is not None else None
        if self._origin is None or not url or _origin(url) != self._origin:
            return None
        if not urlsplit(url).path.startswith(APP_PATH):
            return None
        return self._token


def _origin(url: str) -> tuple[str, str, int] | None:
    """Schemat, host i port adresu HTTP; `None`, gdy to inny albo błędny adres."""
    try:
        parts = urlsplit(url)
        port = parts.port or 80  # przeglądarka pomija domyślny port
    except ValueError:
        return None
    if parts.scheme != "http" or not parts.hostname:
        return None
    return parts.scheme, parts.hostname, port


def run_app(client: JarvisClient, base_url: str, token: str) -> None:
    """Pokaż okno aplikacji i wróć po jej zakończeniu; usługa działa co najmniej tak długo."""
    with running_service(client):
        open_window(base_url, token)


@contextmanager
def running_service(
    client: JarvisClient, build_server: Callable[[], Server] | None = None
) -> Iterator[None]:
    """Zapewnij działającą usługę; na końcu zatrzymaj ją tylko wtedy, gdy ruszyła tutaj.

    Własna usługa działa w wątku tego procesu, więc nie zostaje po nim nawet po awarii.
    """
    if _service_answers(client):
        yield
        return
    server = (build_server or _build_server)()
    thread = threading.Thread(target=server.run, name="jarvis-service", daemon=True)
    thread.start()
    try:
        _wait_until_started(server, thread)
        yield
    finally:
        server.should_exit = True
        thread.join(STOP_TIMEOUT_S)
        if thread.is_alive():
            logger.warning("Usługa nie zatrzymała się w %.0f s", STOP_TIMEOUT_S)


def _build_server() -> Server:
    """Usługa taka jak w `jarvis serve`, z tymi samymi kontrolami przed startem."""
    from jarvis.api import build_server  # import tu: przy działającej usłudze silnik jest zbędny

    return build_server()


def _service_answers(client: JarvisClient) -> bool:
    """Czy usługa Jarvisa już działa; obcy program na porcie wykryje dopiero start własnej."""
    try:
        return client.health() == {"status": "ok"}
    except (ClientError, ValueError):  # ValueError: odpowiedź, która nie jest JSON-em
        return False


def _wait_until_started(server: Server, thread: threading.Thread) -> None:
    """Czekaj, aż usługa zacznie przyjmować połączenia."""
    deadline = time.monotonic() + START_TIMEOUT_S
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise DesktopError(START_FAILED_TEXT)
        time.sleep(START_POLL_S)


def open_window(base_url: str, token: str) -> None:
    """Otwórz okno i ikonę w zasobniku; czekaj na „Zakończ” (tylko w głównym wątku)."""
    url = f"{base_url}{APP_PATH}"
    bridge = AppBridge(base_url, token)
    window = webview.create_window(
        "Jarvis",
        url,
        js_api=bridge,
        width=WINDOW_SIZE[0],
        height=WINDOW_SIZE[1],
        min_size=WINDOW_MIN_SIZE,
        background_color=BACKGROUND_COLOR,
        text_select=True,
    )
    bridge._window = window
    renderers: list[str] = []

    def check_renderer(renderer: str) -> bool:
        """`False` przerywa start okna; bez WebView2 pywebview wybrałby po cichu MSHTML."""
        renderers.append(renderer)
        return renderer == RENDERER

    window.events.initialized += check_renderer
    tray = Tray(window)
    tray.start()
    try:
        webview.start(gui=RENDERER)
    except WebViewException as exc:
        raise DesktopError(WINDOW_FAILED_TEXT.format(error=exc)) from None
    finally:
        tray.stop()
    if renderers != [RENDERER]:
        raise DesktopError(NO_RENDERER_TEXT.format(url=url))
