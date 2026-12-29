"""Profil użytkownika z vaulta (`10 Profil/`), tylko do odczytu."""

from __future__ import annotations

from pathlib import Path

from jarvis.notes import is_note, list_notes, read_note

PROFILE_DIR = "10 Profil"
PREFERENCES_FILE = "Preferencje.md"
# Większe preferencje nie trafiają do promptu; zostają dostępne przez `read_profile`.
PROMPT_LIMIT_BYTES = 2048
READ_LIMIT_CHARS = 20_000
TRUNCATED_TEXT = "[Profil jest dłuższy. Ucięte lub pominięte notatki: {names}]"


class ProfileReader:
    """Czyta notatki Markdown z `10 Profil/`; niczego tam nie zapisuje ani nie tworzy."""

    def __init__(self, vault_dir: Path) -> None:
        self.dir = vault_dir / PROFILE_DIR

    def prompt_preferences(self) -> str:
        """Treść `Preferencje.md` do promptu; pusta, gdy pliku nie ma albo ma 2 KB lub więcej."""
        path = self.dir / PREFERENCES_FILE
        if not is_note(path, self.dir):
            return ""
        text = read_note(path)
        return text if len(text.encode("utf-8")) < PROMPT_LIMIT_BYTES else ""

    def read(self, limit: int = READ_LIMIT_CHARS) -> str:
        """Notatki profilu, najpierw `Preferencje.md`; łącznie najwyżej `limit` znaków treści.

        Pusty tekst oznacza brak notatek. Nazwy uciętych i pominiętych są na końcu.
        """
        parts: list[str] = []
        cut: list[str] = []
        for path in self._notes():
            text = read_note(path)
            if not text:
                continue
            name = path.relative_to(self.dir).as_posix()
            if len(text) > limit:
                cut.append(name)
            if limit > 0:
                parts.append(f"### {name}\n\n{text[:limit]}")
            limit = max(0, limit - len(text))
        if cut:
            parts.append(TRUNCATED_TEXT.format(names=", ".join(cut)))
        return "\n\n".join(parts)

    def _notes(self) -> list[Path]:
        """Notatki z folderu i podfolderów: `Preferencje.md`, potem reszta alfabetycznie."""
        return sorted(list_notes(self.dir), key=lambda path: path != self.dir / PREFERENCES_FILE)
