"""Testy ostatniej kontroli przed wysłaniem: filtr na całym torze bota i limit wiadomości."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageText,
    GetFile,
    GetMe,
    GetUpdates,
    SendChatAction,
    SendMessage,
    SendVoice,
)
from aiogram.types import BufferedInputFile, File, Update, User

from jarvis import telegram, telegram_guard
from jarvis.secret_filter import HIDDEN, SecretFilter
from jarvis.session import SessionIdle
from jarvis.telegram_events import RunNotifier
from jarvis.telegram_guard import MESSAGES_PER_MINUTE, OutgoingGuard, RateLimiter
from jarvis.telegram_inbox import InboxPanel

TOKEN = "123456:bardzo-tajny-token"
OWNER = 42
SECRET = "moj sekret z env"  # ze spacjami: podział wiadomości mógłby go rozciąć
SECRETS = SecretFilter([SECRET])


class FakeSession(BaseSession):
    """Zapisuje zapytania, które naprawdę wyszłyby do Telegrama."""

    def __init__(self, *updates: Update, stop_after: int = 0) -> None:
        super().__init__()
        self.calls: list[Any] = []
        self._batches = [list(updates)]
        self._stop_after = stop_after

    async def close(self) -> None: ...

    async def stream_content(self, *args: Any, **kwargs: Any) -> AsyncGenerator[bytes, None]:
        yield b"ogg"

    async def make_request(self, bot: Bot, method: Any, timeout: int | None = None) -> Any:
        self.calls.append(method)
        if isinstance(method, GetMe):
            return User(id=1, is_bot=True, first_name="Jarvis", username="jarvis_bot")
        if isinstance(method, GetFile):
            return File(file_id="f", file_unique_id="u", file_path="f.oga")
        if isinstance(method, GetUpdates):
            await asyncio.sleep(0.01)
            return self._batches.pop() if self._batches else []
        if len(self.of(SendMessage, SendVoice)) == self._stop_after:
            raise KeyboardInterrupt
        return True

    def of(self, *kinds: type[Any]) -> list[Any]:
        return [call for call in self.calls if isinstance(call, kinds)]


class FakeClock:
    """Zegar, który przesuwa tylko `sleep`."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay
        await asyncio.sleep(0)


class FakeClient:
    """Usługa, której propozycje i wyniki zadań zawierają `text`."""

    def __init__(self, text: str = "") -> None:
        self._text = text

    def list_proposals(self, status: str | None = None) -> list[dict[str, Any]]:
        if not self._text:
            return []
        return [{"id": "P-0001", "type": "task", "status": "pending", "content": self._text}]

    def events(self, after: int) -> dict[str, Any]:
        event = {"id": 1, "task_id": "T-0001", "title": "Testy", "status": "done", "outcome": "ok"}
        events = [{**event, "summary": self._text}] if self._text else []
        return {"last": 1, "events": events}


def _message(**content: Any) -> Update:
    message = {
        "message_id": 1,
        "date": 0,
        "chat": {"id": OWNER, "type": "private"},
        "from": {"id": OWNER, "is_bot": False, "first_name": "Ktoś"},
        **content,
    }
    return Update.model_validate({"update_id": 1, "message": message})


def _run_bot(
    tmp_path: Path,
    session: FakeSession,
    client: FakeClient,
    reply: str = "",
    voice: telegram.VoiceMessages | None = None,
) -> None:
    """Uruchom prawdziwy `run_bot` do chwili, gdy atrapa go przerwie."""
    cursor = tmp_path / "cursor.txt"
    cursor.write_text("0", encoding="utf-8")
    with pytest.raises(KeyboardInterrupt):
        telegram.run_bot(
            TOKEN,
            OWNER,
            lambda message, session_id, mode="text": {"session_id": "s", "text": reply},
            SessionIdle(),
            voice or telegram.VoiceMessages(lambda data: "pytanie"),
            InboxPanel(client, SECRETS),  # type: ignore[arg-type]
            RunNotifier(client, cursor, SECRETS),  # type: ignore[arg-type]
            SECRETS,
            session,
        )


# --- filtr ---


def test_reply_and_its_voice_have_no_secrets(tmp_path: Path) -> None:
    spoken: list[str] = []

    def synthesize(text: str) -> bytes:
        spoken.append(text)
        return b"ogg"

    voice = {"file_id": "f", "file_unique_id": "u", "duration": 1}
    session = FakeSession(_message(voice=voice), stop_after=2)
    messages = telegram.VoiceMessages(lambda data: "pytanie", synthesize)
    _run_bot(tmp_path, session, FakeClient(), f"Oto {SECRET}.", messages)
    assert [call.text for call in session.of(SendMessage)] == [f"Oto {HIDDEN}."]
    assert spoken == [f"Oto {HIDDEN}."]


def test_secret_on_message_boundary_is_hidden(tmp_path: Path) -> None:
    session = FakeSession(_message(text="Hej"), stop_after=2)
    _run_bot(tmp_path, session, FakeClient(), "a" * 4088 + f" {SECRET} " + "b" * 100)
    sent = " ".join(call.text for call in session.of(SendMessage))
    assert "sekret" not in sent
    assert HIDDEN in sent


def test_proposals_and_results_have_no_secrets(tmp_path: Path) -> None:
    session = FakeSession(stop_after=2)
    _run_bot(tmp_path, session, FakeClient(f"Użyj {SECRET}"))
    texts = [call.text for call in session.of(SendMessage)]
    assert len(texts) == 2
    assert all(f"Użyj {HIDDEN}" in text for text in texts)


def _through_guard(*methods: Any, limiter: RateLimiter | None = None) -> list[Any]:
    """Wyślij metody naraz przez samą kontrolę i zwróć to, co z niej wyszło."""
    session = FakeSession()
    session.middleware(OutgoingGuard(SECRETS, limiter))
    bot = Bot(TOKEN, session=session)

    async def send() -> None:
        await asyncio.gather(*(bot(method) for method in methods))

    asyncio.run(send())
    return session.calls


def test_guard_cleans_every_text_field() -> None:
    voice = BufferedInputFile(b"ogg", filename="a.ogg")
    calls = _through_guard(
        SendMessage(chat_id=OWNER, text=SECRET),
        EditMessageText(chat_id=OWNER, message_id=1, text=SECRET),
        AnswerCallbackQuery(callback_query_id="1", text=SECRET),
        SendVoice(chat_id=OWNER, voice=voice, caption=SECRET),
    )
    assert [getattr(call, "text", None) or call.caption for call in calls] == [HIDDEN] * 4
    assert calls[0].chat_id == OWNER


# --- limit wiadomości ---


def test_messages_over_limit_wait_and_keep_order() -> None:
    clock = FakeClock()
    methods = [SendMessage(chat_id=OWNER, text=str(number)) for number in range(5)]
    calls = _through_guard(*methods, limiter=RateLimiter(2, clock, clock.sleep))
    assert [call.text for call in calls] == ["0", "1", "2", "3", "4"]
    assert clock.sleeps == [60.0, 60.0]


def test_limit_counts_last_minute_only() -> None:
    clock = FakeClock()
    limiter = RateLimiter(2, clock, clock.sleep)

    async def send() -> None:
        await limiter.wait()  # 0 s
        clock.now = 50
        await limiter.wait()  # 50 s
        clock.now = 61
        await limiter.wait()  # pierwsza wypadła z okna
        assert clock.sleeps == []
        await limiter.wait()  # czeka do 110 s
        assert clock.sleeps == [49.0]

    asyncio.run(send())


def test_voice_counts_but_buttons_and_typing_do_not() -> None:
    clock = FakeClock()
    voice = BufferedInputFile(b"ogg", filename="a.ogg")
    limiter = RateLimiter(1, clock, clock.sleep)
    _through_guard(
        SendVoice(chat_id=OWNER, voice=voice),
        SendChatAction(chat_id=OWNER, action="typing"),
        AnswerCallbackQuery(callback_query_id="1"),
        EditMessageText(chat_id=OWNER, message_id=1, text="x"),
        limiter=limiter,
    )
    assert clock.sleeps == []
    _through_guard(SendMessage(chat_id=OWNER, text="x"), limiter=limiter)
    assert clock.sleeps == [60.0]


def test_running_bot_has_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock()
    limiter = RateLimiter(clock=clock, sleep=clock.sleep)
    monkeypatch.setattr(telegram_guard, "RateLimiter", lambda: limiter)
    updates = [_message(text="/start") for _ in range(MESSAGES_PER_MINUTE + 1)]
    session = FakeSession(*updates, stop_after=len(updates))
    _run_bot(tmp_path, session, FakeClient())
    assert clock.sleeps == [60.0]
