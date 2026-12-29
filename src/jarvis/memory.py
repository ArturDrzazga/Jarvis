"""Pamięć Jarvisa: dopisywanie do `pamiec.md` i wyszukiwanie w wybranych folderach vaulta."""

from __future__ import annotations

import math
import re
import textwrap
import threading
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from jarvis.notes import UNSAFE_CHARS, is_utf16, list_notes, read_note
from jarvis.profile import PROFILE_DIR
from jarvis.secret_filter import SecretFilter

JARVIS_DIR = "50 Agenci/Jarvis"
DECISIONS_DIR = "40 Decyzje"
MONTHLY_REPORTS_DIR = "30 Raporty/Miesięczne"
RECALL_DIRS = (JARVIS_DIR, DECISIONS_DIR, MONTHLY_REPORTS_DIR, PROFILE_DIR)
MEMORY_FILE = "pamiec.md"
MEMORY_TITLE = "# Pamięć Jarvisa\n\n"
NOTE_LIMIT_CHARS = 1000
FRAGMENT_CHARS = 600
MAX_FRAGMENTS = 5
MIN_WORD_CHARS = 3

WORD = re.compile(r"[^\W_]+")


@dataclass(frozen=True)
class Fragment:
    """Fragment notatki; `source` to ścieżka pliku względem vaulta."""

    source: str
    text: str


class Memory:
    """Zapisuje ustalenia w `50 Agenci/Jarvis/pamiec.md` i przeszukuje `RECALL_DIRS`.

    `secrets` rozpoznaje hasła i klucze, których nie wolno zapisać (domyślnie same wzorce).
    `clock` zwraca bieżący czas lokalny (w testach stały).
    """

    def __init__(
        self,
        vault_dir: Path,
        secrets: SecretFilter | None = None,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.vault_dir = vault_dir
        self.path = vault_dir / JARVIS_DIR / MEMORY_FILE
        self._secrets = secrets or SecretFilter()
        self._clock = clock
        self._lock = threading.Lock()

    def remember(self, text: str) -> str:
        """Dopisz datowaną notatkę w jednej linii i zwróć ją; wcześniejsza treść zostaje.

        Rzuca `ValueError`, gdy tekst jest pusty, za długi, zawiera sekret lub niedozwolone
        znaki albo plik jest w UTF-16 (dopisanie UTF-8 uczyniłoby go nieczytelnym).
        """
        note = " ".join(text.split())
        if not note:
            raise ValueError("Treść notatki nie może być pusta.")
        if len(note) > NOTE_LIMIT_CHARS:
            raise ValueError(f"Notatka może mieć najwyżej {NOTE_LIMIT_CHARS} znaków. Skróć ją.")
        if UNSAFE_CHARS.search(note):
            raise ValueError("Notatka zawiera niedozwolone znaki.")
        if self._secrets.clean(text) != text or self._secrets.clean(note) != note:
            raise ValueError(
                "Notatka wygląda na zawierającą hasło lub klucz, więc jej nie zapisuję."
            )
        entry = f"- {self._clock().date().isoformat()}: {note}"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and is_utf16(self.path):
                raise ValueError(f"Plik {MEMORY_FILE} nie jest zapisany w UTF-8.")
            _append_line(self.path, entry)
        return entry

    def recall(self, query: str) -> list[Fragment]:
        """Najlepiej pasujące fragmenty (najwyżej `MAX_FRAGMENTS`), od najtrafniejszego.

        Liczą się początki słów, bez wielkości liter i polskich znaków. Rzadsze słowa ważą
        więcej, a przy remisie wygrywa nowszy wpis. Rzuca `ValueError`, gdy brak słów.
        """
        stems = _stems(query)
        if not stems:
            raise ValueError("Podaj słowa, których mam szukać.")
        fragments = self._fragments()
        hits = [_matching(stems, fragment) for fragment in fragments]
        weights = {
            stem: math.log(1 + len(fragments) / max(1, sum(stem in hit for hit in hits)))
            for stem in stems
        }
        scores = [sum(weights[stem] for stem in sorted(hit)) for hit in hits]
        best = sorted(range(len(fragments)), key=lambda index: -scores[index])
        return [fragments[index] for index in best[:MAX_FRAGMENTS] if scores[index] > 0]

    def _fragments(self) -> list[Fragment]:
        """Fragmenty z `RECALL_DIRS`; w każdym folderze od końca, czyli od najnowszych."""
        return [
            Fragment(path.relative_to(self.vault_dir).as_posix(), text)
            for folder in RECALL_DIRS
            for path in reversed(list_notes(self.vault_dir / folder))
            for text in reversed(_split(read_note(path)))
        ]


def _append_line(path: Path, line: str) -> None:
    """Dopisz linię na końcu pliku; nowy plik dostaje tytuł, a urwana linia koniec wiersza."""
    with path.open("a+b") as file:
        prefix = MEMORY_TITLE
        if file.tell() > 0:
            file.seek(-1, 2)
            prefix = "" if file.read(1) == b"\n" else "\n"
        file.write(f"{prefix}{line}\n".encode())


def _split(text: str) -> list[str]:
    """Podziel notatkę na fragmenty z całych linii, do `FRAGMENT_CHARS` znaków każdy."""
    fragments: list[str] = []
    current = ""
    for line in text.splitlines():
        for part in textwrap.wrap(line, FRAGMENT_CHARS) or [""]:
            if current and len(current) + len(part) + 1 > FRAGMENT_CHARS:
                fragments.append(current)
                current = ""
            current = f"{current}\n{part}" if current else part
    return [fragment.strip() for fragment in (*fragments, current) if fragment.strip()]


def _words(text: str) -> set[str]:
    """Słowa małymi literami i bez znaków diakrytycznych (`Łódź` → `lodz`)."""
    plain = unicodedata.normalize("NFKD", text.casefold().replace("ł", "l"))
    return set(WORD.findall("".join(char for char in plain if not unicodedata.combining(char))))


def _stems(query: str) -> set[str]:
    """Początki słów zapytania; bardzo krótkie słowa liczą się tylko, gdy nie ma innych."""
    words = _words(query)
    return {_stem(word) for word in words if len(word) >= MIN_WORD_CHARS} or words


def _stem(word: str) -> str:
    """Słowo bez typowej końcówki, żeby `kawę` znalazło też `kawa` (przybliżenie)."""
    if len(word) < 4 or not word.isalpha():
        return word
    return word[:-2] if len(word) >= 6 else word[:-1]


def _matching(stems: set[str], fragment: Fragment) -> set[str]:
    """Które początki słów występują we fragmencie albo w nazwie jego pliku."""
    words = _words(f"{Path(fragment.source).stem} {fragment.text}")
    return {stem for stem in stems if any(word.startswith(stem) for word in words)}
