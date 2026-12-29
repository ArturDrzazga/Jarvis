"""Odczyt i zapis notatki zadania (frontmatter YAML + sekcje Markdown)."""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from jarvis.frontmatter import (
    FRONTMATTER_DELIMITER,
    FrontmatterError,
    dump_extra,
    split_frontmatter,
)
from jarvis.tasks.model import (
    DEFAULT_AGENT,
    DEFAULT_PRIORITY,
    PRIORITIES,
    SECTIONS,
    STATUSES,
    Task,
)

REQUIRED_FIELDS = ("id", "title", "status", "created", "updated")
KNOWN_FIELDS = ("id", "title", "status", "agent", "priority", "created", "updated")
ID_PATTERN = re.compile(r"T-\d{4}")
DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}")


class TaskFormatError(ValueError):
    """Notatka zadania nie jest zgodna z formatem (komunikat po polsku)."""


def read_task(path: Path) -> Task:
    """Wczytaj zadanie z pliku; błędy formatu zawierają nazwę pliku."""
    return parse_task(path.read_text(encoding="utf-8"), source=path.name)


def parse_task(text: str, source: str = "<tekst>") -> Task:
    """Zamień treść notatki na `Task`.

    `source` (np. nazwa pliku) trafia do komunikatów błędów.
    Rzuca `TaskFormatError`, gdy brakuje pola lub wartość jest niedozwolona.
    """
    try:
        meta, body = split_frontmatter(text, source)
    except FrontmatterError as error:
        raise TaskFormatError(str(error)) from None
    for name in REQUIRED_FIELDS:
        if meta.get(name) is None:
            raise TaskFormatError(f"{source}: brak wymaganego pola '{name}'.")
    created = _date_field(meta, "created", source)
    updated = _date_field(meta, "updated", source)
    if updated < created:
        raise TaskFormatError(f"{source}: pole 'updated' jest wcześniejsze niż 'created'.")
    return Task(
        id=_id_field(meta, source),
        title=_title_field(meta, source),
        status=_choice_field(meta, "status", STATUSES, None, source),
        created=created,
        updated=updated,
        agent=_agent_field(meta, source),
        priority=_choice_field(meta, "priority", PRIORITIES, DEFAULT_PRIORITY, source),
        **_parse_sections(body, source),
        extra={key: value for key, value in meta.items() if key not in KNOWN_FIELDS},
    )


def serialize_task(task: Task) -> str:
    """Zamień `Task` na treść notatki (daty w cudzysłowie, wszystkie sekcje)."""
    lines = [
        FRONTMATTER_DELIMITER,
        f"id: {_scalar(task.id)}",
        f"title: {_scalar(task.title)}",
        f"status: {_scalar(task.status)}",
        f"agent: {_scalar(task.agent)}",
        f"priority: {_scalar(task.priority)}",
        f'created: "{task.created.isoformat()}"',
        f'updated: "{task.updated.isoformat()}"',
        *dump_extra(task.extra),
        FRONTMATTER_DELIMITER,
    ]
    for heading, attr in SECTIONS.items():
        lines += ["", f"## {heading}"]
        content = getattr(task, attr)
        if content:
            lines += ["", content]
    return "\n".join(lines) + "\n"


def _parse_sections(body: str, source: str) -> dict[str, str]:
    """Podziel treść na sekcje `## ...`; brakujące sekcje są puste."""
    collected: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in body.split("\n"):
        if line.startswith("## "):
            heading = line[3:].strip()
            if heading not in SECTIONS:
                raise TaskFormatError(f"{source}: nieznana sekcja '## {heading}'.")
            if heading in collected:
                raise TaskFormatError(f"{source}: sekcja '## {heading}' występuje dwa razy.")
            current = collected[heading] = []
        elif current is not None:
            current.append(line)
        elif line.strip():
            raise TaskFormatError(f"{source}: tekst przed pierwszą sekcją ('{line.strip()}').")
    return {
        attr: "\n".join(collected.get(heading, [])).strip("\n")
        for heading, attr in SECTIONS.items()
    }


def _id_field(meta: dict[str, Any], source: str) -> str:
    value = meta["id"]
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value):
        raise TaskFormatError(f"{source}: pole 'id' musi mieć postać T-0001, jest {value!r}.")
    return value


def _title_field(meta: dict[str, Any], source: str) -> str:
    value = meta["title"]
    if not isinstance(value, str) or not value.strip() or "\n" in value:
        raise TaskFormatError(f"{source}: pole 'title' musi być niepustym tekstem w jednej linii.")
    return value


def _agent_field(meta: dict[str, Any], source: str) -> str:
    value = meta.get("agent")
    if value is None:
        return DEFAULT_AGENT
    if not isinstance(value, str) or not value.strip():
        raise TaskFormatError(f"{source}: pole 'agent' musi być niepustym tekstem.")
    return value


def _choice_field(
    meta: dict[str, Any],
    name: str,
    allowed: tuple[str, ...],
    default: str | None,
    source: str,
) -> str:
    value = meta.get(name)
    if value is None and default is not None:
        return default
    if value not in allowed:
        options = ", ".join(allowed)
        raise TaskFormatError(
            f"{source}: pole '{name}' ma niedozwoloną wartość {value!r} (dozwolone: {options})."
        )
    return value


def _date_field(meta: dict[str, Any], name: str, source: str) -> date:
    value = meta[name]
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str) and DATE_PATTERN.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise TaskFormatError(f"{source}: pole '{name}' musi być datą YYYY-MM-DD, jest {value!r}.")


def _scalar(value: str) -> str:
    """Zapisz tekst jako skalar YAML w jednej linii (z cudzysłowem tylko, gdy trzeba)."""
    dumped = yaml.safe_dump(value, allow_unicode=True, width=float("inf"))
    return dumped.removesuffix("\n...\n").rstrip("\n")
