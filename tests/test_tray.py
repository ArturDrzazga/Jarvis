"""Testy ikony w zasobniku: menu, chowanie okna i kończenie aplikacji (atrapy, bez ikony)."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pystray
import pytest

from jarvis import tray

APP_JS = Path(tray.__file__).parent / "webapp" / "static" / "app.js"


class FakeEvent:
    """Zdarzenie pywebview albo WinForms: `+=` dodaje handler."""

    def __init__(self) -> None:
        self.handlers: list[Any] = []

    def __iadd__(self, handler: Any) -> FakeEvent:
        self.handlers.append(handler)
        return self


class FakeIcon:
    """Ikona pystray: `run` działa do `stop`."""

    def __init__(self, name: str, image: Any, title: str, menu: pystray.Menu) -> None:
        self.menu = menu
        self.title = title
        self.visible = False
        self.running = threading.Event()
        self.stopped = threading.Event()

    def run(self) -> None:
        self.visible = True
        self.running.set()
        self.stopped.wait(5)
        self.visible = False

    def stop(self) -> None:
        self.stopped.set()


class FakeWindow:
    """Okno pywebview zapisujące wywołania; `destroy` pyta o zamknięcie jak WinForms."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.events = SimpleNamespace(before_show=FakeEvent())
        self.native = SimpleNamespace(FormClosing=FakeEvent(), WindowState="Normal")
        self.closed = False

    def show(self) -> None:
        self.calls.append("show")

    def hide(self) -> None:
        self.calls.append("hide")

    def restore(self) -> None:
        self.calls.append("restore")

    def run_js(self, script: str) -> None:
        self.calls.append(script)

    def destroy(self) -> None:
        self.calls.append("destroy")
        self.close("UserClosing")  # `Form.Close()` podaje ten sam powód co krzyżyk

    def close(self, reason: str) -> None:
        args = SimpleNamespace(CloseReason=reason, Cancel=False)
        for handler in self.native.FormClosing.handlers:
            handler(self.native, args)
        self.closed = not args.Cancel


@pytest.fixture
def window() -> FakeWindow:
    return FakeWindow()


@pytest.fixture
def icon(monkeypatch: pytest.MonkeyPatch, window: FakeWindow) -> Iterator[FakeIcon]:
    """Uruchomiona ikona dla `window`."""
    monkeypatch.setattr(tray.pystray, "Icon", FakeIcon)
    running = tray.Tray(window)
    running.start()
    for handler in window.events.before_show.handlers:
        handler()
    fake: Any = running._icon
    assert fake.running.wait(5)
    yield fake
    running.stop()
    assert not running._thread.is_alive()


def _click(icon: FakeIcon, text: str) -> None:
    next(item for item in icon.menu.items if item.text == text)(icon)


def _wait_for_calls(window: FakeWindow, count: int) -> None:
    """Skrypt strony działa w osobnym wątku, więc jego wywołanie może przyjść chwilę później."""
    deadline = time.monotonic() + 5
    while len(window.calls) < count and time.monotonic() < deadline:
        time.sleep(0.01)


def test_menu_has_planned_items(icon: FakeIcon) -> None:
    texts = [item.text for item in icon.menu.items if item is not pystray.Menu.SEPARATOR]
    assert texts == ["Otwórz", "Nowa rozmowa", "Status", "Zakończ"]
    assert icon.title == "Jarvis"


def test_closing_window_hides_it(icon: FakeIcon, window: FakeWindow) -> None:
    window.close("UserClosing")
    assert window.calls == ["hide"]
    assert not window.closed
    assert icon.visible


def test_icon_click_opens_window(icon: FakeIcon, window: FakeWindow) -> None:
    icon.menu(icon)  # tak pystray obsługuje kliknięcie samej ikony
    assert window.calls == ["show"]


def test_open_restores_minimized_window(icon: FakeIcon, window: FakeWindow) -> None:
    window.native.WindowState = "Minimized"
    _click(icon, "Otwórz")
    assert window.calls == ["show", "restore"]


def test_new_chat_and_status_open_their_views(icon: FakeIcon, window: FakeWindow) -> None:
    _click(icon, "Nowa rozmowa")
    _wait_for_calls(window, 2)
    _click(icon, "Status")
    _wait_for_calls(window, 4)
    assert len(window.calls) == 4
    assert window.calls[0::2] == ["show", "show"]
    assert window.calls[1].endswith('openFromTray("chat", true)')
    assert window.calls[3].endswith('openFromTray("status")')


@pytest.mark.parametrize("item", ["Nowa rozmowa", "Status"])
def test_hung_page_does_not_block_menu(icon: FakeIcon, window: FakeWindow, item: str) -> None:
    release = threading.Event()
    window.run_js = lambda script: release.wait(30)  # type: ignore[method-assign]
    click = threading.Thread(target=_click, args=(icon, item), daemon=True)
    click.start()
    click.join(5)
    blocked = click.is_alive()
    release.set()
    assert not blocked
    _click(icon, "Zakończ")
    assert window.closed


def test_page_has_function_called_by_menu() -> None:
    script = APP_JS.read_text(encoding="utf-8")
    assert re.search(r"^function openFromTray\(name, fresh = false\) \{", script, re.MULTILINE)


def test_quit_really_closes_window(icon: FakeIcon, window: FakeWindow) -> None:
    _click(icon, "Zakończ")
    assert window.calls == ["destroy"]
    assert window.closed
    assert icon.stopped.is_set()


@pytest.mark.parametrize("reason", ["WindowsShutDown", "ApplicationExitCall", "TaskManagerClosing"])
def test_logout_and_ctrl_c_are_not_held(icon: FakeIcon, window: FakeWindow, reason: str) -> None:
    window.close(reason)
    assert window.closed
    assert window.calls == []


def test_window_closes_when_icon_is_missing(icon: FakeIcon, window: FakeWindow) -> None:
    """Bez ikony schowanego okna nie dałoby się otworzyć ani zakończyć aplikacji."""
    icon.visible = False
    window.close("UserClosing")
    assert window.closed


def test_icon_image_has_mark_on_background() -> None:
    image = tray.draw_icon()
    assert image.size == (tray.ICON_SIZE, tray.ICON_SIZE)
    assert image.getpixel((0, 0))[3] == 0  # zaokrąglony róg
    assert image.getpixel((38, 25)) == (0xD8, 0xB2, 0x6A, 255)
    assert image.getpixel((10, 32)) == (0x1D, 0x36, 0x40, 255)
