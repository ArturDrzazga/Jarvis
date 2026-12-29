"""Pliki JSONL: jeden obiekt JSON w wierszu, dopisywanie na końcu."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def append_jsonl(path: Path, entry: Mapping[str, Any]) -> None:
    """Dopisz wpis; wiersz ucięty przy awarii najpierw kończy znakiem nowej linii."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with path.open("ab+") as file:
        if file.tell() > 0:
            file.seek(-1, 2)
            if file.read(1) != b"\n":
                line = "\n" + line
        file.write(line.encode("utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """Wszystkie wpisy w kolejności zapisu (pusta lista, gdy pliku brak).

    Uszkodzone wiersze (np. ucięte przy awarii) są pomijane z ostrzeżeniem w logu.
    """
    if not path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    broken: list[int] = []
    for number, line in enumerate(path.read_bytes().splitlines(), 1):
        if not line.strip():
            continue
        entry = _parse_entry(line)
        if entry is None:
            broken.append(number)
        else:
            entries.append(entry)
    if broken:
        logger.warning("Pominięto uszkodzone wiersze %s w %s", broken, path.name)
    return entries


def _parse_entry(line: bytes) -> dict[str, Any] | None:
    """Wpis z jednego wiersza; `None`, gdy to nie jest obiekt JSON w UTF-8."""
    try:
        entry = json.loads(line.decode("utf-8"))
    except ValueError:  # także błąd kodowania
        return None
    return entry if isinstance(entry, dict) else None
