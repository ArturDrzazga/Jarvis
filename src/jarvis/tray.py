"""Ikona w zasobniku dla `jarvis app`: menu i chowanie okna zamiast zamykania."""

from __future__ import annotations

import threading
from typing import Any

import pystray
from PIL import Image, ImageDraw

ICON_SIZE = 64
ICON_SCALE = ICON_SIZE / 32  # `icon.svg` ma siatkę 32 × 32
ICON_BACKGROUND = "#1d3640"
ICON_COLOR = "#d8b26a"
STOP_TIMEOUT_S = 5.0
# `typeof`: strona mogła się nie wczytać. `run_js`, nie `evaluate_js`, bo tamto używa `eval`,
# którego zabrania Content-Security-Policy strony.
OPEN_VIEW_JS = 'typeof openFromTray === "function" && openFromTray("{view}")'
NEW_CHAT_JS = 'typeof openFromTray === "function" && openFromTray("chat", true)'


def draw_icon() -> Image.Image:
    """Znak z `webapp/static/icon.svg` jako obraz (zasobnik nie przyjmuje SVG)."""
    image = Image.new("RGBA", (ICON_SIZE, ICON_SIZE))
    draw = ImageDraw.Draw(image)

    def scaled(*values: float) -> tuple[float, ...]:
        return tuple(value * ICON_SCALE for value in values)

    draw.rounded_rectangle(scaled(0, 0, 31.5, 31.5), radius=7 * ICON_SCALE, fill=ICON_BACKGROUND)
    draw.line(scaled(19, 7, 19, 19.5), fill=ICON_COLOR, width=round(3.5 * ICON_SCALE))
    draw.arc(
        scaled(7.25, 12.75, 20.75, 26.25), 0, 156, fill=ICON_COLOR, width=round(3.5 * ICON_SCALE)
    )
    return image


class Tray:
    """Ikona sterująca oknem pywebview; działa we własnym wątku, bo główny zajmuje okno."""

    def __init__(self, window: Any) -> None:
        self._window = window
        self._quitting = False
        self._icon = pystray.Icon("jarvis", draw_icon(), "Jarvis", self._menu())
        # Wątek daemon: awaria ikony nie może zatrzymać zamykania aplikacji.
        self._thread = threading.Thread(target=self._icon.run, name="jarvis-tray", daemon=True)

    def _menu(self) -> pystray.Menu:
        return pystray.Menu(
            pystray.MenuItem("Otwórz", self.open, default=True),  # także kliknięcie ikony
            pystray.MenuItem("Nowa rozmowa", self.new_chat),
            pystray.MenuItem("Status", self.status),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Zakończ", self.quit),
        )

    def start(self) -> None:
        """Pokaż ikonę i przejmij zamykanie okna; wywołaj przed `webview.start`."""
        self._window.events.before_show += self._watch_closing
        self._thread.start()

    def stop(self) -> None:
        """Usuń ikonę i poczekaj na to, żeby nie została w zasobniku po procesie."""
        self._icon.stop()
        self._thread.join(STOP_TIMEOUT_S)

    def open(self) -> None:
        """Pokaż okno, także zminimalizowane."""
        self._window.show()
        if str(self._window.native.WindowState) == "Minimized":
            self._window.restore()

    def new_chat(self) -> None:
        """Pokaż okno z nową rozmową."""
        self.open()
        self._run_js(NEW_CHAT_JS)

    def status(self) -> None:
        """Pokaż okno z widokiem statusu."""
        self.open()
        self._run_js(OPEN_VIEW_JS.format(view="status"))

    def _run_js(self, script: str) -> None:
        """Wykonaj skrypt poza wątkiem ikony: `run_js` czeka na stronę bez limitu czasu.

        Gdyby strona zawisła, w wątku ikony zablokowałby całe menu, także „Zakończ”.
        """
        threading.Thread(target=self._window.run_js, args=(script,), daemon=True).start()

    def quit(self) -> None:
        """Zamknij aplikację; flaga musi być pierwsza, bo `destroy` też pyta o zamknięcie."""
        self._quitting = True
        self._icon.stop()
        self._window.destroy()

    def _watch_closing(self) -> None:
        """Podepnij zdarzenie WinForms: `closing` z pywebview nie podaje powodu zamykania."""
        self._window.native.FormClosing += self._on_closing

    def _on_closing(self, _sender: Any, args: Any) -> None:
        """Schowaj okno zamknięte przez użytkownika.

        Wylogowania z Windows i Ctrl+C nie wolno wstrzymywać, a bez widocznej ikony
        schowanego okna nie dałoby się już otworzyć.
        """
        by_user = str(args.CloseReason) == "UserClosing"
        if by_user and not self._quitting and self._icon.visible:
            args.Cancel = True
            self._window.hide()
