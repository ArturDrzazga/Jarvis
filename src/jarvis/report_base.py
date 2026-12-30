"""Wspólne części raportów: foldery, błędy, wywołanie modelu bez narzędzi i zapis pliku."""

from __future__ import annotations

import logging
import os
import re
import time
from datetime import date
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, query

from jarvis.engine import OUTCOME_FAILURE, OUTCOME_OK, QueryFn, Turn
from jarvis.frontmatter import FrontmatterError, split_frontmatter
from jarvis.secret_filter import SecretFilter
from jarvis.usage import UsageLog

REPORTS_DIR = "30 Raporty"
DAILY_DIR = "Dzienne"
MONTHLY_DIR = "Miesięczne"
CONVERSATIONS_HEADING = "## Rozmowy"
AGENTS_HEADING = "## Agenci"
# Pola frontmattera raportu dziennego: początek i koniec okresu rozmów.
START_FIELD = "od"
END_FIELD = "do"
COMPONENT = "report"
DAILY_TITLE = "# Raport dzienny {day}"
AGENTS_LINE = re.compile(r"- (?:Zadania zrobione|Zadania zablokowane|Wywołania modelu): \d+")
DAY_FILE = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})\.md")
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+", re.MULTILINE)
EMPTY_TEXT = "Model nie zwrócił treści raportu. Spróbuj ponownie."

logger = logging.getLogger(__name__)


class ReportError(Exception):
    """Model nie napisał treści (np. limit), więc raport nie powstał; można ponowić."""


class ReportRefusedError(ValueError):
    """Tego raportu nie można zrobić (komunikat po polsku)."""


class ReportModel:
    """Wywołania modelu dla raportów: bez narzędzi, z filtrem sekretów i licznikiem użycia."""

    def __init__(
        self,
        usage: UsageLog,
        secrets: SecretFilter,
        model: str | None = None,
        query_fn: QueryFn = query,
    ) -> None:
        self.model = model
        self._usage = usage
        self._secrets = secrets
        self._query = query_fn

    async def ask(self, system_prompt: str, prompt: str) -> str:
        """Odpowiedź modelu; sekrety znikają z pytania i odpowiedzi. Błąd → `ReportError`.

        Po usunięciu nagłówków z odpowiedzi trzeba użyć `clean` jeszcze raz: filtr rozpoznaje
        wpis `.env` tylko od początku linii.
        """
        turn = Turn(None)
        outcome = OUTCOME_FAILURE
        options = build_options(system_prompt, self.model)
        started = time.perf_counter()
        try:
            try:
                async for item in self._query(prompt=self.clean(prompt), options=options):
                    turn.observe(item)
                reply = turn.reply()
            except Exception as error:  # SDK rzuca też zwykłe `Exception`, a brak wyniku to błąd
                logger.warning("Błąd modelu w raporcie: %s: %s", type(error).__name__, error)
                turn.observe_error(error)
                reply = turn.reply()
            outcome = reply.outcome
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000)
            self._usage.record(COMPONENT, duration_ms, outcome, session_id=turn.session_id)
        if reply.outcome != OUTCOME_OK:
            raise ReportError(reply.text)
        if not reply.text.strip():
            raise ReportError(EMPTY_TEXT)
        return self.clean(reply.text)

    def clean(self, text: str) -> str:
        """Tekst z ukrytymi sekretami."""
        return self._secrets.clean(text)


def build_options(system_prompt: str, model: str | None) -> ClaudeAgentOptions:
    """Sesja pisania raportu: żadnych narzędzi ani ustawień z dysku."""
    return ClaudeAgentOptions(
        system_prompt=system_prompt,
        tools=[],
        strict_mcp_config=True,
        permission_mode="dontAsk",
        setting_sources=[],
        model=model,
    )


def daily_reports(daily_dir: Path) -> dict[date, Path]:
    """Pliki `YYYY-MM-DD.md` z `Dzienne/`; inne pliki są pomijane."""
    if not daily_dir.is_dir():
        return {}
    days = ((_file_day(path), path) for path in daily_dir.iterdir())
    return {day: path for day, path in days if day is not None}


def _file_day(path: Path) -> date | None:
    """Dzień z nazwy raportu dziennego; `None`, gdy to inny plik."""
    match = DAY_FILE.fullmatch(path.name)
    if match is None or not path.is_file():
        return None
    try:
        return date.fromisoformat(match[1])
    except ValueError:
        return None


def section(path: Path, heading: str) -> str:
    """Treść sekcji `heading` raportu dziennego (pusta, gdy sekcji nie ma)."""
    lines = path.read_text("utf-8", errors="replace").splitlines()
    if heading not in lines:
        return ""
    lines = lines[lines.index(heading) + 1 :]
    if AGENTS_HEADING in lines:  # zawsze ostatnia sekcja
        lines = lines[: lines.index(AGENTS_HEADING)]
    return "\n".join(lines).strip()


def has_only_generated_parts(path: Path, day: date) -> bool:
    """Czy poza sekcją „Rozmowy” raport dzienny ma tylko to, co zapisuje kod (bez dopisków)."""
    text = path.read_text("utf-8", errors="replace")
    try:
        meta, body = split_frontmatter(text, path.name)
    except FrontmatterError:  # raport w starszym formacie, bez okresu
        meta, body = {}, text
    if not meta.keys() <= {START_FIELD, END_FIELD}:
        return False
    lines = [line for line in body.splitlines() if line.strip()]
    if AGENTS_HEADING not in lines:
        return False
    agents = lines.index(AGENTS_HEADING)
    before, after = lines[:agents], lines[agents + 1 :]
    if before[:1] != [DAILY_TITLE.format(day=day)] or before[1:2] not in (
        [],
        [CONVERSATIONS_HEADING],
    ):
        return False
    return all(AGENTS_LINE.fullmatch(line) for line in after)


def write_report(path: Path, text: str) -> None:
    """Zapisz raport atomowo (plik tymczasowy + zamiana)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(temp, path)
