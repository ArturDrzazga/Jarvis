"""Testy powiadomień bota Telegram o zakończonych zadaniach (atrapy usługi i Telegrama)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramNetworkError

from jarvis import events, runqueue, telegram_events
from jarvis.client import SERVICE_DOWN_TEXT, JarvisClient, TransientError
from jarvis.secret_filter import SecretFilter
from jarvis.telegram_events import RunNotifier, event_text

TOKEN = "123456:bardzo-tajny-token"
OWNER = 42


class FakeSession(BaseSession):
    """Zapisuje wysłane teksty; wiadomości z `broken` w treści kończą się błędem."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []
        self.chats: set[int | str] = set()
        self.broken: str | None = None

    async def close(self) -> None: ...

    async def stream_content(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("nieoczekiwane pobieranie")
        yield b""

    async def make_request(self, bot: Bot, method: Any, timeout: int | None = None) -> Any:
        if self.broken is not None and self.broken in method.text:
            raise TelegramNetworkError(method, "brak")
        self.sent.append(method.text)
        self.chats.add(method.chat_id)
        return True


class FakeClient:
    """Usługa ze zdarzeniami w pamięci."""

    def __init__(self, count: int = 0) -> None:
        self.items = [_event(number) for number in range(1, count + 1)]
        self.down = False

    def events(self, after: int) -> dict[str, Any]:
        if self.down:
            raise TransientError(SERVICE_DOWN_TEXT)
        last = self.items[-1]["id"] if self.items else 0
        return {"last": last, "events": [item for item in self.items if item["id"] > after]}


def _event(number: int = 1, **fields: Any) -> dict[str, Any]:
    base = {
        "id": number,
        "task_id": f"T-{number:04d}",
        "title": "Testy",
        "status": "done",
        "outcome": "ok",
        "summary": "Gotowe.",
    }
    return {**base, **fields}


@pytest.fixture
def cursor(tmp_path: Path) -> Path:
    path = tmp_path / "logs" / "cursor.txt"
    path.parent.mkdir()
    path.write_text("0", encoding="utf-8")
    return path


def _notifier(client: FakeClient, cursor: Path) -> RunNotifier:
    return RunNotifier(client, cursor)  # type: ignore[arg-type]


def _send_new(notifier: RunNotifier, session: FakeSession) -> list[str]:
    """Jedno sprawdzenie; zwraca numery zadań z dotychczas wysłanych wiadomości."""
    asyncio.run(notifier.send_new(Bot(TOKEN, session=session), OWNER))
    return [text.split()[1] for text in session.sent]


@pytest.mark.parametrize(
    ("fields", "text"),
    [
        ({}, "✅ T-0001 zrobione (done): Testy\nGotowe."),
        ({"status": "blocked"}, "⛔ T-0001 zablokowane (blocked): Testy\nGotowe."),
        (
            {"status": "todo", "outcome": "refused"},
            "⚠️ T-0001 nie zostało rozpoczęte: Testy\nGotowe.",
        ),
        ({"status": "review"}, "ℹ️ Koniec pracy nad T-0001: Testy\nGotowe."),
        ({"status": None, "title": ""}, "ℹ️ Koniec pracy nad T-0001\nGotowe."),
    ],
)
def test_event_text(fields: dict[str, Any], text: str) -> None:
    assert event_text(_event(**fields), SecretFilter()) == text


def test_report_digest_text_has_no_secrets() -> None:
    event = {"id": 1, "kind": "report", "day": "2026-12-29", "summary": "- Hasło: kotek"}
    text = event_text(event, SecretFilter(["kotek"]))
    assert text.startswith("📋 Raport dzienny 2026-12-29\n\n- ")
    assert "kotek" not in text


def test_report_name_matches_the_service() -> None:
    assert telegram_events.KIND_REPORT == events.KIND_REPORT


def test_refused_name_matches_the_service() -> None:
    assert telegram_events.OUTCOME_REFUSED == runqueue.OUTCOME_REFUSED


def test_long_title_fits_in_one_message() -> None:
    assert len(event_text(_event(title="ą" * 9000), SecretFilter())) <= 4096


def test_each_result_is_sent_once_also_after_bot_restart(cursor: Path) -> None:
    client, session = FakeClient(2), FakeSession()
    notifier = _notifier(client, cursor)
    _send_new(notifier, session)
    assert _send_new(notifier, session) == ["T-0001", "T-0002"]
    assert session.chats == {OWNER}

    client.items.append(_event(3))  # wynik z czasu, gdy bot był wyłączony
    assert _send_new(_notifier(client, cursor), session) == ["T-0001", "T-0002", "T-0003"]


@pytest.mark.parametrize("content", [None, "", "uszkodzony"])
def test_first_start_skips_old_results(cursor: Path, content: str | None) -> None:
    cursor.unlink()
    if content is not None:
        cursor.write_text(content, encoding="utf-8")
    client, session = FakeClient(2), FakeSession()
    notifier = _notifier(client, cursor)
    assert _send_new(notifier, session) == []
    client.items.append(_event(3))
    assert _send_new(notifier, session) == ["T-0003"]


def test_failed_send_keeps_order_and_is_retried(
    cursor: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, session = FakeClient(3), FakeSession()
    session.broken = "T-0002"
    notifier = _notifier(client, cursor)
    with caplog.at_level(logging.WARNING):
        _send_new(notifier, session)
        assert _send_new(notifier, session) == ["T-0001"]
    assert len(caplog.records) == 1  # trwający błąd: jeden wpis
    assert "Testy" not in caplog.text
    session.broken = None
    assert _send_new(notifier, session) == ["T-0001", "T-0002", "T-0003"]


def test_numbering_from_the_start_is_noticed(cursor: Path) -> None:
    cursor.write_text("57", encoding="utf-8")
    assert _send_new(_notifier(FakeClient(1), cursor), FakeSession()) == ["T-0001"]


def test_unwritable_cursor_does_not_repeat_messages(tmp_path: Path) -> None:
    client, session = FakeClient(), FakeSession()
    notifier = _notifier(client, tmp_path)  # katalog zamiast pliku
    _send_new(notifier, session)
    client.items.append(_event(1))
    _send_new(notifier, session)
    assert _send_new(notifier, session) == ["T-0001"]


def test_watch_survives_service_down(cursor: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telegram_events, "WATCH_INTERVAL_S", 0.001)
    client, session = FakeClient(1), FakeSession()
    client.down = True

    async def scenario() -> None:
        bot = Bot(TOKEN, session=session)
        task = asyncio.create_task(_notifier(client, cursor).watch(bot, OWNER))
        await asyncio.sleep(0.05)
        client.down = False
        async with asyncio.timeout(5):
            while not session.sent:
                await asyncio.sleep(0.001)
        task.cancel()

    asyncio.run(scenario())
    assert session.sent == ["✅ T-0001 zrobione (done): Testy\nGotowe."]


def test_client_calls_events_endpoint() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"last": 0, "events": []})

    JarvisClient("http://127.0.0.1:8765", "t", httpx.MockTransport(handler)).events(7)
    assert [(r.method, r.url.raw_path.decode()) for r in requests] == [("GET", "/events?after=7")]
