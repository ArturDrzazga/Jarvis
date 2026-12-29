"""Odczyt notatek Markdown z folderów vaulta (tylko do odczytu)."""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def list_notes(folder: Path) -> list[Path]:
    """Notatki `.md` z folderu i podfolderów, alfabetycznie; brak folderu daje pustą listę."""
    return sorted(path for path in folder.rglob("*.md") if is_note(path, folder))


def is_note(path: Path, folder: Path) -> bool:
    """Czy to plik z `folder`: nieukryty i niebędący dowiązaniem poza ten folder."""
    hidden = any(part.startswith(".") for part in path.relative_to(folder).parts)
    return not hidden and path.is_file() and path.resolve().is_relative_to(folder.resolve())


def read_note(path: Path) -> str:
    """Treść notatki; nieczytelny plik daje pusty tekst i ostrzeżenie, a rozmowa działa dalej."""
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace").strip()
    except OSError as error:
        logger.warning("Nie można odczytać notatki %s: %s", path.name, error)
        return ""
