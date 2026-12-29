"""Odczyt notatek Markdown z folderów vaulta (tylko do odczytu)."""

from __future__ import annotations

import codecs
import logging
import re
from pathlib import Path

# Znaki sterujące poza tabulatorem i końcem linii oraz połówki znaków (np. ucięte emoji).
# NUL w prompcie nie pozwala uruchomić Claude, a połówki nie da się zapisać w UTF-8.
UNSAFE_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]")

logger = logging.getLogger(__name__)


def list_notes(folder: Path) -> list[Path]:
    """Notatki `.md` z folderu i podfolderów, alfabetycznie; brak folderu daje pustą listę."""
    return sorted(path for path in folder.rglob("*.md") if is_note(path, folder))


def is_note(path: Path, folder: Path) -> bool:
    """Czy to plik z `folder`: nieukryty i niebędący dowiązaniem poza ten folder."""
    hidden = any(part.startswith(".") for part in path.relative_to(folder).parts)
    return not hidden and path.is_file() and path.resolve().is_relative_to(folder.resolve())


def is_utf16(path: Path) -> bool:
    """Czy plik ma znacznik UTF-16 (tak zapisuje np. `>` w Windows PowerShell)."""
    with path.open("rb") as file:
        return file.read(2) in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


def read_note(path: Path) -> str:
    """Treść notatki (UTF-8 lub UTF-16) bez znaków z `UNSAFE_CHARS`.

    Nieczytelny plik daje pusty tekst i ostrzeżenie, a rozmowa działa dalej.
    """
    try:
        encoding = "utf-16" if is_utf16(path) else "utf-8-sig"
        return UNSAFE_CHARS.sub("", path.read_text(encoding=encoding, errors="replace")).strip()
    except OSError as error:
        logger.warning("Nie można odczytać notatki %s: %s", path.name, error)
        return ""
