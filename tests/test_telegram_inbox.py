"""Testy Inboxu w bocie Telegram: przyciski, `/inbox` i wysyłanie nowych propozycji."""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageText,
    GetMe,
    GetUpdates,
    SendMessage,
    TelegramMethod,
)
from aiogram.types import Update, User

from jarvis import telegram, telegram_inbox
from jarvis.client import (
    SERVICE_DOWN_TEXT,
    ClientError,
    JarvisClient,
    TransientError,
)
from jarvis.secret_filter import SecretFilter
from jarvis.session import SessionIdle
from jarvis.telegram_events import RunNotifier
from jarvis.telegram_inbox import InboxPanel

TOKEN = "123456:bardzo-tajny-token"
OWNER = 42
STRANGER = 666
BUTTONS = ["inbox:approve:P-0001", "inbox:reject:P-0001"]
PROPOSAL_TEXT = "Propozycja P-0001: nowe zadanie\n\n# Tytuł"


class FakeSession(BaseSession):
    """Zapisuje wywołane metody; metody z `fail` kończą się błędem."""

    def __init__(self, *fail: type[TelegramMethod[Any]]) -> None:
        super().__init__()
        self.calls: list[Any] = []
        self.fail = fail

    async def close(self) -> None: ...

    async def stream_content(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("nieoczekiwane pobieranie")
        yield b""

    async def make_request(self, bot: Bot, method: Any, timeout: int | None = None) -> Any:
        self.calls.append(method)
        if isinstance(method, self.fail):
            raise TelegramBadRequest(method, "błąd")
        return True

    def of(self, kind: type[Any]) -> list[Any]:
        return [call for call in self.calls if isinstance(call, kind)]


class FakeClient:
    """Usługa z propozycjami w pamięci; `error` rzucają decyzje, `down` wszystkie wywołania."""

    def __init__(self, *proposals: dict[str, Any]) -> None:
        self.proposals = {item["id"]: item for item in proposals}
        self.calls: list[tuple[str, str]] = []
        self.error: ClientError | None = None
        self.down = False
        self.reply: dict[str, Any] = {"task": None, "run": None}

    def _check(self) -> None:
        if self.down:
            raise TransientError(SERVICE_DOWN_TEXT)

    def list_proposals(self, status: str | None = None) -> list[dict[str, Any]]:
        self._check()
        return [item for item in self.proposals.values() if status in (None, item["status"])]

    def show_proposal(self, proposal_id: str) -> dict[str, Any]:
        self._check()
        if proposal_id not in self.proposals:
            raise ClientError(f"Nie ma propozycji {proposal_id}.")
        return self.proposals[proposal_id]

    def _decide(self, action: str, proposal_id: str, status: str) -> None:
        self.calls.append((action, proposal_id))
        self._check()
        if self.error is not None:
            raise self.error
        self.proposals[proposal_id]["status"] = status

    def approve_proposal(self, proposal_id: str) -> dict[str, Any]:
        self._decide("approve", proposal_id, "approved")
        return {"proposal": self.proposals[proposal_id], **self.reply}

    def reject_proposal(self, proposal_id: str) -> dict[str, Any]:
        self._decide("reject", proposal_id, "rejected")
        return self.proposals[proposal_id]


def _proposal(number: int = 1, **fields: Any) -> dict[str, Any]:
    base = {"id": f"P-{number:04d}", "type": "task", "status": "pending", "content": "# Tytuł"}
    return {**base, **fields}


def _message(text: str, user_id: int = OWNER) -> dict[str, Any]:
    return {
        "message_id": 7,
        "date": 1,
        "chat": {"id": user_id, "type": "private"},
        "from": {"id": user_id, "is_bot": False, "first_name": "Ktoś"},
        "text": text,
    }


def _click(data: str, user_id: int = OWNER, text: str = PROPOSAL_TEXT, date: int = 1) -> Update:
    message = {**_message(text, user_id), "date": date}
    query = {
        "id": "1",
        "from": message["from"],
        "chat_instance": "1",
        "data": data,
        "message": message,
    }
    return Update.model_validate({"update_id": 1, "callback_query": query})


def _no_chat(message: str, session_id: str | None) -> dict[str, Any]:
    raise AssertionError("nieoczekiwane wywołanie /chat")


def _no_transcription(data: bytes) -> str:
    raise AssertionError("nieoczekiwane rozpoznawanie mowy")


NO_VOICE = telegram.VoiceMessages(transcribe=_no_transcription)


def _feed(client: Any, *updates: Update, session: FakeSession | None = None) -> FakeSession:
    """Przepuść równoczesne aktualizacje przez cały tor bota."""
    session = session or FakeSession()
    dispatcher = telegram.build_dispatcher(
        OWNER, telegram.Conversation(), _no_chat, NO_VOICE, InboxPanel(client)
    )
    bot = Bot(TOKEN, session=session)

    async def feed() -> None:
        await asyncio.gather(*(dispatcher.feed_update(bot, update) for update in updates))

    asyncio.run(feed())
    return session


def _inbox_command() -> Update:
    return Update.model_validate({"update_id": 1, "message": _message("/inbox")})


def _buttons(call: Any) -> list[str]:
    if call.reply_markup is None:
        return []
    return [button.callback_data for row in call.reply_markup.inline_keyboard for button in row]


# --- przyciski ---


@pytest.mark.parametrize(
    ("action", "reply", "result"),
    [
        ("reject", {}, "❌ Odrzucona."),
        ("approve", {}, "✅ Zatwierdzona."),
        (
            "approve",
            {"task": {"id": "T-0004"}},
            "✅ Zatwierdzona. Utworzono zadanie T-0004.",
        ),
        (
            "approve",
            {"run": {"task_id": "T-0002", "position": 0}},
            "✅ Zatwierdzona. Friday zaczyna T-0002.",
        ),
        (
            "approve",
            {"run": {"task_id": "T-0002", "position": 2}},
            "✅ Zatwierdzona. T-0002 czeka w kolejce, zadań przed nim: 2.",
        ),
        (
            "approve",
            {"task": {"id": "T-0004"}, "run": {"task_id": "T-0004", "position": 0}},
            "✅ Zatwierdzona. Utworzono zadanie T-0004. Friday zaczyna T-0004.",
        ),
    ],
)
def test_click_decides_and_updates_message(action: str, reply: dict[str, Any], result: str) -> None:
    client = FakeClient(_proposal())
    client.reply.update(reply)
    session = _feed(client, _click(f"inbox:{action}:P-0001"))
    assert client.calls == [(action, "P-0001")]
    acknowledged, working, final = session.calls
    assert isinstance(acknowledged, AnswerCallbackQuery)
    assert working.text.endswith(telegram_inbox.WORKING_TEXTS[action])
    assert final.text == PROPOSAL_TEXT + telegram_inbox.RESULT_SEPARATOR + result
    assert (final.chat_id, final.message_id) == (OWNER, 7)
    assert _buttons(working) == _buttons(final) == []


def test_stranger_click_is_ignored(caplog: pytest.LogCaptureFixture) -> None:
    client = FakeClient(_proposal())
    session = _feed(client, _click(BUTTONS[0], user_id=STRANGER))
    assert client.calls == []
    assert session.calls == []
    assert client.proposals["P-0001"]["status"] == "pending"
    assert str(STRANGER) in caplog.text


@pytest.mark.parametrize("data", ["inbox:delete:P-0001", "inbox:approve", "inne"])
def test_unknown_button_does_nothing(data: str) -> None:
    client = FakeClient(_proposal())
    assert _feed(client, _click(data)).calls == []
    assert client.calls == []


def test_refused_approval_shows_reason_and_keeps_buttons() -> None:
    client = FakeClient(_proposal())
    client.error = ClientError("Repo ma niezacommitowane zmiany.")
    final = _feed(client, _click(BUTTONS[0])).calls[-1]
    assert final.text.endswith("⚠️ Repo ma niezacommitowane zmiany.")
    assert _buttons(final) == BUTTONS


def test_next_result_replaces_previous_one() -> None:
    earlier = PROPOSAL_TEXT + telegram_inbox.RESULT_SEPARATOR + "⚠️ Błąd"
    final = _feed(FakeClient(_proposal()), _click(BUTTONS[1], text=earlier)).calls[-1]
    assert final.text == PROPOSAL_TEXT + telegram_inbox.RESULT_SEPARATOR + "❌ Odrzucona."


def test_already_decided_proposal_shows_earlier_decision() -> None:
    client = FakeClient(_proposal(status="approved"))
    client.error = ClientError("Propozycja P-0001 ma już decyzję: 'approved'.")
    final = _feed(client, _click(BUTTONS[1])).calls[-1]
    assert final.text.endswith("— Decyzja —\n✅ Zatwierdzona.")
    assert _buttons(final) == []


def test_error_after_approval_is_not_hidden() -> None:
    client = FakeClient(_proposal(type="run", status="approved"))
    client.error = TransientError("Jarvis nie odpowiedział na czas.")
    final = _feed(client, _click(BUTTONS[0])).calls[-1]
    assert final.text.endswith("✅ Zatwierdzona. ⚠️ Jarvis nie odpowiedział na czas.")
    assert _buttons(final) == []


def test_service_down_keeps_buttons() -> None:
    client = FakeClient(_proposal())
    client.down = True
    final = _feed(client, _click(BUTTONS[0])).calls[-1]
    assert final.text.endswith(SERVICE_DOWN_TEXT)
    assert _buttons(final) == BUTTONS


def test_missing_proposal_loses_buttons() -> None:
    client = FakeClient()
    client.error = ClientError("Nie ma propozycji P-0001.")
    final = _feed(client, _click(BUTTONS[0])).calls[-1]
    assert final.text.endswith("⚠️ Nie ma propozycji P-0001.")
    assert _buttons(final) == []


def test_second_click_during_decision_is_not_sent() -> None:
    client = FakeClient(_proposal())
    release = threading.Event()
    approve = client.approve_proposal

    def slow_approve(proposal_id: str) -> dict[str, Any]:
        assert release.wait(5)
        return approve(proposal_id)

    client.approve_proposal = slow_approve  # type: ignore[method-assign]

    class Session(FakeSession):
        async def make_request(self, bot: Bot, method: Any, timeout: int | None = None) -> Any:
            if getattr(method, "text", None) == telegram_inbox.IN_PROGRESS_TEXT:
                release.set()
            return await super().make_request(bot, method, timeout)

    session = _feed(client, _click(BUTTONS[0]), _click(BUTTONS[1]), session=Session())
    assert client.calls == [("approve", "P-0001")]
    assert session.calls[-1].text.endswith("✅ Zatwierdzona.")


def test_expired_click_is_still_executed() -> None:
    client = FakeClient(_proposal())
    session = _feed(client, _click(BUTTONS[0]), session=FakeSession(AnswerCallbackQuery))
    assert client.calls == [("approve", "P-0001")]
    assert session.calls[-1].text.endswith("✅ Zatwierdzona.")


@pytest.mark.parametrize(
    ("session", "date"), [(FakeSession(EditMessageText), 1), (FakeSession(), 0)]
)
def test_result_is_sent_when_message_cannot_be_edited(session: FakeSession, date: int) -> None:
    """`date=0` oznacza wiadomość, do której Telegram nie daje już dostępu."""
    client = FakeClient(_proposal())
    _feed(client, _click(BUTTONS[0], date=date), session=session)
    [sent] = session.of(SendMessage)
    assert (sent.chat_id, sent.text) == (OWNER, "Propozycja P-0001: ✅ Zatwierdzona.")


# --- /inbox ---


def test_inbox_shows_pending_with_buttons() -> None:
    client = FakeClient(
        _proposal(), _proposal(2, status="rejected"), _proposal(3, type="run", content="T-0001")
    )
    first, second = _feed(client, _inbox_command()).calls
    assert (first.chat_id, first.text, _buttons(first)) == (OWNER, PROPOSAL_TEXT, BUTTONS)
    assert second.text == "Propozycja P-0003: uruchomienie zadania\n\nT-0001"
    assert _buttons(second) == ["inbox:approve:P-0003", "inbox:reject:P-0003"]


def test_delegation_shows_agent_and_task() -> None:
    content = "# Tytuł\n\nAgent: friday\n\n## Cel\n\nCel.\n\n## Kryteria ukończenia\n\n- testy"
    client = FakeClient(_proposal(type="delegate", content=content))
    [sent] = _feed(client, _inbox_command()).calls
    assert sent.text == f"Propozycja P-0001: zlecenie\n\n{content}"
    assert _buttons(sent) == BUTTONS


def test_empty_inbox_is_reported() -> None:
    [sent] = _feed(FakeClient(), _inbox_command()).calls
    assert sent.text == telegram_inbox.NO_PROPOSALS_TEXT


def test_inbox_reports_service_down() -> None:
    client = FakeClient()
    client.down = True
    [sent] = _feed(client, _inbox_command()).calls
    assert sent.text == SERVICE_DOWN_TEXT


def test_long_proposal_is_complete_and_has_room_for_result() -> None:
    client = FakeClient(_proposal(content="ą" * 9000))
    calls = _feed(client, _inbox_command()).calls
    assert "".join(call.text for call in calls).count("ą") == 9000
    assert [_buttons(call) for call in calls] == [[]] * (len(calls) - 1) + [BUTTONS]

    client.error = ClientError("x" * 5000)
    longest = "ą" * telegram_inbox.PROPOSAL_LIMIT
    final = _feed(client, _click(BUTTONS[0], text=longest)).calls[-1]
    assert final.text.startswith(longest + telegram_inbox.RESULT_SEPARATOR)
    assert len(final.text) <= 4096


# --- nowe propozycje ---


def _send_new(panel: InboxPanel, session: FakeSession) -> None:
    asyncio.run(panel.send_new(Bot(TOKEN, session=session), OWNER))


def test_new_proposal_is_sent_once() -> None:
    client, session = FakeClient(_proposal()), FakeSession()
    panel = InboxPanel(client)  # type: ignore[arg-type]
    _send_new(panel, session)
    _send_new(panel, session)
    [sent] = session.calls
    assert (sent.chat_id, sent.text, _buttons(sent)) == (OWNER, PROPOSAL_TEXT, BUTTONS)
    client.proposals["P-0002"] = _proposal(2)
    _send_new(panel, session)
    assert [call.text[:17] for call in session.calls[1:]] == ["Propozycja P-0002"]


def test_unsent_proposal_is_retried_and_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    session = FakeSession(SendMessage)
    panel = InboxPanel(FakeClient(_proposal()))  # type: ignore[arg-type]
    with caplog.at_level(logging.WARNING):
        _send_new(panel, session)
        _send_new(panel, session)
    assert len(caplog.records) == 1
    assert "TelegramBadRequest" in caplog.text
    assert "Tytuł" not in caplog.text
    session.fail = ()
    _send_new(panel, session)
    _send_new(panel, session)
    assert len(session.calls) == 3


@pytest.mark.parametrize("error", [TransientError(SERVICE_DOWN_TEXT), ValueError("zły JSON")])
def test_watch_survives_errors(error: Exception, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telegram_inbox, "WATCH_INTERVAL_S", 0.001)
    client = FakeClient(_proposal())
    attempts: list[None] = []

    def list_proposals(status: str | None = None) -> list[dict[str, Any]]:
        attempts.append(None)
        if len(attempts) == 1:
            raise error
        return [_proposal()]

    client.list_proposals = list_proposals  # type: ignore[method-assign]
    sent = asyncio.Event()

    class Session(FakeSession):
        async def make_request(self, bot: Bot, method: Any, timeout: int | None = None) -> Any:
            sent.set()
            return await super().make_request(bot, method, timeout)

    session = Session()

    async def watch() -> None:
        panel = InboxPanel(client)  # type: ignore[arg-type]
        task = asyncio.create_task(panel.watch(Bot(TOKEN, session=session), OWNER))
        await asyncio.wait_for(sent.wait(), 5)
        task.cancel()

    asyncio.run(watch())
    assert session.calls[0].text == PROPOSAL_TEXT


def test_running_bot_sends_new_proposals_and_results(tmp_path: Path) -> None:
    """Cały `run_bot`: propozycja i wynik zadania przychodzą w trakcie odbierania wiadomości."""

    class Session(FakeSession):
        async def make_request(self, bot: Bot, method: Any, timeout: int | None = None) -> Any:
            await super().make_request(bot, method, timeout)
            if isinstance(method, GetMe):
                return User(id=1, is_bot=True, first_name="Jarvis", username="jarvis_bot")
            if isinstance(method, GetUpdates):
                await asyncio.sleep(0.01)
                return []
            if isinstance(method, SendMessage) and len(self.of(SendMessage)) == 2:
                raise KeyboardInterrupt
            return True

    session = Session()
    client = FakeClient(_proposal())
    event = {"id": 1, "task_id": "T-0001", "title": "Testy", "status": "done", "outcome": "ok"}
    reply = {"last": 1, "events": [{**event, "summary": "Gotowe."}]}
    client.events = lambda after: reply  # type: ignore[attr-defined]
    cursor = tmp_path / "cursor.txt"
    cursor.write_text("0", encoding="utf-8")
    library = logging.getLogger("aiogram")
    handlers, propagate = library.handlers, library.propagate
    try:
        with pytest.raises(KeyboardInterrupt):
            telegram.run_bot(
                TOKEN,
                OWNER,
                _no_chat,
                SessionIdle(),
                NO_VOICE,
                InboxPanel(client),  # type: ignore[arg-type]
                RunNotifier(client, cursor),  # type: ignore[arg-type]
                SecretFilter(),
                session,
            )
    finally:
        library.handlers, library.propagate = handlers, propagate
    assert {call.text for call in session.of(SendMessage)} == {
        PROPOSAL_TEXT,
        "✅ T-0001 zrobione (done): Testy\nGotowe.",
    }


def test_network_error_does_not_stop_other_proposals() -> None:
    class Session(FakeSession):
        async def make_request(self, bot: Bot, method: Any, timeout: int | None = None) -> Any:
            await super().make_request(bot, method, timeout)
            if "P-0001" in method.text:
                raise TelegramNetworkError(method, "brak")
            return True

    session = Session()
    _send_new(InboxPanel(FakeClient(_proposal(), _proposal(2))), session)  # type: ignore[arg-type]
    assert len(session.calls) == 2


# --- klient API ---


def test_client_calls_inbox_endpoints() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    client = JarvisClient("http://127.0.0.1:8765", "t", httpx.MockTransport(handler))
    client.list_proposals("pending")
    client.show_proposal("P-0001")
    client.approve_proposal("P-0001")
    client.reject_proposal("P-0001")
    assert [(r.method, r.url.raw_path.decode()) for r in requests] == [
        ("GET", "/inbox?status=pending"),
        ("GET", "/inbox/P-0001"),
        ("POST", "/inbox/P-0001/approve"),
        ("POST", "/inbox/P-0001/reject"),
    ]
