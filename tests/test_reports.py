"""Testy raportu dziennego z atrapą modelu: sekcje, liczby, sekrety i błędy."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKError, ResultMessage
from fastapi.testclient import TestClient

from jarvis.api import TOKEN_HEADER, create_app
from jarvis.conversations import ConversationLog
from jarvis.report_base import ReportError, ReportRefusedError
from jarvis.reports import DailyReporter
from jarvis.secret_filter import HIDDEN, SecretFilter
from jarvis.tasks import TaskStore
from jarvis.usage import UsageLog

NOW = datetime(2026, 12, 29, 21, 0)
YESTERDAY = NOW - timedelta(days=1)
SECRET = "wartosc-z-pliku-env"
SUMMARY = "- **Decyzja:** raport codziennie o 21:00."


class FakeModel:
    """Atrapa `query`: zapamiętuje wywołania i zwraca streszczenie albo rzuca błąd."""

    def __init__(self, result: str = SUMMARY, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[tuple[str, ClaudeAgentOptions]] = []

    async def __call__(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        self.calls.append((prompt, options))
        if self.error is not None:
            raise self.error
        yield ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id="raport-1",
            result=self.result,
        )


class Setup:
    """Raporty w katalogu tymczasowym, z czasem, który test może przestawić."""

    def __init__(self, tmp_path: Path) -> None:
        self.now = NOW
        self.model = FakeModel()
        self.vault = tmp_path / "vault"
        self.store = TaskStore(self.vault, clock=self.clock)
        self.usage = UsageLog(tmp_path / "logs", clock=self.clock)
        # Bez filtra wartości, jak w zapisie sprzed dodania sekretu do `.env`.
        self.conversations = ConversationLog(tmp_path / "logs", clock=self.clock)
        self.reporter = DailyReporter(
            self.vault,
            self.store,
            self.usage,
            self.conversations,
            SecretFilter([SECRET]),
            model="haiku",
            query_fn=lambda **kwargs: self.model(**kwargs),
            clock=self.clock,
        )

    def clock(self) -> datetime:
        return self.now

    def talk(self, question: str = "Co dalej?", outcome: str = "ok") -> None:
        self.conversations.record("telegram", question, "Raporty.", outcome, "s-1")

    def talk_at(self, moment: str, question: str) -> None:
        """Rozmowa o podanej godzinie; zegar na niej zostaje."""
        self.now = datetime.fromisoformat(moment)
        self.talk(question)

    def prompt(self) -> str:
        """Ostatnie pytanie do modelu."""
        return self.model.calls[-1][0]

    def generate(self, day: date | None = None) -> str:
        return asyncio.run(self.reporter.generate(day)).read_text(encoding="utf-8")

    def path(self, day: str) -> Path:
        return self.vault / "30 Raporty" / "Dzienne" / f"{day}.md"


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def test_report_has_summary_and_numbers(setup: Setup) -> None:
    setup.talk("Kiedy raport?")
    text = setup.generate()
    assert setup.path("2026-12-29").read_text(encoding="utf-8") == text
    assert text == (
        "---\nod: 2026-12-29T00:00:00\ndo: 2026-12-29T21:00:00\n---\n\n"
        "# Raport dzienny 2026-12-29\n\n"
        f"## Rozmowy\n\n{SUMMARY}\n\n"
        "## Agenci\n\n"
        "- Zadania zrobione: 0\n- Zadania zablokowane: 0\n- Wywołania modelu: 1\n"
    )
    ((prompt, options),) = setup.model.calls
    assert "[21:00] Użytkownik: Kiedy raport?\nJarvis: Raporty." in prompt
    assert options.model == "haiku"
    assert options.tools == []
    assert options.setting_sources == []
    (entry,) = setup.usage.read()
    assert (entry["component"], entry["outcome"]) == ("report", "ok")


@pytest.mark.parametrize("failed_turn", [False, True])
def test_day_without_conversations_skips_model(setup: Setup, failed_turn: bool) -> None:
    if failed_turn:
        setup.talk(outcome="rate_limit")
    text = setup.generate()
    assert "## Rozmowy" not in text
    assert "## Agenci" in text
    assert setup.model.calls == []
    assert setup.usage.read() == []


def test_failed_turns_are_not_summarized(setup: Setup) -> None:
    setup.talk("udane")
    setup.talk("nieudane pytanie", outcome="model_error")
    setup.generate()
    assert "nieudane pytanie" not in setup.model.calls[0][0]


def test_numbers_count_only_the_given_day(setup: Setup) -> None:
    setup.now = YESTERDAY
    done, blocked, retried, old = (setup.store.create(f"Zadanie {n}").id for n in range(4))
    setup.store.claim(old)
    setup.store.update_status(old, "blocked")
    setup.usage.record("friday", 1, "ok")
    setup.now = NOW
    for task_id in (done, retried):
        setup.store.claim(task_id)
    setup.store.update_status(retried, "blocked")
    setup.store.claim(retried, resume_blocked=True)
    for task_id in (done, retried):
        setup.store.update_status(task_id, "review")
        setup.store.update_status(task_id, "done")
    setup.store.claim(blocked)
    setup.store.update_status(blocked, "blocked")
    setup.usage.record("friday", 1, "ok")
    setup.usage.record("reviewer", 1, "ok")
    text = setup.generate()
    assert "zrobione: 2\n" in text
    assert "zablokowane: 1\n" in text
    assert "modelu: 2\n" in text
    text = setup.generate(YESTERDAY.date())
    assert "zrobione: 0\n" in text
    assert "zablokowane: 1\n" in text
    assert "modelu: 1\n" in text


def test_secrets_reach_neither_model_nor_report(setup: Setup) -> None:
    setup.talk(f"Zapamiętaj {SECRET}")
    setup.model.result = f"- Ustalenie: {SECRET}\n- JARVIS_LOCAL_TOKEN=abc123"
    text = setup.generate()
    assert SECRET not in setup.model.calls[0][0]
    assert SECRET not in text
    assert "abc123" not in text
    assert text.count(HIDDEN) == 2


def test_secret_in_heading_line_is_hidden_whole(setup: Setup) -> None:
    setup.talk()
    setup.model.result = "## FOO_BAR=abc def ghi"
    text = setup.generate()
    assert f"FOO_BAR={HIDDEN}\n" in text
    assert "ghi" not in text


def test_headings_in_summary_do_not_split_sections(setup: Setup) -> None:
    setup.talk()
    setup.model.result = "## Agenci\n\n- punkt\n### Inne"
    text = setup.generate()
    headings = [line for line in text.splitlines() if line.startswith("#")]
    assert headings == ["# Raport dzienny 2026-12-29", "## Rozmowy", "## Agenci"]


@pytest.mark.parametrize(
    ("model", "outcome"),
    [
        (FakeModel(error=ClaudeSDKError("brak sieci")), "model_error"),
        (FakeModel(error=Exception("inny błąd SDK")), "model_error"),
        (FakeModel(" "), "ok"),
    ],
)
def test_model_failure_keeps_previous_report(setup: Setup, model: FakeModel, outcome: str) -> None:
    setup.talk()
    before = setup.generate()
    setup.model = model
    with pytest.raises(ReportError):
        setup.generate()
    assert setup.path("2026-12-29").read_text(encoding="utf-8") == before
    assert setup.usage.read()[-1]["outcome"] == outcome


def test_repeated_report_replaces_previous(setup: Setup) -> None:
    setup.generate()
    setup.talk()
    assert SUMMARY in setup.generate()
    assert [path.name for path in setup.path("x").parent.iterdir()] == ["2026-12-29.md"]


def test_summary_survives_when_conversations_are_gone(setup: Setup) -> None:
    setup.talk()
    before = setup.generate()
    (setup.conversations.dir / "2026-12-29.jsonl").unlink()
    with pytest.raises(ReportRefusedError):
        setup.generate()
    assert setup.path("2026-12-29").read_text(encoding="utf-8") == before


def test_future_day_is_refused(setup: Setup) -> None:
    with pytest.raises(ReportRefusedError):
        setup.generate(NOW.date() + timedelta(days=1))
    assert not setup.path("2026-12-30").exists()


# --- okres raportu ---


def test_first_report_covers_only_its_day(setup: Setup) -> None:
    setup.talk_at("2026-12-28T23:59:59", "wczorajsze")
    setup.talk_at("2026-12-29T00:00:00", "dzisiejsze")
    setup.now = NOW
    setup.generate()
    assert "dzisiejsze" in setup.prompt()
    assert "wczorajsze" not in setup.prompt()


def test_talks_after_report_time_go_to_next_report(setup: Setup) -> None:
    setup.talk_at("2026-12-29T20:00:00", "przed raportem")
    setup.now = NOW
    setup.generate()
    setup.talk_at("2026-12-29T22:30:00", "wieczorne")
    setup.talk_at("2026-12-30T09:00:00", "poranne")
    setup.now = NOW + timedelta(days=1)
    text = setup.generate()
    assert text.startswith("---\nod: 2026-12-29T21:00:00\ndo: 2026-12-30T21:00:00\n---\n")
    assert "przed raportem" not in setup.prompt()
    evening, morning = setup.prompt().split("Dzień 2026-12-30:")
    assert "Dzień 2026-12-29:\n\n[22:30] Użytkownik: wieczorne" in evening
    assert "[09:00] Użytkownik: poranne" in morning


def test_talks_from_days_without_report_are_included(setup: Setup) -> None:
    setup.generate()
    setup.talk_at("2026-12-31T12:00:00", "z dnia bez raportu")
    setup.now = datetime(2027, 1, 2, 21, 0)
    setup.generate()
    assert "z dnia bez raportu" in setup.prompt()


def test_talk_in_the_second_of_report_is_not_lost(setup: Setup) -> None:
    setup.now = NOW.replace(microsecond=100)
    setup.generate()
    setup.now = NOW.replace(microsecond=900)
    setup.talk("w tej samej sekundzie")
    setup.now = NOW + timedelta(days=1)
    setup.generate()
    assert "w tej samej sekundzie" in setup.prompt()


def test_repeated_report_keeps_start_and_moves_end(setup: Setup) -> None:
    setup.now = YESTERDAY
    setup.generate()
    setup.now = NOW
    setup.generate()
    setup.talk_at("2026-12-29T22:00:00", "późne")
    text = setup.generate()
    assert text.startswith("---\nod: 2026-12-28T21:00:00\ndo: 2026-12-29T22:00:00\n---\n")
    assert "późne" in setup.prompt()


def test_repeated_past_report_ends_where_next_one_starts(setup: Setup) -> None:
    setup.talk_at("2026-12-28T20:00:00", "przed raportem")
    setup.now = YESTERDAY
    setup.generate()
    setup.talk_at("2026-12-28T22:00:00", "wieczorne")
    setup.now = NOW
    setup.generate()
    text = setup.generate(YESTERDAY.date())
    assert "\ndo: 2026-12-28T21:00:00\n" in text
    assert "wieczorne" not in setup.prompt()


def test_past_report_without_next_one_covers_whole_day(setup: Setup) -> None:
    setup.talk_at("2026-12-28T23:00:00", "wieczorne")
    setup.now = NOW
    text = setup.generate(YESTERDAY.date())
    assert "\ndo: 2026-12-28T23:59:59\n" in text
    assert "wieczorne" in setup.prompt()
    setup.now = NOW
    assert setup.generate().startswith("---\nod: 2026-12-28T23:59:59\n")


@pytest.mark.parametrize(
    ("header", "start"),
    [
        ("", "2026-12-28T00:00:00"),  # raport sprzed pól `od` i `do`
        ("---\ndo: jutro\n---\n", "2026-12-28T00:00:00"),
        ("---\ndo: 2027-05-01T10:00:00\n---\n", "2026-12-28T00:00:00"),
        ("---\ndo: 2026-12-28\n---\n", "2026-12-28T00:00:00"),
        ("---\ndo: 2026-12-28T21:00\n---\n", "2026-12-28T21:00:00"),  # zapis Obsidiana
        ('---\ndo: "2026-12-28 21:00:00"\n---\n', "2026-12-28T21:00:00"),
    ],
)
def test_start_from_previous_report_header(setup: Setup, header: str, start: str) -> None:
    path = setup.path("2026-12-28")
    path.parent.mkdir(parents=True)
    path.write_text(f"{header}# Raport dzienny 2026-12-28\n", encoding="utf-8")
    assert setup.generate().startswith(f"---\nod: {start}\n")


# --- API ---


def _post(setup: Setup, body: dict[str, Any]) -> Any:
    unused: Any = None
    app = create_app(
        unused,
        unused,
        setup.store,
        unused,
        setup.usage,
        unused,
        setup.conversations,
        setup.reporter,
        "token",
    )
    return TestClient(app).post("/reports/daily", json=body, headers={TOKEN_HEADER: "token"})


def test_api_writes_report_for_given_day(setup: Setup) -> None:
    response = _post(setup, {"day": "2026-12-28"})
    assert response.status_code == 200
    assert response.json() == {"path": str(setup.path("2026-12-28"))}
    assert setup.path("2026-12-28").is_file()


def test_api_defaults_to_today(setup: Setup) -> None:
    assert _post(setup, {"day": None}).json() == {"path": str(setup.path("2026-12-29"))}


def test_api_errors(setup: Setup) -> None:
    assert _post(setup, {"day": "2026-12-30"}).status_code == 409
    assert _post(setup, {"day": "wczoraj"}).status_code == 422
    setup.talk()
    setup.model = FakeModel(error=ClaudeSDKError("brak sieci"))
    response = _post(setup, {})
    assert response.status_code == 503
    assert "modelem" in response.json()["detail"]
