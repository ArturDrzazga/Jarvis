"""Testy usługi FastAPI z atrapą silnika rozmowy."""

from __future__ import annotations

import asyncio
import socket
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from claude_agent_sdk import ClaudeAgentOptions, ResultMessage
from fastapi.testclient import TestClient

from jarvis import api
from jarvis.api import TOKEN_HEADER, build_app, create_app
from jarvis.config import Settings, load_settings
from jarvis.conversations import ConversationLog
from jarvis.engine import Reply
from jarvis.events import EventLog
from jarvis.friday import FridayRunner, RunResult
from jarvis.inbox import InboxStore
from jarvis.jsonl import read_jsonl
from jarvis.secret_filter import HIDDEN
from jarvis.tasks import TaskStore
from jarvis.usage import UsageLog

TOKEN = "sekretny-token"
NO_REPORTS: Any = None  # raporty: test_reports.py
AUTH = {TOKEN_HEADER: TOKEN}
NOW = datetime(2026, 12, 22, 10, 30)


class FakeEngine:
    """Atrapa silnika: zapamiętuje wywołania i zwraca ustaloną odpowiedź."""

    def __init__(self, reply: Reply | None = None) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.modes: list[str] = []
        self.reply = reply or Reply(session_id="sesja-1", text="Dzień dobry.")

    async def chat(self, message: str, session_id: str | None = None, mode: str = "text") -> Reply:
        self.calls.append((message, session_id))
        self.modes.append(mode)
        return self.reply


async def friday_query(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[object]:
    """Atrapa SDK dla Fridaya: od razu udany wynik."""
    yield ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=1,
        session_id="friday-1",
        result="Zrobione.",
    )


@pytest.fixture
def store(tmp_path: Path) -> TaskStore:
    return TaskStore(tmp_path / "vault", clock=lambda: NOW)


@pytest.fixture
def usage(tmp_path: Path) -> UsageLog:
    return UsageLog(tmp_path / "logs")


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine()


@pytest.fixture
def runner(store: TaskStore, usage: UsageLog, tmp_path: Path) -> FridayRunner:
    return FridayRunner(
        store,
        usage,
        tmp_path,
        tmp_path / "private",
        query_fn=friday_query,
        check_fn=lambda *args: None,  # warunki startu: test_run_conditions.py
    )


@pytest.fixture
def inbox(tmp_path: Path) -> InboxStore:
    return InboxStore(tmp_path / "vault", clock=lambda: NOW)


@pytest.fixture
def client(
    engine: FakeEngine, runner: FridayRunner, store: TaskStore, inbox: InboxStore, usage: UsageLog
) -> Iterator[TestClient]:
    # `with`: jedna pętla zdarzeń na cały test, więc praca w tle trwa po odpowiedzi
    with TestClient(
        create_app(
            engine,
            runner,
            store,
            inbox,
            usage,
            EventLog(usage.path.parent),
            ConversationLog(usage.path.parent),
            NO_REPORTS,
            TOKEN,
        )
    ) as test_client:
        yield test_client


def _wait_until_idle(client: TestClient) -> dict[str, Any]:
    """Odpytuj `GET /runner`, aż Friday skończy; zwraca stan."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        state = client.get("/runner", headers=AUTH).json()
        if state["current"] is None and not state["queue"]:
            return state
        time.sleep(0.01)
    raise AssertionError("praca w tle się nie skończyła")


def _create(store: TaskStore, title: str = "Napisać testy") -> str:
    return store.create(title, goal="Cel zadania.", criteria="- testy przechodzą").id


# --- autoryzacja ---


def test_health_without_token(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


PROTECTED = [
    ("post", "/chat"),
    ("get", "/tasks"),
    ("get", "/tasks/T-0001"),
    ("get", "/usage"),
    ("get", "/usage/recent"),
    ("post", "/tasks/T-0001/run"),
    ("get", "/runner"),
    ("get", "/events"),
    ("post", "/tasks/T-0001/unblock"),
    ("get", "/inbox"),
    ("get", "/inbox/P-0001"),
    ("post", "/inbox/P-0001/approve"),
    ("post", "/inbox/P-0001/reject"),
    ("get", "/reports"),
    ("get", "/reports/daily/2026-12-29"),
    ("post", "/reports/daily"),
    ("post", "/reports/monthly"),
]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_missing_token_is_401(client: TestClient, method: str, path: str) -> None:
    response = client.request(method, path, json={"message": "cześć"})
    assert response.status_code == 401
    assert TOKEN_HEADER in response.json()["detail"]


@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_wrong_token_is_401(client: TestClient, method: str, path: str) -> None:
    response = client.request(
        method, path, json={"message": "cześć"}, headers={TOKEN_HEADER: "zly-token"}
    )
    assert response.status_code == 401


def test_missing_token_does_not_call_engine(client: TestClient, engine: FakeEngine) -> None:
    client.post("/chat", json={"message": "cześć"})
    assert engine.calls == []


def test_empty_token_rejected_at_build(
    runner: FridayRunner, store: TaskStore, inbox: InboxStore, usage: UsageLog
) -> None:
    with pytest.raises(ValueError):
        create_app(
            FakeEngine(),
            runner,
            store,
            inbox,
            usage,
            EventLog(usage.path.parent),
            ConversationLog(usage.path.parent),
            NO_REPORTS,
            "",
        )


# --- /chat ---


def test_chat_new_conversation(client: TestClient, engine: FakeEngine) -> None:
    response = client.post("/chat", json={"message": "Cześć"}, headers=AUTH)
    assert response.status_code == 200
    assert response.json() == {"session_id": "sesja-1", "text": "Dzień dobry.", "outcome": "ok"}
    assert engine.calls == [("Cześć", None)]


def test_chat_continues_session(client: TestClient, engine: FakeEngine) -> None:
    client.post("/chat", json={"message": "Dalej", "session_id": "sesja-1"}, headers=AUTH)
    assert engine.calls == [("Dalej", "sesja-1")]


def test_chat_passes_error_outcome(
    runner: FridayRunner, store: TaskStore, inbox: InboxStore, usage: UsageLog
) -> None:
    reply = Reply(session_id=None, text="Wyczerpałem limit.", outcome="rate_limit")
    client = TestClient(
        create_app(
            FakeEngine(reply),
            runner,
            store,
            inbox,
            usage,
            EventLog(usage.path.parent),
            ConversationLog(usage.path.parent),
            NO_REPORTS,
            TOKEN,
        )
    )
    body = client.post("/chat", json={"message": "x"}, headers=AUTH).json()
    assert body == {"session_id": None, "text": "Wyczerpałem limit.", "outcome": "rate_limit"}


@pytest.mark.parametrize("payload", [{}, {"message": ""}, {"message": 5}])
def test_chat_invalid_body_is_422(
    client: TestClient, engine: FakeEngine, payload: dict[str, object]
) -> None:
    assert client.post("/chat", json=payload, headers=AUTH).status_code == 422
    assert engine.calls == []


@pytest.mark.parametrize(
    ("body", "source"),
    [
        ({}, "cli"),
        ({"source": "voice"}, "voice"),
        ({"source": "telegram"}, "telegram"),
        ({"source": "app"}, "app"),
    ],
)
def test_chat_turn_is_recorded(
    client: TestClient, usage: UsageLog, body: dict[str, str], source: str
) -> None:
    client.post("/chat", json={"message": "Cześć", **body}, headers=AUTH)
    [path] = (usage.path.parent / "conversations").iterdir()
    [entry] = read_jsonl(path)
    del entry["time"]
    assert entry == {
        "source": source,
        "session_id": "sesja-1",
        "question": "Cześć",
        "answer": "Dzień dobry.",
        "outcome": "ok",
    }


def test_chat_unknown_source_is_422(client: TestClient, engine: FakeEngine) -> None:
    body = {"message": "Cześć", "source": "inne"}
    assert client.post("/chat", json=body, headers=AUTH).status_code == 422
    assert engine.calls == []


@pytest.mark.parametrize(
    ("body", "mode"), [({}, "text"), ({"mode": "text"}, "text"), ({"mode": "voice"}, "voice")]
)
def test_chat_mode_goes_to_engine(
    client: TestClient, engine: FakeEngine, body: dict[str, str], mode: str
) -> None:
    client.post("/chat", json={"message": "Cześć", **body}, headers=AUTH)
    assert engine.calls == [("Cześć", None)]
    assert engine.modes == [mode]


def test_chat_unknown_mode_is_422(client: TestClient, engine: FakeEngine) -> None:
    body = {"message": "Cześć", "mode": "inne"}
    assert client.post("/chat", json=body, headers=AUTH).status_code == 422
    assert engine.calls == []


def test_chat_answers_when_turn_cannot_be_saved(client: TestClient, usage: UsageLog) -> None:
    usage.path.parent.mkdir()
    (usage.path.parent / "conversations").write_text("plik zamiast katalogu", encoding="utf-8")
    response = client.post("/chat", json={"message": "Cześć"}, headers=AUTH)
    assert response.json()["text"] == "Dzień dobry."


# --- /tasks ---


def test_tasks_empty(client: TestClient) -> None:
    response = client.get("/tasks", headers=AUTH)
    assert response.status_code == 200
    assert response.json() == []


def test_tasks_list(client: TestClient, store: TaskStore) -> None:
    task_id = _create(store)
    assert client.get("/tasks", headers=AUTH).json() == [
        {
            "id": task_id,
            "title": "Napisać testy",
            "status": "todo",
            "agent": "friday",
            "priority": "normal",
            "created": "2026-12-22",
            "updated": "2026-12-22",
        }
    ]


def test_tasks_filter_by_status(client: TestClient, store: TaskStore) -> None:
    first = _create(store, "Pierwsze")
    second = _create(store, "Drugie")
    store.update_status(second, "blocked")
    todo = client.get("/tasks", params={"status": "todo"}, headers=AUTH).json()
    blocked = client.get("/tasks", params={"status": "blocked"}, headers=AUTH).json()
    assert [task["id"] for task in todo] == [first]
    assert [task["id"] for task in blocked] == [second]


def test_tasks_unknown_status_is_400(client: TestClient) -> None:
    response = client.get("/tasks", params={"status": "zrobione"}, headers=AUTH)
    assert response.status_code == 400
    assert "Nieznany status" in response.json()["detail"]


def test_task_detail(client: TestClient, store: TaskStore) -> None:
    task_id = _create(store)
    body = client.get(f"/tasks/{task_id}", headers=AUTH).json()
    assert body["id"] == task_id
    assert body["goal"] == "Cel zadania."
    assert body["criteria"] == "- testy przechodzą"
    assert body["notes"] == ""
    assert "utworzono zadanie" in body["log"]


@pytest.mark.parametrize("task_id", ["T-0099", "nieznane"])
def test_task_detail_not_found_is_404(client: TestClient, task_id: str) -> None:
    response = client.get(f"/tasks/{task_id}", headers=AUTH)
    assert response.status_code == 404
    assert task_id in response.json()["detail"]


def test_broken_task_note_is_500(client: TestClient, store: TaskStore) -> None:
    task_id = _create(store)
    (store.active_dir / f"{task_id}.md").write_text("bez frontmattera\n", encoding="utf-8")
    response = client.get(f"/tasks/{task_id}", headers=AUTH)
    assert response.status_code == 500
    assert "Uszkodzona notatka" in response.json()["detail"]


# --- /tasks/{id}/run ---


def test_run_task(client: TestClient, store: TaskStore) -> None:
    task_id = _create(store)
    response = client.post(f"/tasks/{task_id}/run", headers=AUTH)
    assert response.status_code == 202
    accepted = response.json()
    run_id = accepted["run_id"]
    assert accepted == {"run_id": run_id, "task_id": task_id, "position": 0}
    assert _wait_until_idle(client)["finished"] == [
        {
            "run_id": run_id,
            "task_id": task_id,
            "status": "review",
            "outcome": "ok",
            "text": "Zrobione.",
        }
    ]
    assert store.get(task_id).status == "review"


def test_run_task_not_found_is_404(client: TestClient) -> None:
    response = client.post("/tasks/T-0042/run", headers=AUTH)
    assert response.status_code == 404
    assert "T-0042" in response.json()["detail"]


def test_run_task_not_todo_is_409(client: TestClient, store: TaskStore) -> None:
    task_id = _create(store)
    store.claim(task_id)
    response = client.post(f"/tasks/{task_id}/run", headers=AUTH)
    assert response.status_code == 409
    assert "in_progress" in response.json()["detail"]


def test_run_task_broken_note_is_500(client: TestClient, store: TaskStore) -> None:
    store.active_dir.mkdir(parents=True)
    (store.active_dir / "T-0001.md").write_text("bez frontmattera", encoding="utf-8")
    response = client.post("/tasks/T-0001/run", headers=AUTH)
    assert response.status_code == 500
    assert "Uszkodzona notatka" in response.json()["detail"]


# --- /inbox ---

TASK_PROPOSAL = """# Eksport do PDF

## Cel

Raport jako PDF.

## Kryteria ukończenia

- testy przechodzą

## Notatki

Bez nowych zależności."""
DELEGATE_PROPOSAL = TASK_PROPOSAL.replace("\n\n", "\n\nAgent: friday\n\n", 1)


def test_inbox_list_and_filter(client: TestClient, inbox: InboxStore) -> None:
    assert client.get("/inbox", headers=AUTH).json() == []
    inbox.create("other", "Pierwsza")
    inbox.create("other", "Druga")
    inbox.reject("P-0001")
    everything = client.get("/inbox", headers=AUTH).json()
    pending = client.get("/inbox", params={"status": "pending"}, headers=AUTH).json()
    assert [item["id"] for item in everything] == ["P-0001", "P-0002"]
    assert pending == [
        {
            "id": "P-0002",
            "type": "other",
            "status": "pending",
            "created": "2026-12-22T10:30:00",
            "decided": None,
            "content": "Druga",
        }
    ]


def test_inbox_unknown_status_is_400(client: TestClient) -> None:
    response = client.get("/inbox", params={"status": "nowe"}, headers=AUTH)
    assert response.status_code == 400
    assert "pending, approved, rejected" in response.json()["detail"]


def test_inbox_detail_includes_archive(client: TestClient, inbox: InboxStore) -> None:
    inbox.create("other", "Treść")
    inbox.approve("P-0001")
    body = client.get("/inbox/P-0001", headers=AUTH).json()
    assert (body["status"], body["content"]) == ("approved", "Treść")
    assert body["decided"] == "2026-12-22T10:30:00"


INBOX_CALLS = [("get", ""), ("post", "/approve"), ("post", "/reject")]


@pytest.mark.parametrize(("method", "suffix"), INBOX_CALLS)
@pytest.mark.parametrize("proposal_id", ["P-0099", "nieznane"])
def test_unknown_proposal_is_404(
    client: TestClient, method: str, suffix: str, proposal_id: str
) -> None:
    response = client.request(method, f"/inbox/{proposal_id}{suffix}", headers=AUTH)
    assert response.status_code == 404
    assert response.json()["detail"] == f"Nie ma propozycji {proposal_id}."


@pytest.mark.parametrize(("method", "suffix"), INBOX_CALLS)
def test_broken_proposal_is_500(
    client: TestClient, inbox: InboxStore, method: str, suffix: str
) -> None:
    inbox.inbox_dir.mkdir(parents=True)
    (inbox.inbox_dir / "P-0001.md").write_text("bez frontmattera", encoding="utf-8")
    response = client.request(method, f"/inbox/P-0001{suffix}", headers=AUTH)
    assert response.status_code == 500
    assert "Uszkodzona notatka propozycji" in response.json()["detail"]


def test_approve_task_creates_todo_task(
    client: TestClient, inbox: InboxStore, store: TaskStore
) -> None:
    inbox.create("task", TASK_PROPOSAL)
    response = client.post("/inbox/P-0001/approve", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert (body["proposal"]["status"], body["run"]) == ("approved", None)
    assert (body["task"]["id"], body["task"]["status"]) == ("T-0001", "todo")
    task = store.get("T-0001")
    assert (task.title, task.goal) == ("Eksport do PDF", "Raport jako PDF.")
    assert (task.criteria, task.notes) == ("- testy przechodzą", "Bez nowych zależności.")
    assert inbox.get("P-0001").status == "approved"


def test_approve_other_only_records_decision(
    client: TestClient, inbox: InboxStore, store: TaskStore
) -> None:
    inbox.create("other", "Zmienić godzinę raportu")
    body = client.post("/inbox/P-0001/approve", headers=AUTH).json()
    assert body["proposal"]["status"] == "approved"
    assert (body["task"], body["run"]) == (None, None)
    assert store.list() == []


def test_reject_has_no_side_effects(
    client: TestClient, inbox: InboxStore, store: TaskStore
) -> None:
    inbox.create("task", TASK_PROPOSAL)
    response = client.post("/inbox/P-0001/reject", headers=AUTH)
    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert store.list() == []


@pytest.mark.parametrize("first", ["approve", "reject"])
@pytest.mark.parametrize("second", ["approve", "reject"])
def test_second_decision_is_409_without_effect(
    client: TestClient, inbox: InboxStore, store: TaskStore, first: str, second: str
) -> None:
    inbox.create("task", TASK_PROPOSAL)
    assert client.post(f"/inbox/P-0001/{first}", headers=AUTH).status_code == 200
    before = store.list()
    response = client.post(f"/inbox/P-0001/{second}", headers=AUTH)
    assert response.status_code == 409
    assert "ma już decyzję" in response.json()["detail"]
    assert store.list() == before


@pytest.mark.parametrize(
    ("proposal_type", "content", "message"),
    [
        ("task", "Bez nagłówka", "# Tytuł"),
        ("task", "# Tytuł\n\n## Cel\n\nCoś", "Kryteria ukończenia"),
        ("run", "Uruchom coś", "T-0001"),
        ("delegate", TASK_PROPOSAL, "Agent: nazwa"),
        ("delegate", DELEGATE_PROPOSAL.replace("friday", "zenon"), "Nieznany agent 'zenon'"),
        ("delegate", "# Tytuł\n\nAgent: friday\n\n## Cel\n\nCoś", "Kryteria ukończenia"),
    ],
)
def test_approve_unusable_content_stays_pending(
    client: TestClient,
    inbox: InboxStore,
    store: TaskStore,
    proposal_type: str,
    content: str,
    message: str,
) -> None:
    inbox.create(proposal_type, content)
    response = client.post("/inbox/P-0001/approve", headers=AUTH)
    assert response.status_code == 409
    assert message in response.json()["detail"]
    assert inbox.get("P-0001").status == "pending"
    assert store.list() == []


def test_approve_run_starts_task(client: TestClient, inbox: InboxStore, store: TaskStore) -> None:
    task_id = _create(store)
    inbox.create("run", f"{task_id} — napisać testy")
    response = client.post("/inbox/P-0001/approve", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["proposal"]["status"] == "approved"
    assert body["task"] is None
    assert (body["run"]["task_id"], body["run"]["position"]) == (task_id, 0)
    [finished] = _wait_until_idle(client)["finished"]
    assert (finished["run_id"], finished["status"]) == (body["run"]["run_id"], "review")
    assert store.get(task_id).status == "review"


def test_approve_delegate_creates_and_starts_task(
    client: TestClient, inbox: InboxStore, store: TaskStore
) -> None:
    inbox.create("delegate", DELEGATE_PROPOSAL)
    response = client.post("/inbox/P-0001/approve", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["proposal"]["status"] == "approved"
    assert (body["task"]["id"], body["task"]["agent"]) == ("T-0001", "friday")
    assert (body["run"]["task_id"], body["run"]["position"]) == ("T-0001", 0)
    [finished] = _wait_until_idle(client)["finished"]
    assert (finished["run_id"], finished["status"]) == (body["run"]["run_id"], "review")
    task = store.get("T-0001")
    assert (task.title, task.goal) == ("Eksport do PDF", "Raport jako PDF.")
    assert (task.criteria, task.notes) == ("- testy przechodzą", "Bez nowych zależności.")


def test_reject_delegate_has_no_side_effects(
    client: TestClient, inbox: InboxStore, store: TaskStore
) -> None:
    inbox.create("delegate", DELEGATE_PROPOSAL)
    response = client.post("/inbox/P-0001/reject", headers=AUTH)
    assert (response.status_code, response.json()["status"]) == (200, "rejected")
    assert store.list() == []
    state = client.get("/runner", headers=AUTH).json()
    assert (state["current"], state["queue"], state["finished"]) == (None, [], [])


def test_approve_run_of_missing_task_stays_pending(client: TestClient, inbox: InboxStore) -> None:
    inbox.create("run", "T-0042")
    response = client.post("/inbox/P-0001/approve", headers=AUTH)
    assert response.status_code == 404
    assert response.json()["detail"] == "Nie ma zadania T-0042."
    assert inbox.get("P-0001").status == "pending"


def test_approve_run_of_task_not_todo_stays_pending(
    client: TestClient, inbox: InboxStore, store: TaskStore
) -> None:
    task_id = _create(store)
    store.claim(task_id)
    inbox.create("run", task_id)
    response = client.post("/inbox/P-0001/approve", headers=AUTH)
    assert response.status_code == 409
    assert "in_progress" in response.json()["detail"]
    assert inbox.get("P-0001").status == "pending"


# --- /tasks/{id}/unblock ---


def test_unblock_task(client: TestClient, store: TaskStore) -> None:
    task_id = _create(store)
    store.update_status(task_id, "blocked")
    response = client.post(f"/tasks/{task_id}/unblock", headers=AUTH)
    assert response.status_code == 200
    assert (response.json()["id"], response.json()["status"]) == (task_id, "todo")
    assert store.get(task_id).status == "todo"


def test_unblock_task_not_blocked_is_409(client: TestClient, store: TaskStore) -> None:
    task_id = _create(store)
    response = client.post(f"/tasks/{task_id}/unblock", headers=AUTH)
    assert response.status_code == 409
    assert "wymagany 'blocked'" in response.json()["detail"]


def test_unblock_unknown_task_is_404(client: TestClient) -> None:
    response = client.post("/tasks/T-0042/unblock", headers=AUTH)
    assert response.status_code == 404
    assert response.json()["detail"] == "Nie ma zadania T-0042."


# --- /usage ---


def test_usage_empty(client: TestClient) -> None:
    assert client.get("/usage", headers=AUTH).json() == {
        "calls": 0,
        "by_outcome": {},
        "entries": [],
    }


def test_usage_entries_and_summary(client: TestClient, usage: UsageLog) -> None:
    usage.record("jarvis", 100, "ok", session_id="s1")
    usage.record("jarvis", 50, "ok", session_id="s1")
    usage.record("jarvis", 10, "rate_limit")
    body = client.get("/usage", headers=AUTH).json()
    assert body["calls"] == 3
    assert body["by_outcome"] == {"ok": 2, "rate_limit": 1}
    assert [entry["duration_ms"] for entry in body["entries"]] == [100, 50, 10]


def test_recent_usage(client: TestClient, usage: UsageLog) -> None:
    usage.record("jarvis", 100, "ok")
    counts = {"calls": 1, "by_component": {"jarvis": 1}, "by_outcome": {"ok": 1}}
    response = client.get("/usage/recent", headers=AUTH)
    assert response.json() == {"today": counts, "week": counts}


# --- start usługi ---


def _settings(tmp_path: Path, token: str | None) -> Settings:
    environ = {"JARVIS_VAULT_DIR": str(tmp_path / "vault"), "JARVIS_LOG_DIR": str(tmp_path)}
    if token is not None:
        environ["JARVIS_LOCAL_TOKEN"] = token
    return load_settings(environ, env_file=None)


def test_build_app_requires_local_token(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as info:
        build_app(_settings(tmp_path, None))
    assert "JARVIS_LOCAL_TOKEN" in str(info.value.code)


def test_build_app_with_token(tmp_path: Path) -> None:
    client = TestClient(build_app(_settings(tmp_path, TOKEN)))
    assert client.get("/health").status_code == 200
    assert client.get("/tasks", headers=AUTH).json() == []
    assert client.get("/tasks").status_code == 401


def test_build_app_shares_one_inbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Blokada Inboxu jest w pamięci, więc narzędzia Jarvisa i API muszą mieć ten sam obiekt."""
    engine_inbox: list[object] = []
    app_inbox: list[object] = []
    monkeypatch.setattr(
        api, "ConversationEngine", lambda store, inbox, *args, **kw: engine_inbox.append(inbox)
    )
    monkeypatch.setattr(api, "create_app", lambda *args: app_inbox.append(args[3]))
    build_app(_settings(tmp_path, TOKEN))
    assert isinstance(app_inbox[0], InboxStore)
    assert engine_inbox[0] is app_inbox[0]


def test_chat_model_reaches_only_conversation_engine(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    built: list[Any] = []
    monkeypatch.setattr(api, "create_app", lambda *args: built.extend(args))
    build_app(
        load_settings(
            {
                "JARVIS_VAULT_DIR": str(tmp_path / "vault"),
                "JARVIS_LOG_DIR": str(tmp_path / "logs"),
                "JARVIS_PRIVATE_DIR": str(tmp_path / "private"),
                "FRIDAY_WORKDIR": str(tmp_path / "repo"),
                "JARVIS_LOCAL_TOKEN": TOKEN,
                "JARVIS_CHAT_MODEL": "haiku",
            },
            env_file=None,
        )
    )
    engine, runner, store = built[:3]
    models: dict[str, set[str | None]] = {"friday": set(), "reviewer": set()}

    def recording(name: str) -> Any:
        def fake(*, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[object]:
            models[name].add(options.model)
            return friday_query(prompt=prompt, options=options)

        return fake

    runner._check_fn = lambda *args: None
    runner._query = recording("friday")
    runner.reviewer._query = recording("reviewer")
    asyncio.run(runner.run(store.create("Zadanie").id))  # brak werdyktu → bez commita

    assert engine.options().model == "haiku"
    assert models == {"friday": {None}, "reviewer": {None}}


def test_events_list_finished_tasks(client: TestClient, store: TaskStore) -> None:
    assert client.get("/events", headers=AUTH).json() == {"last": 0, "events": []}
    for title in ("Pierwsze", "Drugie"):
        client.post(f"/tasks/{_create(store, title)}/run", headers=AUTH)
    _wait_until_idle(client)

    reply = client.get("/events", params={"after": 1}, headers=AUTH).json()
    assert reply["last"] == 2
    [event] = reply["events"]
    assert (event["id"], event["task_id"], event["title"]) == (2, "T-0002", "Drugie")
    assert (event["status"], event["summary"]) == ("review", "Zrobione.")
    assert client.get("/events", params={"after": -1}, headers=AUTH).status_code == 422


def test_serve_reports_task_interrupted_by_restart(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = TaskStore(tmp_path / "vault")
    store.claim(_create(store))
    settings = replace(_settings(tmp_path, TOKEN), vault_dir=tmp_path / "vault")
    replies: list[dict[str, Any]] = []
    monkeypatch.setattr(api, "ensure_subscription_only", lambda: None)
    monkeypatch.setattr(api, "load_settings", lambda: settings)
    monkeypatch.setattr(api, "setup_logging", lambda *args: None)
    monkeypatch.setattr(api, "ensure_port_free", lambda *args: None)
    monkeypatch.setattr(
        api.uvicorn,
        "run",
        lambda app, **kwargs: replies.append(TestClient(app).get("/events", headers=AUTH).json()),
    )
    api.serve()
    [event] = replies[0]["events"]
    assert (event["task_id"], event["status"]) == ("T-0001", "blocked")
    assert event["summary"] == api.RESTART_TEXT


def test_serve_checks_api_key_first(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> None:
        raise SystemExit("klucz API")

    def must_not_run(*args: object, **kwargs: object) -> None:
        raise AssertionError("uvicorn nie powinien wystartować")

    monkeypatch.setattr(api, "ensure_subscription_only", refuse)
    monkeypatch.setattr(api.uvicorn, "run", must_not_run)
    with pytest.raises(SystemExit, match="klucz API"):
        api.serve()


def test_serve_runs_uvicorn_on_configured_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(api, "ensure_subscription_only", lambda: None)
    monkeypatch.setattr(api, "load_settings", lambda: _settings(tmp_path, TOKEN))
    monkeypatch.setattr(api, "setup_logging", lambda *args: None)
    monkeypatch.setattr(api, "ensure_port_free", lambda *args: None)  # port może być zajęty
    monkeypatch.setattr(api.uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    api.serve()
    assert calls == [
        {
            "host": "127.0.0.1",
            "port": 8765,
            "timeout_graceful_shutdown": api.SHUTDOWN_TIMEOUT_S,
        }
    ]


def test_shutdown_cancels_running_task(tmp_path: Path) -> None:
    """Prawdziwy uvicorn: 202 od razu, a zatrzymanie usługi anuluje pracę w tle."""
    events: list[str] = []

    class EndlessRunner:
        def check(self, task_id: str, repo: bool = True) -> None:
            pass

        def check_repo(self) -> None:
            pass

        async def run(self, task_id: str) -> RunResult:
            events.append("start")
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                events.append("cancelled")
                raise
            raise AssertionError("praca nie powinna się skończyć")

    app = create_app(
        FakeEngine(),
        EndlessRunner(),
        TaskStore(tmp_path / "vault"),
        InboxStore(tmp_path / "vault"),
        UsageLog(tmp_path),
        EventLog(tmp_path),
        ConversationLog(tmp_path),
        NO_REPORTS,
        TOKEN,
    )
    config = uvicorn.Config(
        app, host="127.0.0.1", port=0, log_config=None, timeout_graceful_shutdown=1
    )

    async def scenario() -> None:
        server = uvicorn.Server(config)
        serving = asyncio.create_task(server.serve())
        async with asyncio.timeout(15):
            while not server.started:
                await asyncio.sleep(0.01)
            port = server.servers[0].sockets[0].getsockname()[1]
            async with httpx.AsyncClient(headers=AUTH) as client:
                url = f"http://127.0.0.1:{port}/tasks/T-0001/run"
                assert (await client.post(url, timeout=5)).status_code == 202
                while not events:
                    await asyncio.sleep(0.01)
                server.should_exit = True
                await serving
                assert events == ["start", "cancelled"]  # przed końcem pętli zdarzeń

    asyncio.run(scenario())
    assert events == ["start", "cancelled"]


def test_serve_warns_about_claude_settings_but_starts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    claude_settings: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    claude_settings.write_text(
        '{"apiKeyHelper": "x", "env": {"CLAUDE_CODE_USE_FOUNDRY": "1"}}', encoding="utf-8"
    )
    started: list[object] = []
    monkeypatch.setattr(api, "ensure_subscription_only", lambda: None)
    monkeypatch.setattr(api, "load_settings", lambda: _settings(tmp_path, TOKEN))
    monkeypatch.setattr(api, "setup_logging", lambda *args: None)
    monkeypatch.setattr(api, "ensure_port_free", lambda *args: None)
    monkeypatch.setattr(api.uvicorn, "run", lambda app, **kwargs: started.append(app))
    api.serve()
    assert len(started) == 1
    printed = capsys.readouterr().err
    for name in ("apiKeyHelper", "CLAUDE_CODE_USE_FOUNDRY"):
        assert name in printed
        assert name in caplog.text


def test_serve_recovers_abandoned_tasks_before_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = TaskStore(tmp_path / "vault")
    task_id = _create(store)
    store.claim(task_id)
    seen: list[str] = []
    monkeypatch.setattr(api, "ensure_subscription_only", lambda: None)
    monkeypatch.setattr(api, "load_settings", lambda: _settings(tmp_path, TOKEN))
    monkeypatch.setattr(api, "setup_logging", lambda *args: None)
    monkeypatch.setattr(api, "ensure_port_free", lambda *args: None)
    monkeypatch.setattr(
        api.uvicorn, "run", lambda app, **kwargs: seen.append(store.get(task_id).status)
    )
    api.serve()
    assert seen == ["blocked"]


def test_second_serve_does_not_touch_running_task(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    store = TaskStore(tmp_path / "vault")
    task_id = _create(store)
    before = store.claim(task_id)
    monkeypatch.setattr(api, "ensure_subscription_only", lambda: None)
    monkeypatch.setattr(api, "setup_logging", lambda *args: None)
    with socket.create_server(("127.0.0.1", 0)) as running:
        settings = replace(_settings(tmp_path, TOKEN), port=running.getsockname()[1])
        monkeypatch.setattr(api, "load_settings", lambda: settings)
        with pytest.raises(SystemExit, match="już działa"):
            api.serve()
    assert store.get(task_id) == before


def test_free_port_is_accepted() -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
    api.ensure_port_free("127.0.0.1", port)


def test_build_app_hides_env_values_in_conversations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = replace(_settings(tmp_path, TOKEN), secret_values=frozenset({"kotek"}))
    monkeypatch.setattr(api, "ConversationEngine", lambda *args, **kwargs: FakeEngine())
    client = TestClient(build_app(settings))
    client.post("/chat", json={"message": "to kotek"}, headers=AUTH)
    [path] = (settings.log_dir / "conversations").iterdir()
    [entry] = read_jsonl(path)
    assert entry["question"] == f"to {HIDDEN}"


def test_serve_removes_old_conversations(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings = _settings(tmp_path, TOKEN)
    folder = settings.log_dir / "conversations"
    folder.mkdir(parents=True)
    today = f"{datetime.now().date().isoformat()}.jsonl"
    for name in ("2020-01-01.jsonl", today):
        (folder / name).write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(api, "ensure_subscription_only", lambda: None)
    monkeypatch.setattr(api, "load_settings", lambda: settings)
    monkeypatch.setattr(api, "setup_logging", lambda *args: None)
    monkeypatch.setattr(api, "ensure_port_free", lambda *args: None)
    monkeypatch.setattr(api.uvicorn, "run", lambda app, **kwargs: None)
    api.serve()
    assert [path.name for path in folder.iterdir()] == [today]
