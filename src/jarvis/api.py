"""Usługa HTTP Jarvisa (FastAPI): rozmowa, zadania, Inbox, Friday i licznik, tylko 127.0.0.1."""

from __future__ import annotations

import logging
import secrets
import socket
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict
from typing import Annotated, Any, Protocol

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from jarvis.config import ConfigError, Settings, load_settings
from jarvis.engine import ConversationEngine, Reply
from jarvis.friday import FridayRunner, RunRefusedError, RunResult
from jarvis.guard import claude_settings_warnings, ensure_subscription_only
from jarvis.inbox import (
    PROPOSAL_STATUSES,
    InboxStore,
    Proposal,
    ProposalContentError,
    ProposalDecidedError,
    ProposalFormatError,
    ProposalNotFoundError,
    parse_run_target,
    parse_task_draft,
)
from jarvis.log import setup_logging
from jarvis.review import Reviewer
from jarvis.tasks import (
    STATUSES,
    InvalidTransitionError,
    Task,
    TaskClaimError,
    TaskFormatError,
    TaskNotFoundError,
    TaskStore,
)
from jarvis.usage import UsageLog

TOKEN_HEADER = "X-Jarvis-Token"
UNAUTHORIZED_TEXT = f"Brak lub błędny token w nagłówku {TOKEN_HEADER}."
MISSING_TOKEN_TEXT = (
    "Brak JARVIS_LOCAL_TOKEN. Ustaw w pliku .env długi losowy ciąg, zanim uruchomisz usługę."
)
PORT_BUSY_TEXT = (
    "Nie można nasłuchiwać na {host}:{port} ({error}). "
    "Jarvis prawdopodobnie już działa albo port zajmuje inny program."
)

# Tyle sekund po Ctrl+C mają trwające żądania; potem są anulowane, a zadanie Fridaya dostaje
# `blocked`. Bez limitu otwarte połączenie `jarvis run` nie pozwala zamknąć usługi.
SHUTDOWN_TIMEOUT_S = 5

logger = logging.getLogger(__name__)


class ChatEngine(Protocol):
    """To, czego usługa potrzebuje od silnika rozmowy (w testach atrapa)."""

    async def chat(self, message: str, session_id: str | None = None) -> Reply:
        """Odpowiedz na wiadomość w nowej albo kontynuowanej rozmowie."""
        ...


class TaskRunner(Protocol):
    """To, czego usługa potrzebuje od runnera Fridaya (w testach atrapa)."""

    async def run(self, task_id: str, on_start: Callable[[], object] | None = None) -> RunResult:
        """Wykonaj zadanie i zwróć wynik; `on_start` jest wołane po zajęciu zadania."""
        ...


class ChatRequest(BaseModel):
    """Wiadomość użytkownika; `session_id` kontynuuje rozmowę."""

    message: str = Field(min_length=1)
    session_id: str | None = None


class ChatResponse(BaseModel):
    """Odpowiedź Jarvisa z identyfikatorem sesji i wynikiem wywołania."""

    session_id: str | None
    text: str
    outcome: str


def create_app(
    engine: ChatEngine,
    runner: TaskRunner,
    store: TaskStore,
    inbox: InboxStore,
    usage: UsageLog,
    token: str,
) -> FastAPI:
    """Zbuduj aplikację; wszystko poza `/health` wymaga nagłówka z `token`."""
    if not token:
        raise ValueError("Token usługi nie może być pusty.")
    app = FastAPI(title="Jarvis")

    @app.get("/health")
    def health() -> dict[str, str]:
        """Sprawdzenie, czy usługa działa (bez tokenu)."""
        return {"status": "ok"}

    app.include_router(_protected_router(engine, runner, store, inbox, usage, token))
    return app


def _protected_router(
    engine: ChatEngine,
    runner: TaskRunner,
    store: TaskStore,
    inbox: InboxStore,
    usage: UsageLog,
    token: str,
) -> APIRouter:
    """Endpointy wymagające tokenu."""

    def check_token(
        x_jarvis_token: Annotated[str | None, Header(alias=TOKEN_HEADER)] = None,
    ) -> None:
        if x_jarvis_token is None or not secrets.compare_digest(
            x_jarvis_token.encode(), token.encode()
        ):
            raise HTTPException(status_code=401, detail=UNAUTHORIZED_TEXT)

    router = APIRouter(dependencies=[Depends(check_token)])

    @router.post("/chat")
    async def chat(request: ChatRequest) -> ChatResponse:
        """Jedna tura rozmowy z Jarvisem."""
        reply = await engine.chat(request.message, request.session_id)
        return ChatResponse(session_id=reply.session_id, text=reply.text, outcome=reply.outcome)

    @router.get("/tasks")
    def list_tasks(status: Annotated[str | None, Query()] = None) -> list[dict[str, Any]]:
        """Lista zadań (bez treści sekcji), opcjonalnie o danym statusie."""
        if status is not None and status not in STATUSES:
            allowed = ", ".join(STATUSES)
            raise HTTPException(400, f"Nieznany status {status!r}. Dozwolone: {allowed}.")
        return [task_summary(task) for task in _store_call(store.list, status)]

    @router.get("/tasks/{task_id}")
    def show_task(task_id: str) -> dict[str, Any]:
        """Pełne zadanie z treścią sekcji."""
        try:
            task = _store_call(store.get, task_id)
        except TaskNotFoundError:
            raise HTTPException(404, f"Nie ma zadania {task_id}.") from None
        return task_detail(task)

    @router.post("/tasks/{task_id}/run")
    async def run_task(task_id: str) -> dict[str, Any]:
        """Uruchom Fridaya dla zadania `todo` i poczekaj na wynik (wywołuje tylko użytkownik)."""
        return asdict(await _run_call(runner, task_id))

    @router.post("/tasks/{task_id}/unblock")
    def unblock_task(task_id: str) -> dict[str, Any]:
        """Odblokuj zadanie (`blocked → todo`)."""
        try:
            task = _store_call(store.unblock, task_id)
        except TaskNotFoundError:
            raise HTTPException(404, f"Nie ma zadania {task_id}.") from None
        except (InvalidTransitionError, TaskClaimError) as exc:
            raise HTTPException(409, str(exc)) from None
        return task_summary(task)

    @router.get("/inbox")
    def list_inbox(status: Annotated[str | None, Query()] = None) -> list[dict[str, Any]]:
        """Lista propozycji z treścią, opcjonalnie o danym statusie."""
        if status is not None and status not in PROPOSAL_STATUSES:
            allowed = ", ".join(PROPOSAL_STATUSES)
            raise HTTPException(400, f"Nieznany status {status!r}. Dozwolone: {allowed}.")
        return [proposal_detail(proposal) for proposal in inbox.list(status)]

    @router.get("/inbox/{proposal_id}")
    def show_proposal(proposal_id: str) -> dict[str, Any]:
        """Jedna propozycja, także z archiwum."""
        return proposal_detail(_inbox_call(inbox.get, proposal_id))

    # Obie decyzje są `async` i do ostatniego zapisu nie oddają pętli zdarzeń, więc równoczesne
    # kliknięcia nie utworzą dwóch zadań ani nie odrzucą propozycji w trakcie zatwierdzania.
    @router.post("/inbox/{proposal_id}/approve")
    async def approve_proposal(proposal_id: str) -> dict[str, Any]:
        """Zatwierdź propozycję: `task` tworzy zadanie, `run` uruchamia je i czeka na wynik.

        Gdy skutku nie da się wykonać (np. brudne repo), propozycja zostaje `pending`.
        """
        return await _approve(inbox, store, runner, proposal_id)

    @router.post("/inbox/{proposal_id}/reject")
    async def reject_proposal(proposal_id: str) -> dict[str, Any]:
        """Odrzuć propozycję."""
        return proposal_detail(_inbox_call(inbox.reject, proposal_id))

    @router.get("/usage")
    def get_usage() -> dict[str, Any]:
        """Wpisy licznika wywołań modelu i podsumowanie według wyniku."""
        return usage_summary(usage.read())

    return router


def _store_call(method: Any, arg: str | None) -> Any:
    """Wywołaj metodę `TaskStore`; uszkodzona notatka → 500 z komunikatem po polsku."""
    try:
        return method(arg)
    except TaskFormatError as exc:
        raise HTTPException(500, f"Uszkodzona notatka zadania: {exc}") from None


async def _run_call(
    runner: TaskRunner, task_id: str, on_start: Callable[[], object] | None = None
) -> RunResult:
    """Uruchom zadanie; brak zadania → 404, odmowa → 409, uszkodzona notatka → 500."""
    try:
        return await runner.run(task_id, on_start)
    except TaskNotFoundError:
        raise HTTPException(404, f"Nie ma zadania {task_id}.") from None
    except (TaskClaimError, RunRefusedError) as exc:
        raise HTTPException(409, str(exc)) from None
    except TaskFormatError as exc:
        raise HTTPException(500, f"Uszkodzona notatka zadania: {exc}") from None


def _inbox_call(method: Callable[[str], Proposal], proposal_id: str) -> Proposal:
    """Wywołaj metodę `InboxStore`; brak → 404, już rozstrzygnięta → 409, uszkodzona → 500."""
    try:
        return method(proposal_id)
    except ProposalNotFoundError:
        raise HTTPException(404, f"Nie ma propozycji {proposal_id}.") from None
    except ProposalDecidedError as exc:
        raise HTTPException(409, str(exc)) from None
    except ProposalFormatError as exc:
        raise HTTPException(500, f"Uszkodzona notatka propozycji: {exc}") from None


async def _approve(
    inbox: InboxStore, store: TaskStore, runner: TaskRunner, proposal_id: str
) -> dict[str, Any]:
    """Wykonaj skutek propozycji i zapisz zatwierdzenie; zwraca propozycję, zadanie i wynik."""
    proposal = _inbox_call(inbox.get, proposal_id)
    task: Task | None = None
    result: RunResult | None = None
    if proposal.status != "pending" or proposal.type == "other":
        _inbox_call(inbox.approve, proposal_id)  # rozstrzygnięta wcześniej → 409
    elif proposal.type == "task":
        task = _create_proposed_task(store, proposal)
        _inbox_call(inbox.approve, proposal_id)
    else:
        try:
            task_id = parse_run_target(proposal.content)
        except ProposalContentError as exc:
            raise HTTPException(409, str(exc)) from None
        result = await _run_call(runner, task_id, lambda: inbox.approve(proposal_id))
    return {
        "proposal": proposal_detail(_inbox_call(inbox.get, proposal_id)),
        "task": task_summary(task) if task else None,
        "run": asdict(result) if result else None,
    }


def _create_proposed_task(store: TaskStore, proposal: Proposal) -> Task:
    """Utwórz zadanie `todo` z propozycji; niepoprawna treść → 409."""
    try:
        draft = parse_task_draft(proposal.content)
        return store.create(draft.title, draft.goal, draft.criteria, draft.notes)
    except ValueError as exc:  # także ProposalContentError
        raise HTTPException(409, str(exc)) from None


def proposal_detail(proposal: Proposal) -> dict[str, Any]:
    """Pola propozycji i jej treść (czas jako `YYYY-MM-DDTHH:MM:SS`)."""
    decided = proposal.decided
    return {
        "id": proposal.id,
        "type": proposal.type,
        "status": proposal.status,
        "created": proposal.created.isoformat(timespec="seconds"),
        "decided": decided.isoformat(timespec="seconds") if decided else None,
        "content": proposal.content,
    }


def task_summary(task: Task) -> dict[str, Any]:
    """Pola frontmattera zadania (daty jako `YYYY-MM-DD`)."""
    return {
        "id": task.id,
        "title": task.title,
        "status": task.status,
        "agent": task.agent,
        "priority": task.priority,
        "created": task.created.isoformat(),
        "updated": task.updated.isoformat(),
    }


def task_detail(task: Task) -> dict[str, Any]:
    """Pola frontmattera i treść sekcji zadania."""
    return {
        **task_summary(task),
        "goal": task.goal,
        "criteria": task.criteria,
        "notes": task.notes,
        "log": task.log,
    }


def usage_summary(entries: list[dict[str, object]]) -> dict[str, Any]:
    """Liczba wywołań, liczba według `outcome` i same wpisy."""
    by_outcome = Counter(str(entry.get("outcome")) for entry in entries)
    return {"calls": len(entries), "by_outcome": dict(by_outcome), "entries": entries}


def build_app(settings: Settings) -> FastAPI:
    """Aplikacja z prawdziwym silnikiem, vaultem i licznikiem z `settings`.

    Brak `JARVIS_LOCAL_TOKEN` kończy program komunikatem po polsku.
    """
    if not settings.local_token:
        raise SystemExit(MISSING_TOKEN_TEXT)
    store = TaskStore(settings.vault_dir)
    inbox = InboxStore(settings.vault_dir)
    usage = UsageLog(settings.log_dir)
    engine = ConversationEngine(
        store, inbox, settings.private_dir, usage, model=settings.chat_model
    )
    reviewer = Reviewer(usage, settings.friday_workdir, settings.private_dir)
    runner = FridayRunner(
        store,
        usage,
        settings.friday_workdir,
        settings.private_dir,
        reviewer=reviewer,
        branch=settings.friday_branch,
    )
    return create_app(engine, runner, store, inbox, usage, settings.local_token)


def ensure_port_free(host: str, port: int) -> None:
    """Zakończ program komunikatem, gdy port jest zajęty (np. działa już druga usługa)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if sys.platform == "win32":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError as exc:
            raise SystemExit(PORT_BUSY_TEXT.format(host=host, port=port, error=exc)) from None


def serve() -> None:
    """Start usługi (`jarvis serve`): strażnik, konfiguracja, logi, porzucone zadania, uvicorn.

    Port jest sprawdzany przed odzyskiwaniem zadań, żeby druga, omyłkowo uruchomiona usługa nie
    zablokowała zadania, nad którym pracuje pierwsza.
    """
    ensure_subscription_only()
    try:
        settings = load_settings()
    except ConfigError as exc:
        raise SystemExit(str(exc)) from None
    app = build_app(settings)
    ensure_port_free(settings.host, settings.port)
    setup_logging(settings.log_dir, settings.log_level)
    for warning in claude_settings_warnings():
        logger.warning(warning)
        print(f"Ostrzeżenie: {warning}", file=sys.stderr)
    for task_id in TaskStore(settings.vault_dir).recover_abandoned():
        logger.warning("Zadanie %s przerwał restart usługi; status: blocked", task_id)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        timeout_graceful_shutdown=SHUTDOWN_TIMEOUT_S,
    )
