"""Gotowe raporty z vaulta (`30 Raporty/`), tylko do odczytu."""

from __future__ import annotations

import re
from pathlib import Path

from jarvis.frontmatter import FrontmatterError, split_frontmatter
from jarvis.notes import is_note, read_note
from jarvis.report_base import DAILY_DIR, MONTHLY_DIR, REPORTS_DIR

# Rodzaj raportu: jego folder i dozwolona nazwa pliku bez `.md`.
REPORT_KINDS = {
    "daily": (DAILY_DIR, re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")),
    "monthly": (MONTHLY_DIR, re.compile(r"[0-9]{4}-[0-9]{2}")),
}


class ReportNotFoundError(LookupError):
    """Nie ma takiego raportu albo jego nazwa jest niedozwolona."""


class ReportArchive:
    """Lista i treść raportów; niczego nie zapisuje i nie wychodzi poza `30 Raporty/`."""

    def __init__(self, vault_dir: Path) -> None:
        self.dir = vault_dir / REPORTS_DIR

    def list(self) -> dict[str, list[str]]:
        """Nazwy raportów każdego rodzaju (`YYYY-MM-DD` i `YYYY-MM`), od najnowszych."""
        return {kind: self._names(kind) for kind in REPORT_KINDS}

    def read(self, kind: str, name: str) -> str:
        """Treść raportu bez frontmattera; zła nazwa lub brak pliku → `ReportNotFoundError`."""
        if kind not in REPORT_KINDS or not self._is_report(kind, name):
            raise ReportNotFoundError(name)
        text = read_note(self._path(kind, name))
        try:
            return split_frontmatter(text, name)[1].strip()
        except FrontmatterError:  # starszy raport dzienny nie ma frontmattera
            return text

    def _names(self, kind: str) -> list[str]:
        paths = (self.dir / REPORT_KINDS[kind][0]).glob("*.md")
        return sorted((p.stem for p in paths if self._is_report(kind, p.stem)), reverse=True)

    def _is_report(self, kind: str, name: str) -> bool:
        """Czy nazwa jest datą, a plik leży w `30 Raporty/` także po rozwinięciu dowiązań."""
        pattern = REPORT_KINDS[kind][1]
        return bool(pattern.fullmatch(name)) and is_note(self._path(kind, name), self.dir)

    def _path(self, kind: str, name: str) -> Path:
        return self.dir / REPORT_KINDS[kind][0] / f"{name}.md"
