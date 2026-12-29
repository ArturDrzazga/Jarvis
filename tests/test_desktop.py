"""Testy `jarvis app`: start i zamykanie usługi, most z tokenem i okno (atrapy, bez okna)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner
from webview.errors import WebViewException

from jarvis import api, cli, desktop
from jarvis.client import JarvisClient

BASE_URL = "http://127.0.0.1:8765"
TOKEN = "sekretny-token"


class FakeServer:
    """Usługa w wątku: startuje (albo nie) i działa do `should_exit`."""

    def __init__(self, starts: bool = True, hangs: bool = False) -> None:
        self.started = False
        self.should_exit = False
        self.starts = starts
        self.hangs = hangs
        self.thread: threading.Thread | None = None
        self.stopped = False

    def run(self) -> None:
        self.thread = threading.current_thread()
        if not self.starts and not self.hangs:
            raise SystemExit(3)  # tak uvicorn zgłasza nieudany start
        self.started = self.starts
        while not self.should_exit:
            threading.Event().wait(0.005)
        self.stopped = True


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> JarvisClient:
    return JarvisClient(BASE_URL, TOKEN, httpx.MockTransport(handler))


def _down(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("brak usługi", request=request)


def _up(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"status": "ok"})


# --- usługa ---


def test_running_service_is_used_and_left_alone() -> None:
    def must_not_build() -> FakeServer:
        raise AssertionError("działającej usługi nie wolno uruchamiać drugi raz")

    with desktop.running_service(_client(_up), must_not_build):
        pass


def test_missing_service_runs_only_while_app_runs() -> None:
    server = FakeServer()
    with desktop.running_service(_client(_down), lambda: server):
        assert server.started and not server.should_exit
        assert server.thread is not threading.main_thread()
    assert server.stopped


def test_own_service_stops_after_window_error() -> None:
    server = FakeServer()
    with pytest.raises(desktop.DesktopError, match="okno"):
        with desktop.running_service(_client(_down), lambda: server):
            raise desktop.DesktopError("okno")
    assert server.stopped


# Atrapa celowo kończy wątek przez `SystemExit`, tak jak uvicorn.
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_service_that_fails_to_start_is_reported() -> None:
    with pytest.raises(desktop.DesktopError, match="jarvis serve"):
        with desktop.running_service(_client(_down), lambda: FakeServer(starts=False)):
            raise AssertionError("okno nie powinno się otworzyć")


def test_service_that_hangs_on_start_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop, "START_TIMEOUT_S", 0.05)
    server = FakeServer(starts=False, hangs=True)
    with pytest.raises(desktop.DesktopError, match="jarvis serve"):
        with desktop.running_service(_client(_down), lambda: server):
            raise AssertionError("okno nie powinno się otworzyć")
    assert server.stopped


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json={"status": "inny program"}),
        httpx.Response(404),
        httpx.Response(500),
    ],
)
def test_foreign_program_on_port_is_not_taken_for_jarvis(response: httpx.Response) -> None:
    """Start własnej usługi kończy się wtedy komunikatem o zajętym porcie."""

    def port_busy() -> FakeServer:
        raise SystemExit("port zajęty")

    with pytest.raises(SystemExit, match="port zajęty"):
        with desktop.running_service(_client(lambda _: response), port_busy):
            raise AssertionError("okno nie powinno się otworzyć")


def test_build_server_uses_the_same_setup_as_serve(monkeypatch: pytest.MonkeyPatch) -> None:
    app = api.FastAPI()
    options = {"host": "127.0.0.1", "port": 8765, "timeout_graceful_shutdown": 5}
    monkeypatch.setattr(api, "_prepare_service", lambda: (app, options))
    config = api.build_server().config
    assert config.app is app
    assert (config.host, config.port, config.timeout_graceful_shutdown) == ("127.0.0.1", 8765, 5)


# --- most z tokenem ---


def _bridge(url: str | None, base_url: str = BASE_URL) -> desktop.AppBridge:
    bridge = desktop.AppBridge(base_url, TOKEN)
    bridge._window = SimpleNamespace(get_current_url=lambda: url)
    return bridge


def test_bridge_gives_token_to_own_page() -> None:
    assert _bridge(f"{BASE_URL}/app/").get_token() == TOKEN
    assert _bridge("http://localhost/app/", "http://localhost:80").get_token() == TOKEN


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "about:blank",
        "file:///C:/strona.html",
        "https://127.0.0.1:8765/app/",
        "http://127.0.0.1:9999/app/",
        f"{BASE_URL}/docs",
        f"{BASE_URL}/redoc",
        f"{BASE_URL}/docs?next=/app/",
        f"{BASE_URL}/application",
        "http://127.0.0.1/app/",
        "http://127.0.0.1:8765@example.com/app/",
        "http://127.0.0.1.example.com:8765/app/",
        "http://127.0.0.1:zly/app/",
    ],
)
def test_bridge_refuses_token_to_other_pages(url: str | None) -> None:
    assert _bridge(url).get_token() is None


def test_bridge_exposes_only_get_token() -> None:
    bridge = _bridge(None)
    assert [name for name in dir(bridge) if not name.startswith("_")] == ["get_token"]
    assert desktop.AppBridge(BASE_URL, TOKEN).get_token() is None  # jeszcze bez okna


# --- okno ---


class FakeEvent:
    """Zdarzenie pywebview: `+=` dodaje handler."""

    def __init__(self) -> None:
        self.handlers: list[Callable[[str], bool]] = []

    def __iadd__(self, handler: Callable[[str], bool]) -> FakeEvent:
        self.handlers.append(handler)
        return self


@pytest.fixture
def window(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Atrapa pywebview; `renderer` to silnik, który biblioteka wybierze."""
    state: dict[str, Any] = {"renderer": desktop.RENDERER, "shown": False, "tray": []}
    initialized = FakeEvent()

    def create_window(title: str, url: str, **options: Any) -> SimpleNamespace:
        state.update(title=title, url=url, options=options)
        events = SimpleNamespace(initialized=initialized)
        return SimpleNamespace(events=events, get_current_url=lambda: url)

    def start(**options: Any) -> None:
        state["start"] = options
        state["tray"].append("window")
        state["shown"] = all(handler(state["renderer"]) for handler in initialized.handlers)

    def fake_tray(_: SimpleNamespace) -> SimpleNamespace:
        return SimpleNamespace(
            start=lambda: state["tray"].append("start"), stop=lambda: state["tray"].append("stop")
        )

    monkeypatch.setattr(desktop, "Tray", fake_tray)
    monkeypatch.setattr(desktop.webview, "create_window", create_window)
    monkeypatch.setattr(desktop.webview, "start", start)
    return state


def test_window_shows_app_without_token_in_url(window: dict[str, Any]) -> None:
    desktop.open_window(BASE_URL, TOKEN)
    assert window["shown"]
    assert window["url"] == f"{BASE_URL}/app/"
    assert window["start"] == {"gui": "edgechromium"}  # bez `debug`, z prywatnym trybem
    assert window["options"]["js_api"].get_token() == TOKEN


def test_tray_icon_lives_as_long_as_window(window: dict[str, Any]) -> None:
    desktop.open_window(BASE_URL, TOKEN)
    assert window["tray"] == ["start", "window", "stop"]


def test_window_needs_webview2(window: dict[str, Any]) -> None:
    window["renderer"] = "mshtml"
    with pytest.raises(desktop.DesktopError, match="WebView2") as error:
        desktop.open_window(BASE_URL, TOKEN)
    assert not window["shown"]
    assert TOKEN not in str(error.value)


def test_window_library_error_is_reported(
    window: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(**_: Any) -> None:
        raise WebViewException("brak pythonnet")

    monkeypatch.setattr(desktop.webview, "start", fail)
    with pytest.raises(desktop.DesktopError, match="brak pythonnet"):
        desktop.open_window(BASE_URL, TOKEN)
    assert window["tray"] == ["start", "stop"]


# --- komenda ---


@pytest.fixture
def command(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[..., None]], Any]:
    """Uruchom `jarvis app` z podanym `run_app` i sztuczną konfiguracją."""
    settings = SimpleNamespace(host="127.0.0.1", port=8765, local_token=TOKEN)
    monkeypatch.setattr(cli, "make_client", lambda: _client(_up))
    monkeypatch.setattr(cli, "load_settings", lambda: settings)

    def invoke(run_app: Callable[..., None]) -> Any:
        monkeypatch.setattr(desktop, "run_app", run_app)
        return CliRunner().invoke(cli.app, ["app"])

    return invoke


def test_app_command_opens_configured_service(command) -> None:
    calls: list[tuple[str, str]] = []
    result = command(lambda client, base_url, token: calls.append((base_url, token)))
    assert result.exit_code == 0, result.output
    assert calls == [(BASE_URL, TOKEN)]
    assert TOKEN not in result.output


def test_app_command_reports_error(command) -> None:
    def fail(*_: object) -> None:
        raise desktop.DesktopError("Nie można otworzyć okna")

    result = command(fail)
    assert result.exit_code == 1
    assert "Nie można otworzyć okna" in result.output


def test_run_app_keeps_service_until_window_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer()
    running: list[bool] = []
    monkeypatch.setattr(desktop, "_build_server", lambda: server)
    monkeypatch.setattr(
        desktop, "open_window", lambda *_: running.append(server.started and not server.stopped)
    )
    desktop.run_app(_client(_down), BASE_URL, TOKEN)
    assert running == [True]
    assert server.stopped
