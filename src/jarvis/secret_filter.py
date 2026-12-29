"""Ukrywanie sekretów w tekstach, które wychodzą do Telegrama lub trafiają do zapisu rozmów."""

from __future__ import annotations

import re
from collections.abc import Iterable

HIDDEN = "[ukryto]"

# Wartość po `=`: w cudzysłowie albo do pierwszego odstępu.
_VALUE = r"""(?:"[^"\n]*"|'[^'\n]*'|\S+)"""
_ENV_NAME = r"[A-Z][A-Z0-9_]{2,}"
_SECRET_NAME = (
    r"(?:token|api[_-]?key|secret|sekret|passw(?:or)?d|(?<![a-z])pass(?![a-z])|has[łl]o|klucz|credential)"
    r"[A-Za-z0-9_]{0,40}"  # granica długości: bez niej koszt rośnie kwadratowo
)
_QUOTES = r"""["'`*]*"""
# Wartość po dwukropku musi wyglądać na sekret, żeby nie ukrywać zwykłych zdań: ma cyfrę
# (z literą od 5 znaków, bez litery od 8) albo jest jedynym, długim słowem w linii.
_LISTED_VALUE = (
    r"(?:(?=\S*\d)(?:\S{8,}|(?=\S*[a-z])\S{5,})"
    r"|[!-~]{12,}(?=[ \t]*(?:\n|\Z)))"
)

# Pierwsza grupa (jeśli jest) zostaje w tekście, reszta dopasowania znika.
_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        # Klucz prywatny, także ucięty przed końcem.
        r"()-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----[\s\S]*?"
        r"(?:-----END [A-Z0-9 ]*PRIVATE KEY[A-Z ]*-----|\Z)",
        # Linia w stylu `.env`: wartość może zawierać spacje.
        rf"(?m)^([ \t>*-]*(?:export |set |\$env:)?{_ENV_NAME}=)(?!=).+$",
        r"(?m)^([ \t>*-]*(?:JARVIS|TELEGRAM|FRIDAY)_[A-Z0-9_]+[ \t]*=[ \t]*)(?!=)\S.*$",
        rf"(?<![A-Za-z0-9_])({_ENV_NAME}=)(?!=){_VALUE}",
        # `token = ...`, `"api_key": "..."`, `**Hasło:** ...`
        rf"(?i)({_SECRET_NAME}{_QUOTES}[ \t]*=[ \t]*)(?!=){_VALUE}",
        rf"(?i)({_SECRET_NAME}{_QUOTES}[ \t]*:[\s\"'`*]*){_LISTED_VALUE}",
        r"(?i)(\bbearer\s+)(?=\S*\d)\S{8,}",
        # Hasło w adresie: `https://login:hasło@host`.
        r"(://)[^\s/:@]+:[^\s/@]+(?=@)",
        # Token bota Telegram, także w adresie `/bot<token>/`.
        r"()(?<!\d)\d{6,}:[A-Za-z0-9_-]{30,}",
        # Klucze ze znanym początkiem (Anthropic, OpenAI, GitHub, GitLab, Slack, AWS, Google...).
        r"()(?<![A-Za-z0-9])(?:sk-|gh[a-z]_|github_pat_|glpat-|xox[a-z]-|hf_|npm_|pypi-|AKIA|AIza"
        r"|ya29\.)[A-Za-z0-9_-]{12,}",
        r"()(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)?",  # JWT
        # Długi losowy ciąg: małe i wielkie litery z cyframi albo jeden człon z cyframi (hex).
        r"()(?<![A-Za-z0-9_-])(?=[A-Za-z_-]*\d)(?=[A-Z0-9_-]*[a-z])(?=[a-z0-9_-]*[A-Z])"
        r"[A-Za-z0-9_-]{32,}",
        r"()(?<![A-Za-z0-9])(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{32,}",
    )
)


class SecretFilter:
    """Zastępuje `HIDDEN` znane sekrety i wszystko, co wygląda na token, klucz lub wpis `.env`.

    `values` to dokładne wartości do ukrycia. Bez nich działają same wzorce.
    """

    def __init__(self, values: Iterable[str] = ()) -> None:
        # Najdłuższe najpierw: krótsza wartość może być częścią dłuższej.
        known = sorted({value for value in values if value}, key=len, reverse=True)
        self._known = re.compile("|".join(map(re.escape, known)), re.IGNORECASE) if known else None

    def clean(self, text: str) -> str:
        """Tekst bez sekretów; ponowne czyszczenie niczego już nie zmienia."""
        if self._known is not None:
            text = self._known.sub(HIDDEN, text)
        for pattern in _PATTERNS:
            text = pattern.sub(rf"\g<1>{HIDDEN}", text)
        return text
