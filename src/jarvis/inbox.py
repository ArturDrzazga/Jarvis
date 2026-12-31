"""Inbox Jarvisa: propozycje jako notatki Markdown w vaulcie (format: `docs/inbox-format.md`)."""

from __future__ import annotations

import builtins
import logging
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from jarvis.agents import AGENTS
from jarvis.frontmatter import (
    FRONTMATTER_DELIMITER,
    FrontmatterError,
    dump_extra,
    split_frontmatter,
)
from jarvis.tasks.parser import TaskFormatError, parse_sections

INBOX_DIR = "00 Inbox"
ARCHIVE_DIR = "Archiwum"
PROPOSAL_TYPES = ("task", "run", "delegate", "other")
PROPOSAL_STATUSES = ("pending", "approved", "rejected")
KNOWN_FIELDS = ("id", "type", "status", "created", "decided")
ID_PATTERN = re.compile(r"P-\d{4}")
TIME_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?")
TITLE_PREFIX = "# "
AGENT_PREFIX = "Agent: "
RUN_TARGET = re.compile(r"T-\d{4}(?!\w)")

logger = logging.getLogger(__name__)


class ProposalFormatError(ValueError):
    """Notatka propozycji nie jest zgodna z formatem (komunikat po polsku)."""


class ProposalContentError(ValueError):
    """Z treści propozycji nie da się odczytać, co ma zrobić zatwierdzenie."""


class ProposalNotFoundError(LookupError):
    """Nie ma propozycji o podanym identyfikatorze."""


class ProposalDecidedError(ValueError):
    """Propozycja została już zatwierdzona albo odrzucona."""


@dataclass(frozen=True)
class Proposal:
    """Propozycja z Inboxu.

    `content` jest przechowywana bez pustych linii na początku i końcu, a `extra` to pola
    frontmattera spoza formatu, zachowywane przy zapisie.
    """

    id: str
    type: str
    status: str
    created: datetime
    decided: datetime | None = None
    content: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TaskDraft:
    """Zadanie opisane w treści propozycji typu `task`."""

    title: str
    goal: str
    criteria: str
    notes: str = ""


@dataclass(frozen=True)
class Delegation:
    """Zlecenie z propozycji typu `delegate`: agent z rejestru i zadanie dla niego."""

    agent: str
    draft: TaskDraft


def parse_task_draft(content: str) -> TaskDraft:
    """Odczytaj zadanie z propozycji `task`: linia `# Tytuł` i sekcje jak w notatce zadania.

    Rzuca `ProposalContentError`, gdy brakuje tytułu, celu lub kryteriów.
    """
    heading, _, body = content.strip().partition("\n")
    title = heading.removeprefix(TITLE_PREFIX).strip()
    if not heading.startswith(TITLE_PREFIX) or not title:
        raise ProposalContentError("Propozycja zadania musi zaczynać się od linii '# Tytuł'.")
    try:
        sections = parse_sections(body, "propozycja")
    except TaskFormatError as error:
        raise ProposalContentError(str(error)) from None
    if not sections["goal"].strip() or not sections["criteria"].strip():
        raise ProposalContentError(
            "Propozycja zadania musi mieć sekcje '## Cel' i '## Kryteria ukończenia'."
        )
    if sections["log"].strip():
        raise ProposalContentError("Propozycja zadania nie może mieć sekcji '## Log wykonania'.")
    return TaskDraft(title, sections["goal"], sections["criteria"], sections["notes"])


def format_task_draft(draft: TaskDraft) -> str:
    """Zapisz zadanie jako treść propozycji `task`, którą odczyta `parse_task_draft`.

    Rzuca `ProposalContentError`, gdy czegoś brakuje albo odczyt dałby inne zadanie
    (np. linia `## Notatki` w celu zaczęłaby nową sekcję).
    """
    content = (
        f"{TITLE_PREFIX}{draft.title}\n\n## Cel\n\n{draft.goal}\n\n"
        f"## Kryteria ukończenia\n\n{draft.criteria}"
    )
    if draft.notes:
        content += f"\n\n## Notatki\n\n{draft.notes}"
    if parse_task_draft(content) != draft:
        raise ProposalContentError(
            "Treść zadania nie może zawierać linii zaczynających się od '## '; "
            "użyj '### ' albo zwykłego tekstu."
        )
    return content


def parse_delegation(content: str) -> Delegation:
    """Odczytaj zlecenie z propozycji `delegate`: jak `task`, z linią `Agent: nazwa` po tytule.

    Rzuca `ProposalContentError`, gdy zadanie jest niepełne albo agenta nie ma w rejestrze.
    """
    heading, _, body = content.strip().partition("\n")
    agent_line, _, sections = body.strip().partition("\n")
    if not agent_line.startswith(AGENT_PREFIX):
        raise ProposalContentError("Zlecenie musi mieć pod tytułem linię 'Agent: nazwa'.")
    agent = agent_line.removeprefix(AGENT_PREFIX).strip()
    if agent not in AGENTS:
        raise ProposalContentError(f"Nieznany agent {agent!r}. Dostępni: {', '.join(AGENTS)}.")
    return Delegation(agent, parse_task_draft(f"{heading}\n{sections}"))


def format_delegation(delegation: Delegation) -> str:
    """Zapisz zlecenie jako treść propozycji `delegate`, którą odczyta `parse_delegation`.

    Rzuca `ProposalContentError` jak `format_task_draft` i dla agenta spoza rejestru.
    """
    heading, _, sections = format_task_draft(delegation.draft).partition("\n")
    content = f"{heading}\n\n{AGENT_PREFIX}{delegation.agent}\n{sections}"
    parse_delegation(content)
    return content


def parse_run_target(content: str) -> str:
    """Odczytaj ID zadania z propozycji `run`: treść musi się od niego zaczynać."""
    found = RUN_TARGET.match(content.strip())
    if found is None:
        raise ProposalContentError(
            "Propozycja uruchomienia musi zaczynać się od ID zadania, np. T-0001."
        )
    return found.group()


def parse_proposal(text: str, source: str = "<tekst>") -> Proposal:
    """Zamień treść notatki na `Proposal`; `source` trafia do komunikatów błędów.

    Rzuca `ProposalFormatError`, gdy brakuje pola lub wartość jest niedozwolona.
    """
    try:
        meta, body = split_frontmatter(text, source)
    except FrontmatterError as error:
        raise ProposalFormatError(str(error)) from None
    proposal_id = meta.get("id")
    if not isinstance(proposal_id, str) or not ID_PATTERN.fullmatch(proposal_id):
        raise ProposalFormatError(
            f"{source}: pole 'id' musi mieć postać P-0001, jest {proposal_id!r}."
        )
    status = _choice_field(meta, "status", PROPOSAL_STATUSES, source)
    created = _time_field(meta, "created", source)
    if created is None:
        raise ProposalFormatError(f"{source}: brak wymaganego pola 'created'.")
    decided = _time_field(meta, "decided", source)
    if (decided is None) != (status == "pending"):
        raise ProposalFormatError(
            f"{source}: pole 'decided' musi być puste dla statusu 'pending', "
            "a wypełnione dla pozostałych."
        )
    return Proposal(
        id=proposal_id,
        type=_choice_field(meta, "type", PROPOSAL_TYPES, source),
        status=status,
        created=created,
        decided=decided,
        content=body.strip("\n"),
        extra={key: value for key, value in meta.items() if key not in KNOWN_FIELDS},
    )


def serialize_proposal(proposal: Proposal) -> str:
    """Zamień `Proposal` na treść notatki."""
    decided = f' "{_format_time(proposal.decided)}"' if proposal.decided else ""
    lines = [
        FRONTMATTER_DELIMITER,
        f"id: {proposal.id}",
        f"type: {proposal.type}",
        f"status: {proposal.status}",
        f'created: "{_format_time(proposal.created)}"',
        f"decided:{decided}",
        *dump_extra(proposal.extra),
        FRONTMATTER_DELIMITER,
        "",
        proposal.content,
    ]
    return "\n".join(lines) + "\n"


class InboxStore:
    """Propozycje w `<vault>/00 Inbox/`; zatwierdzone i odrzucone w `Archiwum/`.

    `clock` zwraca bieżący czas lokalny (w testach można podać stały). Zapisy chroni blokada
    w pamięci, więc Inbox zmienia tylko jeden obiekt `InboxStore` w usłudze.
    """

    def __init__(self, vault_dir: Path, clock: Callable[[], datetime] = datetime.now) -> None:
        self.inbox_dir = vault_dir / INBOX_DIR
        self.archive_dir = self.inbox_dir / ARCHIVE_DIR
        self._clock = clock
        self._lock = threading.Lock()

    def create(self, proposal_type: str, content: str) -> Proposal:
        """Utwórz propozycję `pending` z kolejnym wolnym identyfikatorem."""
        if proposal_type not in PROPOSAL_TYPES:
            raise ValueError(f"Niedozwolony typ propozycji {proposal_type!r}.")
        if not content.strip():
            raise ValueError("Treść propozycji nie może być pusta.")
        text = content.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        with self._lock:
            proposal = Proposal(
                id=self._next_id(),
                type=proposal_type,
                status="pending",
                created=self._now(),
                content=text,
            )
            _write(self.inbox_dir / f"{proposal.id}.md", proposal)
        return proposal

    def get(self, proposal_id: str) -> Proposal:
        """Zwróć propozycję o podanym identyfikatorze (oczekującą lub z archiwum)."""
        return _read_checked(self._path(proposal_id))

    def list(self, status: str | None = None) -> builtins.list[Proposal]:
        """Zwróć propozycje posortowane po `id`, opcjonalnie tylko o danym statusie.

        Notatka, której nie da się odczytać, jest pomijana z ostrzeżeniem w logu.
        """
        if status is not None and status not in PROPOSAL_STATUSES:
            raise ValueError(f"Nieznany status {status!r}.")
        proposals = []
        for _, path in sorted(self._files().items()):
            try:
                proposals.append(_read_checked(path))
            except (OSError, ValueError) as error:  # ValueError: także zły format i kodowanie
                logger.warning("Pominięto notatkę propozycji %s: %s", path.name, error)
        return [item for item in proposals if status is None or item.status == status]

    def approve(self, proposal_id: str) -> Proposal:
        """Zatwierdź oczekującą propozycję i przenieś ją do archiwum."""
        return self._decide(proposal_id, "approved")

    def reject(self, proposal_id: str) -> Proposal:
        """Odrzuć oczekującą propozycję i przenieś ją do archiwum."""
        return self._decide(proposal_id, "rejected")

    def _decide(self, proposal_id: str, status: str) -> Proposal:
        """Zapisz decyzję; z kilku równoczesnych wywołań powiedzie się tylko jedno."""
        with self._lock:
            path = self._path(proposal_id)
            proposal = _read_checked(path)
            if proposal.status != "pending":
                raise ProposalDecidedError(
                    f"Propozycja {proposal_id} ma już decyzję: '{proposal.status}'."
                )
            decided = replace(proposal, status=status, decided=self._now())
            target = self.archive_dir / path.name
            _write(target, decided)
            if path.parent != target.parent:  # oczekująca mogła już leżeć w archiwum
                _remove_original(path)
        return decided

    def _now(self) -> datetime:
        """Bieżący czas z dokładnością zapisu w notatce (do sekundy)."""
        return self._clock().replace(microsecond=0)

    def _path(self, proposal_id: str) -> Path:
        if not ID_PATTERN.fullmatch(proposal_id):
            raise ProposalNotFoundError(f"Niepoprawny identyfikator propozycji {proposal_id!r}.")
        path = self._files().get(proposal_id)
        if path is None:
            raise ProposalNotFoundError(f"Nie znaleziono propozycji {proposal_id}.")
        return path

    def _files(self) -> dict[str, Path]:
        """Pliki `P-NNNN.md` według identyfikatora.

        Archiwum ma pierwszeństwo: jeśli przenoszenie przerwano przed usunięciem oryginału,
        obowiązuje zapisana decyzja.
        """
        return {
            path.stem: path
            for folder in (self.inbox_dir, self.archive_dir)
            if folder.is_dir()
            for path in folder.glob("P-*.md")
            if ID_PATTERN.fullmatch(path.stem)
        }

    def _next_id(self) -> str:
        """Kolejny identyfikator po największym istniejącym (także w archiwum)."""
        number = max((int(name[2:]) for name in self._files()), default=0) + 1
        if number > 9999:
            raise ValueError("Wyczerpano identyfikatory propozycji (P-9999).")
        return f"P-{number:04d}"


def _remove_original(path: Path) -> None:
    """Usuń notatkę po zapisie w archiwum; błąd nie cofa decyzji, bo archiwum ma pierwszeństwo."""
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        logger.warning("Nie usunięto notatki propozycji %s: %s", path.name, error)


def _read_checked(path: Path) -> Proposal:
    """Wczytaj propozycję i sprawdź, że `id` zgadza się z nazwą pliku."""
    proposal = parse_proposal(path.read_text(encoding="utf-8"), source=path.name)
    if proposal.id != path.stem:
        raise ProposalFormatError(
            f"{path.name}: pole 'id' ({proposal.id}) różni się od nazwy pliku."
        )
    return proposal


def _write(path: Path, proposal: Proposal) -> None:
    """Zapisz propozycję atomowo (plik tymczasowy + zamiana), tworząc folder w razie potrzeby."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(serialize_proposal(proposal), encoding="utf-8", newline="\n")
    os.replace(temp, path)


def _choice_field(meta: dict[str, Any], name: str, allowed: tuple[str, ...], source: str) -> str:
    value = meta.get(name)
    if value not in allowed:
        options = ", ".join(allowed)
        raise ProposalFormatError(
            f"{source}: pole '{name}' ma niedozwoloną wartość {value!r} (dozwolone: {options})."
        )
    return value


def _time_field(meta: dict[str, Any], name: str, source: str) -> datetime | None:
    """Czas lokalny z pola; brak pola lub pusta wartość daje `None`."""
    value = meta.get(name)
    if value is None:
        return None
    if isinstance(value, datetime) and value.tzinfo is None:
        return value
    if isinstance(value, str) and TIME_PATTERN.fullmatch(value):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise ProposalFormatError(
        f"{source}: pole '{name}' musi być czasem YYYY-MM-DDTHH:MM:SS, jest {value!r}."
    )


def _format_time(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")
