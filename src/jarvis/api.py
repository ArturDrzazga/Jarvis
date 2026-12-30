"""Usługa HTTP Jarvisa (FastAPI), tylko 127.0.0.1: rozmowa, zadania, Inbox, Friday, raporty."""

from __future__ import annotations

import asyncio
import logging
import secrets
import socket
import sys
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Protocol

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from jarvis.config import ConfigError, Settings, load_settings
from jarvis.conversations import ConversationLog, Source
from jarvis.decisions import DecisionLog
from jarvis.engine import ConversationEngine, Mode, Reply
from jarvis.events import EventLog
from jarvis.friday import FridayRunner, RunRefusedError
from jarvis.guard import claude_settings_warnings, ensure_subscription_only
from jarvis.inbox import (
    PROPOSAL_STATUSES,
    InboxStore,
    Proposal,
    ProposalContentError,
    ProposalDecidedError,
    ProposalFormatError,
    ProposalNotFoundError,
    TaskDraft,
    parse_delegation,
    parse_run_target,
    parse_task_draft,
)
from jarvis.limit_resume import LimitResumer
from jarvis.log import setup_logging
from jarvis.memory import Memory
from jarvis.preferences import JarvisPreferences
from jarvis.profile import ProfileReader
from jarvis.report_archive import ReportNotFoundError
from jarvis.report_base import ReportError, ReportRefusedError
from jarvis.report_schedule import ReportScheduler
from jarvis.reports import DailyReporter
from jarvis.review import Reviewer
from jarvis.runqueue import OUTCOME_INTERRUPTED, FinishedRun, RunQueue, TaskRunner
from jarvis.secret_filter import SecretFilter
from jarvis.tasks import (
    DEFAULT_AGENT,
    STATUSES,
    InvalidTransitionError,
    Task,
    TaskClaimError,
    TaskFormatError,
    TaskNotFoundError,
    TaskStore,
)
from jarvis.usage import UsageLog
from jarvis.webapp import WebApp

TOKEN_HEADER = "X-Jarvis-Token"
UNAUTHORIZED_TEXT = f"Brak lub błędny token w nagłówku {TOKEN_HEADER}."
MISSING_TOKEN_TEXT = (
    "Brak JARVIS_LOCAL_TOKEN. Ustaw w pliku .env długi losowy ciąg, zanim uruchomisz usługę."
)
PORT_BUSY_TEXT = (
    "Nie można nasłuchiwać na {host}:{port} ({error}). "
    "Jarvis prawdopodobnie już działa albo port zajmuje inny program."
)

RESTART_TEXT = "Usługa została przerwana w trakcie pracy."

# Tyle sekund po Ctrl+C mają trwające żądania (np. `/chat`); potem są anulowane. Zadanie Fridaya
# w tle przerywa dopiero `RunQueue.close`, które daje mu status `blocked`.
SHUTDOWN_TIMEOUT_S = 5

logger = logging.getLogger(__name__)


class ChatEngine(Protocol):
    """To, czego usługa potrzebuje od silnika rozmowy (w testach atrapa)."""

    async def chat(self, message: str, session_id: str | None = None, mode: Mode = "text") -> Reply:
        """Odpowiedz na wiadomość w nowej albo kontynuowanej rozmowie."""
        ...


class ChatRequest(BaseModel):
    """Wiadomość użytkownika.

    `session_id` kontynuuje rozmowę, `source` trafia do jej zapisu, a `mode` do silnika.
    """

    message: str = Field(min_length=1)
    session_id: str | None = None
    source: Source = "cli"
    mode: Mode = "text"


class ChatResponse(BaseModel):
    """Odpowiedź Jarvisa z identyfikatorem sesji i wynikiem wywołania."""

    session_id: str | None
    text: str
    outcome: str


class DailyReportRequest(BaseModel):
    """Dzień raportu; bez niego raport jest za dziś."""

    day: date | None = None


class MonthlyReportRequest(BaseModel):
    """Miesiąc raportu `YYYY-MM`; bez niego raport jest za poprzedni miesiąc."""

    month: str | None = Field(default=None, pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")


def create_app(
    engine: ChatEngine,
    runner: TaskRunner,
    store: TaskStore,
    inbox: InboxStore,
    usage: UsageLog,
    events: EventLog,
    conversations: ConversationLog,
    reports: DailyReporter,
    token: str,
    scheduler: ReportScheduler | None = None,
) -> FastAPI:
    """Zbuduj aplikację; endpointy poza `/health` wymagają nagłówka z `token`.

    Bez tokenu są też pliki `/app` i opis API z FastAPI (`/docs`, `/redoc`, `/openapi.json`).

    `scheduler` działa w tle od startu do zatrzymania usługi; `None` wyłącza raporty automatyczne.
    W tle działa też wznawianie zadań wstrzymanych przez limit (`LimitResumer`).
    """
    if not token:
        raise ValueError("Token usługi nie może być pusty.")

    def finished(run: FinishedRun) -> None:
        events.record_run(store, run.task_id, run.outcome, run.text)
        resumer.observe(run)

    queue = RunQueue(runner, on_finish=finished)
    resumer = LimitResumer(store, queue, events)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        watchers = [asyncio.create_task(resumer.watch())]
        if scheduler:
            watchers.append(asyncio.create_task(scheduler.watch()))
        yield
        for watcher in watchers:
            watcher.cancel()
        await asyncio.wait(watchers)
        await queue.close()

    app = FastAPI(title="Jarvis", lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, str]:
        """Sprawdzenie, czy usługa działa (bez tokenu)."""
        return {"status": "ok"}

    app.include_router(
        _protected_router(engine, queue, store, inbox, usage, events, conversations, reports, token)
    )
    app.mount("/app", WebApp(), name="app")
    return app


def _protected_router(
    engine: ChatEngine,
    queue: RunQueue,
    store: TaskStore,
    inbox: InboxStore,
    usage: UsageLog,
    events: EventLog,
    conversations: ConversationLog,
    reports: DailyReporter,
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
        reply = await engine.chat(request.message, request.session_id, request.mode)
        conversations.record(
            request.source, request.message, reply.text, reply.outcome, reply.session_id
        )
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

    @router.post("/tasks/{task_id}/run", status_code=202)
    async def run_task(task_id: str) -> dict[str, Any]:
        """Przekaż zadanie Fridayowi i nie czekaj na wynik (wywołuje tylko użytkownik)."""
        return _submit_run(queue, task_id)

    @router.get("/runner")
    async def runner_state() -> dict[str, Any]:
        """Bieżące zadanie Fridaya, czas trwania, kolejka i ostatnie wyniki."""
        return queue.state()

    @router.get("/events")
    async def list_events(after: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
        """Wyniki zadań i raporty dzienne o `id` większym niż `after`, i `id` ostatniego."""
        return {"last": events.last_id, "events": events.after(after)}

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
        """Zatwierdź propozycję: `task` tworzy zadanie, `run` uruchamia, `delegate` robi oba.

        Gdy skutku nie da się wykonać (np. brudne repo), propozycja zostaje `pending`.
        """
        return _approve(inbox, store, queue, proposal_id)

    @router.post("/inbox/{proposal_id}/reject")
    async def reject_proposal(proposal_id: str) -> dict[str, Any]:
        """Odrzuć propozycję."""
        return proposal_detail(_inbox_call(inbox.reject, proposal_id))

    @router.get("/usage")
    def get_usage() -> dict[str, Any]:
        """Wpisy licznika wywołań modelu i podsumowanie według wyniku."""
        return usage_summary(usage.read())

    @router.get("/usage/recent")
    def get_recent_usage() -> dict[str, Any]:
        """Liczby wywołań modelu z dziś i z ostatnich 7 dni, bez samych wpisów."""
        return usage.recent()

    @router.get("/reports")
    def list_reports() -> dict[str, list[str]]:
        """Nazwy gotowych raportów: `daily` i `monthly`, od najnowszych."""
        return reports.archive.list()

    @router.get("/reports/{kind}/{name}")
    def show_report(kind: str, name: str) -> dict[str, str]:
        """Treść jednego raportu; dostępne są tylko pliki raportów z `30 Raporty/`."""
        try:
            return {"text": reports.archive.read(kind, name)}
        except ReportNotFoundError:
            raise HTTPException(404, f"Nie ma raportu {name}.") from None

    @router.post("/reports/daily")
    async def daily_report(request: DailyReportRequest) -> dict[str, str]:
        """Zapisz raport dzienny w vaulcie i podaj jego ścieżkę."""
        return await _report_call(reports.generate(request.day))

    @router.post("/reports/monthly")
    async def monthly_report(request: MonthlyReportRequest) -> dict[str, str]:
        """Zapisz raport miesięczny w vaulcie i podaj jego ścieżkę."""
        return await _report_call(reports.monthly.generate(request.month))

    return router


async def _report_call(report: Awaitable[Path]) -> dict[str, str]:
    """Ścieżka gotowego raportu; odmowa → 409, błąd modelu → 503."""
    try:
        return {"path": str(await report)}
    except ReportRefusedError as exc:
        raise HTTPException(409, str(exc)) from None
    except ReportError as exc:
        raise HTTPException(503, str(exc)) from None


def _store_call(method: Any, arg: str | None) -> Any:
    """Wywołaj metodę `TaskStore`; uszkodzona notatka → 500 z komunikatem po polsku."""
    try:
        return method(arg)
    except TaskFormatError as exc:
        raise HTTPException(500, f"Uszkodzona notatka zadania: {exc}") from None


def _submit_run(
    queue: RunQueue, task_id: str, on_accept: Callable[[], object] | None = None
) -> dict[str, Any]:
    """Dodaj zadanie do kolejki; brak zadania → 404, odmowa → 409, uszkodzona notatka → 500."""
    try:
        return queue.submit(task_id, on_accept)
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


def _approve(
    inbox: InboxStore, store: TaskStore, queue: RunQueue, proposal_id: str
) -> dict[str, Any]:
    """Wykonaj skutek propozycji i zapisz zatwierdzenie: `{proposal, task, run}`."""
    proposal = _inbox_call(inbox.get, proposal_id)
    task: Task | None = None
    run: dict[str, Any] | None = None
    if proposal.status != "pending" or proposal.type == "other":
        _inbox_call(inbox.approve, proposal_id)  # rozstrzygnięta wcześniej → 409
    elif proposal.type == "task":
        task = _create_proposed_task(store, proposal)
        _inbox_call(inbox.approve, proposal_id)
    elif proposal.type == "delegate":
        task, run = _delegate(inbox, store, queue, proposal)
    else:
        try:
            task_id = parse_run_target(proposal.content)
        except ProposalContentError as exc:
            raise HTTPException(409, str(exc)) from None
        run = _submit_run(queue, task_id, lambda: _inbox_call(inbox.approve, proposal_id))
    return {
        "proposal": proposal_detail(_inbox_call(inbox.get, proposal_id)),
        "task": task_summary(task) if task else None,
        "run": run,
    }


def _create_proposed_task(store: TaskStore, proposal: Proposal) -> Task:
    """Utwórz zadanie `todo` z propozycji; niepoprawna treść → 409."""
    try:
        return _create_task(store, parse_task_draft(proposal.content))
    except ValueError as exc:  # także ProposalContentError
        raise HTTPException(409, str(exc)) from None


def _create_task(store: TaskStore, draft: TaskDraft, agent: str = DEFAULT_AGENT) -> Task:
    return store.create(draft.title, draft.goal, draft.criteria, draft.notes, agent=agent)


def _delegate(
    inbox: InboxStore, store: TaskStore, queue: RunQueue, proposal: Proposal
) -> tuple[Task, dict[str, Any]]:
    """Utwórz zadanie z propozycji `delegate` i od razu dodaj je do kolejki.

    Niepoprawna treść albo repozytorium niegotowe do pracy → 409, bez zadania i bez decyzji.
    """
    created: list[Task] = []

    def create() -> str:
        task = _create_task(store, delegation.draft, delegation.agent)
        created.append(task)
        _inbox_call(inbox.approve, proposal.id)
        return task.id

    try:
        delegation = parse_delegation(proposal.content)
        run = queue.submit_new(create)
    except (ValueError, RunRefusedError) as exc:  # ValueError: także ProposalContentError
        raise HTTPException(409, str(exc)) from None
    return created[0], run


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
    secret_filter = SecretFilter(settings.secret_values)
    decisions = DecisionLog(settings.vault_dir, secret_filter)
    engine = ConversationEngine(
        store,
        inbox,
        ProfileReader(settings.vault_dir),
        Memory(settings.vault_dir, secret_filter),
        decisions,
        JarvisPreferences(settings.vault_dir, decisions, secret_filter),
        settings.private_dir,
        usage,
        model=settings.chat_model,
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
    events = EventLog(settings.log_dir)
    conversations = ConversationLog(settings.log_dir, secret_filter)
    reports = DailyReporter(
        settings.vault_dir, store, usage, conversations, secret_filter, model=settings.chat_model
    )
    scheduler = ReportScheduler(reports, events, settings.log_dir, settings.daily_report_time)
    return create_app(
        engine,
        runner,
        store,
        inbox,
        usage,
        events,
        conversations,
        reports,
        settings.local_token,
        scheduler,
    )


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
    """Start usługi (`jarvis serve`); działa do Ctrl+C."""
    app, options = _prepare_service()
    uvicorn.run(app, **options)


def build_server() -> uvicorn.Server:
    """Ta sama usługa co w `serve`, gotowa do uruchomienia w wątku aplikacji desktopowej."""
    app, options = _prepare_service()
    return uvicorn.Server(uvicorn.Config(app, **options))


def _prepare_service() -> tuple[FastAPI, dict[str, Any]]:
    """Strażnik, konfiguracja, logi i porządki przed startem; zwraca też opcje uvicorna.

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
    store, events = TaskStore(settings.vault_dir), EventLog(settings.log_dir)
    for task_id in store.recover_abandoned():
        logger.warning("Zadanie %s przerwał restart usługi; status: blocked", task_id)
        events.record_run(store, task_id, OUTCOME_INTERRUPTED, RESTART_TEXT)
    if removed := ConversationLog(settings.log_dir).remove_old():
        logger.info("Usunięto stare zapisy rozmów: %s", ", ".join(removed))
    return app, {
        "host": settings.host,
        "port": settings.port,
        "timeout_graceful_shutdown": SHUTDOWN_TIMEOUT_S,
    }
