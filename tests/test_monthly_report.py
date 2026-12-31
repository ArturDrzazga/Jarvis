"""Testy raportu miesięcznego i rotacji raportów dziennych, z atrapą modelu."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Callable, Iterable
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
SECRET = "wartosc-z-pliku-env"
BODY = """\
## Decyzje

- Raport o 21:00.

## Ustalenia

- Repo jest publiczne.

## Preferencje

Brak.

## Otwarte sprawy

- Test mikrofonu."""


class Setup:
    """Raporty w katalogu tymczasowym; `replies` to kolejne odpowiedzi modelu (ostatnia zostaje)."""

    def __init__(self, tmp_path: Path) -> None:
        self.now = NOW
        self.replies: list[str | Exception] = [BODY]
        self.prompts: list[str] = []
        self.on_query: Callable[[], None] = lambda: None
        self.daily_seen: list[int] = []  # ile raportów dziennych było przy każdym wywołaniu
        self.root = tmp_path / "vault" / "30 Raporty"
        self.daily_dir = self.root / "Dzienne"
        self.store = TaskStore(tmp_path / "vault", clock=self.clock)
        self.usage = UsageLog(tmp_path / "logs", clock=self.clock)
        self.conversations = ConversationLog(tmp_path / "logs", clock=self.clock)
        self.reporter = DailyReporter(
            tmp_path / "vault",
            self.store,
            self.usage,
            self.conversations,
            SecretFilter([SECRET]),
            query_fn=self.query,
            clock=self.clock,
        )

    def clock(self) -> datetime:
        return self.now

    async def query(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        assert options.tools == []
        self.prompts.append(prompt)
        self.on_query()
        self.daily_seen.append(len(self.days()))
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        yield ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id="raport-1",
            result=reply,
        )

    def add_daily(self, days: Iterable[date], talk: str | None = "- Ustalenie: z dnia") -> None:
        self.daily_dir.mkdir(parents=True, exist_ok=True)
        for day in days:
            section = f"## Rozmowy\n\n{talk} {day}\n\n" if talk else ""
            text = f"# Raport dzienny {day}\n\n{section}## Agenci\n\n- Wywołania modelu: 77\n"
            (self.daily_dir / f"{day}.md").write_text(text, encoding="utf-8")

    def days(self) -> list[str]:
        return sorted(path.stem for path in self.daily_dir.glob("*.md"))

    def month_path(self, month: str) -> Path:
        return self.root / "Miesięczne" / f"{month}.md"

    def generate(self, month: str | None = None) -> str:
        return asyncio.run(self.reporter.monthly.generate(month)).read_text(encoding="utf-8")

    def rotate(self) -> list[str]:
        return asyncio.run(self.reporter.monthly.rotate())


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def span(first: str, count: int) -> list[date]:
    """`count` kolejnych dni od `first`."""
    return [date.fromisoformat(first) + timedelta(days=n) for n in range(count)]


def content(report: str) -> str:
    """Raport bez frontmattera."""
    return report.split("---\n", 2)[2].strip()


# --- raport miesięczny ---


def test_report_has_fixed_sections_from_conversations(setup: Setup) -> None:
    setup.add_daily(span("2026-11-29", 3))
    text = setup.generate("2026-11")
    assert setup.month_path("2026-11").read_text(encoding="utf-8") == text
    assert re.match(r"---\ndni: \[29-[0-9a-f]{12}, 30-[0-9a-f]{12}\]\n---\n\n# ", text)
    assert content(text) == f"# Raport miesięczny 2026-11\n\n{BODY}"
    (prompt,) = setup.prompts
    assert "[2026-11-29]\n- Ustalenie: z dnia 2026-11-29" in prompt
    assert "2026-12-01" not in prompt
    assert "77" not in prompt  # sekcja „Agenci” nie jest źródłem


def test_default_month_is_previous(setup: Setup) -> None:
    setup.now = datetime(2027, 1, 1, 21, 0)
    setup.add_daily(span("2026-12-31", 2))
    setup.generate()
    assert setup.month_path("2026-12").is_file()


def test_month_without_daily_reports_is_refused(setup: Setup) -> None:
    with pytest.raises(ReportRefusedError):
        setup.generate("2026-10")
    assert not setup.month_path("2026-10").exists()


def test_month_without_conversations_skips_model(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 2), talk=None)
    assert setup.generate("2026-11").count("Brak.") == 4
    assert setup.prompts == []


def test_answer_is_forced_into_fixed_sections(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 1))
    setup.replies = ["Oto raport:\n# **Otwarte sprawy:**\n- a\n## Inne\n- b\n### decyzje\n- c"]
    assert content(setup.generate("2026-11")) == (
        "# Raport miesięczny 2026-11\n\n## Decyzje\n\n- c\n\n## Ustalenia\n\nBrak.\n\n"
        "## Preferencje\n\nBrak.\n\n## Otwarte sprawy\n\n- a\nInne\n- b"
    )


@pytest.mark.parametrize("reply", [ClaudeSDKError("brak sieci"), " ", "Nie umiem."])
def test_model_failure_keeps_previous_report(setup: Setup, reply: str | Exception) -> None:
    setup.add_daily(span("2026-11-01", 1))
    before = setup.generate("2026-11")
    setup.replies = [reply]
    with pytest.raises(ReportError):
        setup.generate("2026-11")
    assert setup.month_path("2026-11").read_text(encoding="utf-8") == before


def test_secrets_reach_neither_model_nor_report(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 1), talk=f"- {SECRET}")
    setup.replies = [f"## Decyzje\n- {SECRET}"]
    text = setup.generate("2026-11")
    assert SECRET not in setup.prompts[0]
    assert SECRET not in text
    assert HIDDEN in text


def test_secret_in_heading_line_is_hidden_whole(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 1))
    setup.replies = ["## Decyzje\n## FOO_BAR=abc def ghi"]
    text = setup.generate("2026-11")
    assert f"FOO_BAR={HIDDEN}\n" in text
    assert "ghi" not in text


# --- limit słów ---


def long_body(words: int) -> str:
    return f"## Decyzje\n\n- Krótka.\n\n## Ustalenia\n\n{'słowo ' * words}"


def test_too_long_report_is_shortened_once(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 1))
    setup.replies = [long_body(700), BODY]
    assert content(setup.generate("2026-11")).endswith(BODY)
    assert len(setup.prompts) == 2
    assert "Skróć" in setup.prompts[1]


@pytest.mark.parametrize("second", [long_body(650), ClaudeSDKError("limit"), "bez sekcji"])
def test_still_too_long_report_is_trimmed(setup: Setup, second: str | Exception) -> None:
    setup.add_daily(span("2026-11-01", 1))
    setup.replies = [long_body(700), second]
    text = content(setup.generate("2026-11"))
    assert len(text.split()) == 600
    assert "- Krótka.\n" in text  # przycinana jest najdłuższa sekcja
    assert "słowo…\n\n## Preferencje\n\nBrak.\n\n## Otwarte sprawy\n\nBrak." in text
    assert len(setup.prompts) == 2


def test_report_at_limit_is_untouched(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 1))
    fixed = len("# Raport miesięczny 2026-11 ## Decyzje - Krótka. ## Ustalenia".split())
    fixed += len("## Preferencje Brak. ## Otwarte sprawy Brak.".split())
    setup.replies = [long_body(600 - fixed)]
    text = content(setup.generate("2026-11"))
    assert len(text.split()) == 600
    assert "…" not in text
    assert len(setup.prompts) == 1


# --- rotacja ---


def test_thirty_reports_are_kept(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 30))
    assert setup.rotate() == []
    assert len(setup.days()) == 30
    assert setup.prompts == []


def test_monthly_reports_are_written_before_removal(setup: Setup) -> None:
    setup.add_daily(span("2026-10-30", 34))  # 30.10–2.12, do usunięcia 30.10–2.11
    removed = setup.rotate()
    assert removed == ["2026-10-30.md", "2026-10-31.md", "2026-11-01.md", "2026-11-02.md"]
    assert setup.days() == [str(day) for day in span("2026-11-03", 30)]
    assert setup.month_path("2026-10").is_file()
    assert setup.month_path("2026-11").is_file()
    assert not setup.month_path("2026-12").exists()
    # Październik powstał przy komplecie plików, listopad po usunięciu tylko dni października.
    assert setup.daily_seen == [34, 32]
    assert "2026-11-01" in setup.prompts[1]


def test_existing_monthly_report_is_not_repeated(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 31))
    before = setup.generate("2026-11")
    assert setup.rotate() == ["2026-11-01.md"]
    assert len(setup.prompts) == 1
    assert setup.month_path("2026-11").read_text(encoding="utf-8") == before


def test_monthly_report_missing_a_day_is_updated_before_removal(setup: Setup) -> None:
    setup.add_daily(span("2026-11-02", 1))
    setup.generate("2026-11")
    setup.add_daily(span("2026-11-01", 31))
    assert setup.rotate() == ["2026-11-01.md"]
    assert len(setup.prompts) == 2
    assert "z dnia 2026-11-01" in setup.prompts[1]


def test_failed_monthly_report_stops_removal(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 33))
    setup.replies = [ClaudeSDKError("limit")]
    assert setup.rotate() == []
    assert len(setup.days()) == 33


def test_failure_in_one_month_does_not_stop_others(setup: Setup) -> None:
    setup.add_daily(span("2026-10-31", 32))
    setup.replies = [ClaudeSDKError("limit"), BODY]
    assert setup.rotate() == ["2026-11-01.md"]
    assert "2026-10-31" in setup.days()


def test_other_files_and_monthly_reports_are_never_removed(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 31))
    others = [setup.daily_dir / name for name in ("notatka.md", "2026-02-30.md", "2020-01-01 x.md")]
    old_month = setup.month_path("2020-01")
    old_month.parent.mkdir(parents=True)
    for path in [*others, old_month]:
        path.write_text("x", encoding="utf-8")
    assert setup.rotate() == ["2026-11-01.md"]
    assert all(path.is_file() for path in [*others, old_month])


def test_regenerating_keeps_removed_days(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 31))
    setup.rotate()
    setup.replies = ["## Decyzje\n- Nowa wersja."]
    text = setup.generate("2026-11")
    assert "- Test mikrofonu." in setup.prompts[-1]  # poprzednia wersja jest źródłem
    assert "z dnia 2026-11-01" not in setup.prompts[-1]
    assert re.match(r"---\ndni: \[01-\w+, 02-\w+, 03-", text)


def test_report_without_day_list_stays_a_source(setup: Setup) -> None:
    setup.add_daily(span("2026-11-02", 1))
    path = setup.month_path("2026-11")
    path.parent.mkdir(parents=True)
    path.write_text("Ręczna notatka.", encoding="utf-8")
    setup.generate("2026-11")
    setup.generate("2026-11")
    assert "Ręczna notatka." in setup.prompts[0]
    assert "- Test mikrofonu." in setup.prompts[1]


def test_removed_day_recreated_without_conversations_keeps_content(setup: Setup) -> None:
    setup.add_daily(span("2026-11-30", 31))
    assert setup.rotate() == ["2026-11-30.md"]
    setup.add_daily(span("2026-11-30", 1), talk=None)
    for _ in range(2):
        assert content(setup.generate("2026-11")).endswith(BODY)
        assert "- Test mikrofonu." in setup.prompts[-1]
    calls = len(setup.prompts)
    assert setup.rotate() == ["2026-11-30.md"]
    assert len(setup.prompts) == calls


def test_day_changed_after_monthly_report_is_included_before_removal(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 31))
    setup.generate("2026-11")
    setup.add_daily(span("2026-11-01", 1), talk="- Decyzja: wieczorna")
    assert setup.rotate() == ["2026-11-01.md"]
    assert len(setup.prompts) == 2
    assert "Decyzja: wieczorna 2026-11-01" in setup.prompts[1]


def test_day_changed_while_model_writes_is_kept(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 31))
    setup.on_query = lambda: setup.add_daily(span("2026-11-01", 1), talk="- Decyzja: nowa")
    assert setup.rotate() == []
    setup.on_query = lambda: None
    assert setup.rotate() == ["2026-11-01.md"]
    assert "Decyzja: nowa 2026-11-01" in setup.prompts[-1]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Wywołania modelu: 77\n", "Wywołania modelu: 77\n\n## Moje notatki\n\n- ważne\n"),
        ("Wywołania modelu: 77\n", "Wywołania modelu: 77 (ważne)\n"),
        ("## Rozmowy\n", "## Rozmowy \n"),
        ("## Rozmowy\n", "ważne\n\n## Rozmowy\n"),
        ("## Agenci\n", "## Agenci i inne\n"),
        ("# Raport dzienny", "ważne\n# Raport dzienny"),
    ],
)
def test_daily_report_with_own_notes_is_kept(setup: Setup, old: str, new: str) -> None:
    setup.add_daily(span("2026-11-01", 32))
    path = setup.daily_dir / "2026-11-01.md"
    text = path.read_text(encoding="utf-8").replace(old, new)
    path.write_text(text, encoding="utf-8")
    assert setup.rotate() == ["2026-11-02.md"]
    assert path.read_text(encoding="utf-8") == text


def test_note_added_while_model_writes_is_kept(setup: Setup) -> None:
    setup.add_daily(span("2026-11-01", 31))
    path = setup.daily_dir / "2026-11-01.md"
    text = path.read_text(encoding="utf-8") + "\n- dopisek\n"
    setup.on_query = lambda: path.write_text(text, encoding="utf-8") and None
    assert setup.rotate() == []
    assert path.read_text(encoding="utf-8") == text


def test_generated_daily_report_is_removable(setup: Setup) -> None:
    setup.now = datetime(2026, 11, 1, 21, 0)
    setup.conversations.record("cli", "Pytanie", "Odpowiedź", "ok", None)
    setup.replies = ["- **Decyzja:** prawdziwy raport."]
    asyncio.run(setup.reporter.generate())
    setup.now = NOW
    setup.replies = [BODY]
    setup.add_daily(span("2026-11-02", 30))
    assert setup.rotate() == ["2026-11-01.md"]


def test_daily_report_with_own_properties_is_kept(setup: Setup) -> None:
    setup.now = datetime(2026, 11, 1, 21, 0)
    path = asyncio.run(setup.reporter.generate())
    setup.now = NOW
    text = path.read_text(encoding="utf-8").replace("\ndo: ", "\ntags: [ważne]\ndo: ")
    path.write_text(text, encoding="utf-8")
    setup.add_daily(span("2026-11-02", 30))
    assert setup.rotate() == []


def test_daily_report_rotates_old_ones(setup: Setup) -> None:
    setup.add_daily(span("2026-11-29", 30))  # do 28.12
    path = asyncio.run(setup.reporter.generate())
    assert path.is_file()
    assert setup.days() == [str(day) for day in span("2026-11-30", 30)]
    assert setup.month_path("2026-11").is_file()


def test_new_report_for_old_day_is_not_removed_at_once(setup: Setup) -> None:
    setup.add_daily(span("2026-11-30", 30))
    path = asyncio.run(setup.reporter.generate(date(2026, 11, 1)))
    assert path.is_file()
    assert len(setup.days()) == 31


@pytest.mark.parametrize("error", [ClaudeSDKError("limit"), Exception("inny błąd SDK")])
def test_daily_report_survives_failed_rotation(setup: Setup, error: Exception) -> None:
    setup.add_daily(span("2026-11-29", 30))
    setup.replies = [error]
    assert asyncio.run(setup.reporter.generate()).is_file()
    assert len(setup.days()) == 31


# --- API ---


def test_api_monthly_report(setup: Setup) -> None:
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
    client = TestClient(app, headers={TOKEN_HEADER: "token"})
    setup.add_daily(span("2026-11-01", 1))
    response = client.post("/reports/monthly", json={"month": "2026-11"})
    assert response.status_code == 200
    assert response.json() == {"path": str(setup.month_path("2026-11"))}
    assert client.post("/reports/monthly", json={}).json() == response.json()
    assert client.post("/reports/monthly", json={"month": "2026-10"}).status_code == 409
    for bad in ("2026-13", "../2026-11", "2026-11\n"):
        assert client.post("/reports/monthly", json={"month": bad}).status_code == 422
    setup.replies = [ClaudeSDKError("brak sieci")]
    assert client.post("/reports/monthly", json={"month": "2026-11"}).status_code == 503
