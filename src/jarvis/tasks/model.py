"""Model zadania i stałe formatu z `docs/task-format.md`."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

STATUSES = ("todo", "in_progress", "review", "done", "blocked")
PRIORITIES = ("low", "normal", "high")
DEFAULT_AGENT = "friday"
DEFAULT_PRIORITY = "normal"

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "todo": frozenset({"in_progress", "blocked"}),
    "in_progress": frozenset({"review", "blocked"}),
    "review": frozenset({"done", "blocked"}),
    "blocked": frozenset({"todo"}),
    "done": frozenset(),
}

# Nagłówek sekcji w notatce -> nazwa pola w `Task`, w kolejności zapisu.
SECTIONS: dict[str, str] = {
    "Cel": "goal",
    "Kryteria ukończenia": "criteria",
    "Notatki": "notes",
    "Log wykonania": "log",
}


@dataclass(frozen=True)
class Task:
    """Zadanie z frontmattera i sekcji notatki.

    Treść sekcji jest przechowywana bez pustych linii na początku i końcu.
    `extra` to pola frontmattera spoza formatu, zachowywane przy zapisie.
    """

    id: str
    title: str
    status: str
    created: date
    updated: date
    agent: str = DEFAULT_AGENT
    priority: str = DEFAULT_PRIORITY
    goal: str = ""
    criteria: str = ""
    notes: str = ""
    log: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
