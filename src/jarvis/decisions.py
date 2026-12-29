"""Zapis decyzji użytkownika w `40 Decyzje/` według szablonu z vaulta."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from itertools import count
from pathlib import Path

import yaml

from jarvis.frontmatter import split_frontmatter
from jarvis.memory import DECISIONS_DIR
from jarvis.notes import UNSAFE_CHARS
from jarvis.secret_filter import SecretFilter

TEMPLATE_PATH = "90 Szablony/decyzja.md"
AUTHOR = "Jarvis"
NO_REASON = "Nie podano."
TITLE_LIMIT_CHARS = 100
TEXT_LIMIT_CHARS = 1000

# Znaki niedozwolone w nazwach plików Windows albo psujące linki w Obsidianie.
UNSAFE_NAME_CHARS = re.compile(r'[<>:"/\\|?*#^\[\]\x00-\x1f]+')


@dataclass(frozen=True)
class Decision:
    """Decyzja z rozmowy: tytuł, słowa użytkownika, ustalenie i opcjonalny powód."""

    title: str
    request: str
    decision: str
    reason: str = ""


class DecisionLog:
    """Tworzy notatki decyzji; istniejących nigdy nie zmienia.

    `secrets` rozpoznaje hasła i klucze, których nie wolno zapisać (domyślnie same wzorce).
    `clock` zwraca bieżący czas lokalny (w testach stały).
    """

    def __init__(
        self,
        vault_dir: Path,
        secrets: SecretFilter | None = None,
        clock: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.folder = vault_dir / DECISIONS_DIR
        self.template = vault_dir / TEMPLATE_PATH
        self._secrets = secrets or SecretFilter()
        self._clock = clock

    def record(self, decision: Decision) -> Path:
        """Zapisz decyzję w nowym pliku `RRRR-MM-DD <tytuł>.md` i zwróć jego ścieżkę.

        Rzuca `ValueError`, gdy brakuje treści, jest za długa, zawiera sekret albo szablon
        nie pasuje, a `OSError`, gdy szablonu nie da się odczytać lub notatki zapisać.
        """
        checked = Decision(
            title=self._line("Tytuł", decision.title, TITLE_LIMIT_CHARS),
            request=self._line("Polecenie", decision.request),
            decision=self._line("Decyzja", decision.decision),
            reason=self._line("Uzasadnienie", decision.reason or NO_REASON),
        )
        day = self._clock().date().isoformat()
        note = _fill_template(self.template.read_text(encoding="utf-8-sig"), checked, day)
        self.folder.mkdir(parents=True, exist_ok=True)
        return _write_new(self.folder, f"{day} {_file_title(checked.title)}".strip(), note)

    def _line(self, name: str, text: str, limit: int = TEXT_LIMIT_CHARS) -> str:
        """Tekst w jednej linii, więc nie zmieni układu notatki; błędny to `ValueError`."""
        line = " ".join(text.split())
        if not line:
            raise ValueError(f"{name}: treść nie może być pusta.")
        if len(line) > limit:
            raise ValueError(f"{name}: najwyżej {limit} znaków. Skróć tekst.")
        if UNSAFE_CHARS.search(line):
            raise ValueError(f"{name}: tekst zawiera niedozwolone znaki.")
        if self._secrets.clean(text) != text or self._secrets.clean(line) != line:
            raise ValueError(f"{name}: tekst wygląda na hasło lub klucz, więc go nie zapisuję.")
        return line


def _fill_template(template: str, decision: Decision, day: str) -> str:
    """Uzupełnij pola i sekcje szablonu; pozostałe pola i sekcje zostają bez zmian."""
    meta, body = split_frontmatter(template, TEMPLATE_PATH)
    meta |= {"date": day, "title": decision.title, "author": AUTHOR}
    body = _fill_section(body, "Polecenie", f"> {decision.request}")
    body = _fill_section(body, "Decyzja", decision.decision)
    body = _fill_section(body, "Uzasadnienie", decision.reason)
    header = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True)
    return f"---\n{header}---\n{body.rstrip()}\n"


def _fill_section(body: str, heading: str, text: str) -> str:
    """Zastąp treść sekcji `## heading`; jej brak w szablonie to `ValueError`."""
    section = re.compile(rf"^## {heading}[ \t]*$.*?(?=^## |\Z)", re.MULTILINE | re.DOTALL)
    filled, found = section.subn(lambda _: f"## {heading}\n\n{text}\n\n", body, count=1)
    if not found:
        raise ValueError(f"Szablon {TEMPLATE_PATH} nie ma sekcji „{heading}”.")
    return filled


def _file_title(title: str) -> str:
    """Tytuł bez znaków, których nie może być w nazwie pliku."""
    return " ".join(UNSAFE_NAME_CHARS.sub(" ", title).split()).rstrip(". ")


def _write_new(folder: Path, name: str, text: str) -> Path:
    """Zapisz nowy plik; przy zajętej nazwie dodaj numer, np. `nazwa (2).md`.

    Po nieudanym zapisie nie zostaje pusty ani ucięty plik.
    """
    for number in count(1):
        path = folder / (f"{name}.md" if number == 1 else f"{name} ({number}).md")
        try:
            file = path.open("x", encoding="utf-8", newline="\n")
        except FileExistsError:
            continue
        try:
            with file:
                file.write(text)
        except OSError:
            path.unlink(missing_ok=True)
            raise
        return path
    raise AssertionError("nieosiągalne")
