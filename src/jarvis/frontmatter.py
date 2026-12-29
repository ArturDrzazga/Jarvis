"""Wspólny odczyt i zapis frontmattera YAML w notatkach vaulta (zadania i Inbox)."""

from __future__ import annotations

from typing import Any

import yaml

FRONTMATTER_DELIMITER = "---"


class FrontmatterError(ValueError):
    """Notatka nie ma poprawnego frontmattera (komunikat po polsku)."""


def split_frontmatter(text: str, source: str) -> tuple[dict[str, Any], str]:
    """Oddziel frontmatter YAML od treści notatki; `source` trafia do komunikatów błędów."""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != FRONTMATTER_DELIMITER:
        raise FrontmatterError(f"{source}: brak frontmattera (pierwsza linia musi być '---').")
    try:
        end = next(
            i for i, line in enumerate(lines[1:], 1) if line.strip() == FRONTMATTER_DELIMITER
        )
    except StopIteration:
        raise FrontmatterError(f"{source}: frontmatter nie jest zamknięty linią '---'.") from None
    try:
        meta = yaml.safe_load("\n".join(lines[1:end]))
    except (yaml.YAMLError, ValueError) as error:  # ValueError: np. data 2026-02-30
        raise FrontmatterError(f"{source}: niepoprawny YAML we frontmatterze ({error}).") from None
    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        raise FrontmatterError(f"{source}: frontmatter musi być słownikiem pól.")
    return meta, "\n".join(lines[end + 1 :])


def dump_extra(extra: dict[str, Any]) -> list[str]:
    """Linie YAML z polami spoza formatu (pusta lista, gdy ich nie ma)."""
    if not extra:
        return []
    return [yaml.safe_dump(extra, sort_keys=False, allow_unicode=True).rstrip("\n")]
