"""Prywatny słownik wymowy: podmiana słów na zapis fonetyczny tuż przed syntezą mowy."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from pathlib import Path

from jarvis.voice.speech import ABBREVIATIONS

PRONUNCIATION_FILE = "pronunciation.txt"

# `#` zaczyna komentarz na początku linii i po odstępie, więc „C# = si szarp” działa.
_COMMENT = re.compile(r"(?:^|\s)#.*")
_ABBREVIATION_DOT = re.compile(r"\.\s+(\S)")

logger = logging.getLogger(__name__)


class Pronunciation:
    """Podmienia całe słowa (lub frazy) bez względu na wielkość liter."""

    def __init__(self, entries: Mapping[str, str]) -> None:
        self._entries = {_key(word): spoken for word, spoken in entries.items()}
        # Najdłuższe najpierw, żeby „Claude Code” wygrało z „Claude”.
        words = sorted(self._entries, key=len, reverse=True)
        alternatives = "|".join(r"\s+".join(map(re.escape, word.split())) for word in words)
        self._pattern = (
            re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)", re.IGNORECASE) if words else None
        )

    def apply(self, text: str) -> str:
        """Tekst do syntezy; wynik podmiany nie jest podmieniany ponownie."""
        if self._pattern is None:
            return text
        return self._pattern.sub(self._replace, text)

    def _replace(self, match: re.Match[str]) -> str:
        if _is_abbreviation(match):
            return match[0]
        return self._entries.get(_key(match[0]), match[0])


def _key(word: str) -> str:
    """Postać słowa do porównań: małe litery i pojedyncze spacje."""
    return " ".join(word.lower().split())


def _is_abbreviation(match: re.Match[str]) -> bool:
    """Czy to skrót w środku zdania: „ok. 5 osób” znaczy „około”, a nie „okej”."""
    word = match[0]
    if word.isupper() or f"{word.lower()}." not in ABBREVIATIONS:
        return False
    following = _ABBREVIATION_DOT.match(match.string, match.end())
    return following is not None and not following[1].isupper()


def load_pronunciation(private_dir: Path) -> Pronunciation:
    """Wczytaj `pronunciation.txt` (`słowo = wymowa`). Brak pliku → brak podmian.

    Błędna linia lub nieczytelny plik daje ostrzeżenie, ale nie wyłącza głosu.
    """
    path = private_dir / PRONUNCIATION_FILE
    try:
        text = path.read_text(encoding="utf-8-sig")  # Notatnik Windows może dodać BOM
    except FileNotFoundError:
        return Pronunciation({})
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Nie można wczytać słownika wymowy %s: %s", path, exc)
        return Pronunciation({})
    entries: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), start=1):
        line = _COMMENT.sub("", raw).strip()
        if not line:
            continue
        word, _, spoken = (part.strip() for part in line.partition("="))
        if word and spoken:
            entries[word] = spoken
        else:
            logger.warning("Słownik wymowy: pominięto linię %d (format: słowo = wymowa)", number)
    return Pronunciation(entries)
