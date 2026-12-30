"""Prywatna podpowiedź słownictwa: słowa, które rozpoznawanie mowy ma zapisywać poprawnie."""

from __future__ import annotations

import logging
import re
from pathlib import Path

HINTS_FILE = "stt-hints.txt"

# `#` zaczyna komentarz na początku linii i po odstępie, więc „C#” działa.
_COMMENT = re.compile(r"(?:^|\s)#.*")

logger = logging.getLogger(__name__)


def load_stt_hints(private_dir: Path) -> str | None:
    """Wczytaj `stt-hints.txt` (jedno słowo w linii) jako „słowo, słowo”.

    Brak pliku lub słów → `None`. Nieczytelny plik daje ostrzeżenie, ale nie wyłącza głosu.
    """
    path = private_dir / HINTS_FILE
    try:
        text = path.read_text(encoding="utf-8-sig")  # Notatnik Windows może dodać BOM
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("Nie można wczytać podpowiedzi słownictwa %s: %s", path, exc)
        return None
    words = (_COMMENT.sub("", line).strip() for line in text.splitlines())
    return ", ".join(word for word in words if word) or None
