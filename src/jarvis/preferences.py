"""Preferencje działania Jarvisa (`50 Agenci/Jarvis/preferencje.md`), zmieniane przez rozmowę."""

from __future__ import annotations

import logging
import os
import re
import textwrap
import threading
from dataclasses import dataclass
from pathlib import Path

from jarvis.decisions import Decision, DecisionLog
from jarvis.memory import JARVIS_DIR
from jarvis.notes import UNSAFE_CHARS, is_note, read_note
from jarvis.secret_filter import SecretFilter

PREFERENCES_FILE = "preferencje.md"
PREFERENCES_TITLE = "# Preferencje Jarvisa\n"
LIMIT_BYTES = 2048
PREFERENCE_LIMIT_CHARS = 300
DECISION_TITLE_CHARS = 80

BULLET = re.compile(r"\s*(?:[-*+]\s+)?")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PreferenceChange:
    """Zmiana preferencji na prośbę użytkownika.

    Samo `text` dodaje preferencję, `text` i `replaces` ją zmienia, samo `replaces` usuwa.
    `request` to słowa użytkownika, a `reason` to podany przez niego powód.
    """

    request: str
    text: str = ""
    replaces: str = ""
    reason: str = ""


class JarvisPreferences:
    """Czyta preferencje do promptu i zmienia je po jednej; każda zmiana ma notatkę decyzji.

    `secrets` rozpoznaje hasła i klucze, których nie wolno zapisać (domyślnie same wzorce).
    """

    def __init__(
        self, vault_dir: Path, decisions: DecisionLog, secrets: SecretFilter | None = None
    ) -> None:
        self.path = vault_dir / JARVIS_DIR / PREFERENCES_FILE
        self._decisions = decisions
        self._secrets = secrets or SecretFilter()
        self._lock = threading.Lock()

    def prompt_text(self) -> str:
        """Treść pliku do promptu; pusta, gdy go nie ma albo ma 2 KB lub więcej."""
        if not is_note(self.path, self.path.parent):
            return ""
        text = read_note(self.path)
        if _fits(text):
            return text
        logger.warning("Plik %s ma 2 KB lub więcej, więc go pomijam.", self.path.name)
        return ""

    def update(self, change: PreferenceChange) -> str:
        """Zapisz decyzję, potem zmień plik, i zwróć opis zmiany. Pozostałe linie zostają.

        Rzuca `ValueError`, gdy zmiana jest błędna, zawiera sekret albo przekracza limit pliku,
        a `OSError`, gdy pliku lub decyzji nie da się odczytać albo zapisać. Po błędzie
        preferencje są takie jak wcześniej.
        """
        new, old = _line(change.text), _line(change.replaces)
        if len(new) > PREFERENCE_LIMIT_CHARS:
            raise ValueError(f"Preferencja może mieć najwyżej {PREFERENCE_LIMIT_CHARS} znaków.")
        if UNSAFE_CHARS.search(new):
            raise ValueError("Preferencja zawiera niedozwolone znaki.")
        if self._secrets.clean(change.text) != change.text or self._secrets.clean(new) != new:
            raise ValueError("Preferencja wygląda na hasło lub klucz, więc jej nie zapisuję.")
        with self._lock:
            content = _apply(self._read(), new, old)
            if not _fits(content):
                raise ValueError("Preferencje muszą mieć mniej niż 2 KB. Skróć lub usuń którąś.")
            summary = _summary(new, old)
            title = textwrap.shorten(
                f"Preferencja Jarvisa: {new or old}", DECISION_TITLE_CHARS, placeholder="…"
            )
            note = self._decisions.record(Decision(title, change.request, summary, change.reason))
            try:
                _write(self.path, content)
            except OSError:
                note.unlink(missing_ok=True)  # zmiany nie było, więc decyzja byłaby nieprawdziwa
                raise
        return summary

    def _read(self) -> str:
        """Obecna treść; nieczytelny plik to błąd, żeby zapis nie skasował jego zawartości."""
        try:
            return self.path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return ""
        except UnicodeDecodeError as error:
            raise ValueError(f"Plik {PREFERENCES_FILE} nie jest zapisany w UTF-8.") from error


def _write(path: Path, text: str) -> None:
    """Zapisz plik atomowo (plik tymczasowy + zamiana)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(temp, path)


def _fits(text: str) -> bool:
    return len(text.strip().encode("utf-8")) < LIMIT_BYTES


def _line(text: str) -> str:
    """Tekst w jednej linii i bez punktora na początku."""
    return BULLET.sub("", " ".join(text.split()), count=1)


def _apply(content: str, new: str, old: str) -> str:
    """Treść pliku po zmianie; brak zmiany lub nieznana preferencja `old` to `ValueError`."""
    if not new and not old:
        raise ValueError("Podaj nową preferencję albo tę, którą trzeba usunąć.")
    lines = content.splitlines()
    current = [None if line.lstrip().startswith("#") else _line(line) for line in lines]
    if new and new in current:
        raise ValueError("Taka preferencja już jest zapisana.")
    if not old:
        return "\n".join([*(lines or PREFERENCES_TITLE.split("\n")), f"- {new}"]) + "\n"
    if old not in current:
        raise ValueError(f"Nie ma preferencji „{old}”. Podaj dokładną treść obecnej.")
    first = current.index(old)
    bullet = BULLET.match(lines[first])
    lines[first] = f"{bullet.group() if bullet else ''}{new}"
    kept = [
        line
        for index, line in enumerate(lines)
        if current[index] != old or (new and index == first)
    ]
    return "\n".join(kept) + "\n"


def _summary(new: str, old: str) -> str:
    if not old:
        return f"Dodano preferencję: „{new}”."
    if not new:
        return f"Usunięto preferencję: „{old}”."
    return f"Zmieniono preferencję „{old}” na „{new}”."
