"""Wspólne części raportów: foldery, błędy, wywołanie modelu bez narzędzi i zapis pliku."""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKError, query

from jarvis.engine import OUTCOME_FAILURE, OUTCOME_OK, QueryFn, Turn
from jarvis.secret_filter import SecretFilter
from jarvis.usage import UsageLog

REPORTS_DIR = "30 Raporty"
DAILY_DIR = "Dzienne"
MONTHLY_DIR = "Miesięczne"
CONVERSATIONS_HEADING = "## Rozmowy"
AGENTS_HEADING = "## Agenci"
COMPONENT = "report"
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
            except (ClaudeSDKError, OSError) as error:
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


def section(path: Path, heading: str) -> str:
    """Treść sekcji `heading` raportu dziennego (pusta, gdy sekcji nie ma)."""
    lines = path.read_text("utf-8", errors="replace").splitlines()
    if heading not in lines:
        return ""
    lines = lines[lines.index(heading) + 1 :]
    if AGENTS_HEADING in lines:  # zawsze ostatnia sekcja
        lines = lines[: lines.index(AGENTS_HEADING)]
    return "\n".join(lines).strip()


def write_report(path: Path, text: str) -> None:
    """Zapisz raport atomowo (plik tymczasowy + zamiana)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(temp, path)
