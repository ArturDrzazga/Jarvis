"""Testy harmonogramu raportów z przestawianym zegarem i atrapą modelu."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, time
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKError, ResultMessage
from fastapi.testclient import TestClient

from jarvis import report_schedule
from jarvis.api import create_app
from jarvis.conversations import ConversationLog
from jarvis.events import EventLog
from jarvis.report_schedule import STATE_FILE_NAME, ReportScheduler, digest
from jarvis.reports import DailyReporter
from jarvis.secret_filter import SecretFilter
from jarvis.tasks import TaskStore
from jarvis.usage import UsageLog

DAILY = "- **Decyzja:** raport o `21:00`."
MONTHLY = "## Decyzje\n\n- Raport o 21:00."


class Setup:
    """Usługa z raportami w katalogu tymczasowym; `restart` tworzy nowy harmonogram i dziennik."""

    def __init__(self, tmp_path: Path) -> None:
        self.now = datetime(2026, 12, 29, 20, 59)
        self.error: Exception | None = None
        self.prompts: list[str] = []
        self.logs = tmp_path / "logs"
        self.root = tmp_path / "vault" / "30 Raporty"
        self.store = TaskStore(tmp_path / "vault", clock=self.clock)
        self.conversations = ConversationLog(self.logs, clock=self.clock)
        self.restart()

    def restart(self) -> None:
        self.events = EventLog(self.logs, clock=self.clock)
        self.reports = DailyReporter(
            self.root.parent,
            self.store,
            UsageLog(self.logs, clock=self.clock),
            self.conversations,
            SecretFilter(),
            query_fn=self.query,
            clock=self.clock,
        )
        self.scheduler = ReportScheduler(
            self.reports, self.events, self.logs, time(21, 0), clock=self.clock
        )

    def clock(self) -> datetime:
        return self.now

    async def query(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        yield ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id="raport-1",
            result=MONTHLY if "<streszczenia>" in prompt else DAILY,
        )

    def talk(self) -> None:
        self.conversations.record("cli", "Co dalej?", "Raporty.", "ok", "s-1")

    def tick(self, at: str | None = None) -> None:
        """Jedno sprawdzenie harmonogramu, opcjonalnie po przestawieniu zegara."""
        if at is not None:
            self.now = datetime.fromisoformat(at)
        asyncio.run(self.scheduler.run_due())

    def daily(self) -> list[str]:
        return sorted(path.stem for path in (self.root / "Dzienne").glob("*.md"))

    def monthly(self) -> list[str]:
        return sorted(path.stem for path in (self.root / "Miesięczne").glob("*.md"))

    def sent(self) -> list[str]:
        """Dni raportów zgłoszonych botowi."""
        return [event["day"] for event in self.events.after(0)]

    def done(self, daily: str, monthly: str) -> None:
        """Stan po wcześniejszych raportach."""
        self.logs.mkdir(exist_ok=True)
        state = f'{{"daily": "{daily}", "monthly": "{monthly}"}}'
        (self.logs / STATE_FILE_NAME).write_text(state, encoding="utf-8")
        self.restart()


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    setup = Setup(tmp_path)
    setup.done("2026-12-28", "2026-11")
    return setup


def test_daily_report_waits_for_its_time(setup: Setup) -> None:
    setup.talk()
    setup.tick("2026-12-29T20:59:59")
    assert setup.daily() == []
    setup.tick("2026-12-29T21:00")
    setup.tick("2026-12-29T21:01")
    assert setup.daily() == setup.sent() == ["2026-12-29"]
    assert len(setup.prompts) == 1
    setup.tick("2026-12-30T21:00")
    assert setup.daily() == setup.sent() == ["2026-12-29", "2026-12-30"]


def test_restart_does_not_repeat_reports(setup: Setup) -> None:
    setup.talk()
    setup.tick("2026-12-29T21:00")
    setup.restart()
    setup.tick("2026-12-29T21:05")
    setup.restart()
    setup.tick("2026-12-30T08:00")
    assert setup.sent() == ["2026-12-29"]
    assert len(setup.prompts) == 1


def test_scheduled_report_replaces_earlier_manual_one(setup: Setup) -> None:
    setup.now = datetime(2026, 12, 29, 10, 0)
    asyncio.run(setup.reports.generate())
    setup.talk()
    setup.tick("2026-12-29T21:00")
    text = (setup.root / "Dzienne" / "2026-12-29.md").read_text(encoding="utf-8")
    assert "## Rozmowy" in text


def test_missed_report_is_made_after_start(setup: Setup) -> None:
    setup.talk()
    setup.tick("2026-12-30T08:00")
    assert setup.daily() == setup.sent() == ["2026-12-29"]


def test_missed_report_does_not_replace_existing_file(setup: Setup) -> None:
    setup.talk()
    asyncio.run(setup.reports.generate())
    setup.tick("2026-12-30T08:00")
    assert len(setup.prompts) == 1
    assert setup.sent() == []


def test_monthly_report_on_first_day_replaces_older_version(setup: Setup) -> None:
    setup.now = datetime(2026, 12, 31, 12, 0)
    setup.talk()
    asyncio.run(setup.reports.generate())
    asyncio.run(setup.reports.monthly.generate("2026-12"))
    setup.tick("2026-12-31T21:00")
    before = len(setup.prompts)
    setup.tick("2027-01-01T00:00")
    setup.restart()
    setup.tick("2027-01-01T00:01")
    setup.tick("2027-01-02T00:01")
    assert setup.monthly() == ["2026-12"]
    assert len([p for p in setup.prompts[before:] if "<streszczenia>" in p]) == 1


def test_missed_monthly_report_includes_missed_daily_one(setup: Setup) -> None:
    setup.now = datetime(2026, 12, 31, 12, 0)
    setup.talk()
    setup.tick("2027-01-01T09:00")
    assert setup.daily() == ["2026-12-31"]
    assert "[2026-12-31]" in setup.prompts[-1]
    assert setup.monthly() == ["2026-12"]


def test_late_monthly_report_only_when_missing(setup: Setup) -> None:
    setup.now = datetime(2026, 12, 31, 12, 0)
    setup.talk()
    asyncio.run(setup.reports.generate())
    setup.done("2027-01-04", "2026-11")
    setup.tick("2027-01-05T09:00")
    assert setup.monthly() == ["2026-12"]
    setup.done("2027-01-04", "2026-11")
    before = len(setup.prompts)
    setup.tick("2027-01-05T09:01")
    assert len(setup.prompts) == before


def test_month_without_daily_reports_is_skipped(setup: Setup) -> None:
    setup.done("2027-01-04", "2026-11")
    setup.tick("2027-01-05T09:00")
    assert setup.monthly() == []
    assert '"monthly": "2026-12"' in (setup.logs / STATE_FILE_NAME).read_text(encoding="utf-8")


def test_model_error_is_retried_later(setup: Setup, caplog: pytest.LogCaptureFixture) -> None:
    setup.talk()
    setup.error = ClaudeSDKError("brak sieci")
    setup.tick("2026-12-29T21:00")
    setup.error = None
    setup.tick("2026-12-29T21:29")
    assert setup.daily() == setup.sent() == []
    assert len(setup.prompts) == 1
    assert "nie powstał" in caplog.text
    setup.tick("2026-12-29T21:30")
    assert setup.daily() == setup.sent() == ["2026-12-29"]


@pytest.mark.parametrize("state", ["", "[]", '{"daily": "zzz", "monthly": 7}'])
def test_broken_state_does_not_stop_reports(setup: Setup, state: str) -> None:
    (setup.logs / STATE_FILE_NAME).write_text(state, encoding="utf-8")
    setup.restart()
    setup.tick("2026-12-29T21:00")
    assert setup.daily() == ["2026-12-29"]


def test_unwritable_state_does_not_repeat_report(setup: Setup) -> None:
    (setup.logs / STATE_FILE_NAME).unlink()
    (setup.logs / STATE_FILE_NAME).mkdir()
    setup.tick("2026-12-29T21:00")
    setup.tick("2026-12-29T21:01")
    assert setup.sent() == ["2026-12-29"]


def test_manual_and_scheduled_report_do_not_overlap(setup: Setup) -> None:
    setup.talk()
    running = 0
    plain = setup.query

    async def slow(**kwargs: Any) -> AsyncIterator[Any]:
        nonlocal running
        running += 1
        assert running == 1
        await asyncio.sleep(0.01)
        async for item in plain(**kwargs):
            yield item
        running -= 1

    setup.query = slow  # type: ignore[method-assign]
    setup.restart()

    async def scenario() -> None:
        setup.now = datetime(2026, 12, 29, 21, 0)
        await asyncio.gather(setup.reports.generate(), setup.scheduler.run_due())

    asyncio.run(scenario())
    assert len(setup.prompts) == 2


def test_digest_is_short_plain_text(tmp_path: Path) -> None:
    path = tmp_path / "raport.md"
    talks = "\n".join(f"- **Decyzja:** `{n}`" for n in range(1, 8))
    path.write_text(f"# R\n\n## Rozmowy\n\n{talks}\n\n## Agenci\n\n- Zadania: 1\n", "utf-8")
    assert digest(path) == (
        "- Decyzja: 1\n- Decyzja: 2\n- Decyzja: 3\n- Decyzja: 4\n- Decyzja: 5\n"
        "… więcej w raporcie (2)\n\n- Zadania: 1"
    )
    path.write_text("# R\n\n## Agenci\n\n- Zadania: 1\n", "utf-8")
    assert digest(path) == "- Zadania: 1"


def test_service_runs_the_schedule_and_stops_it(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(report_schedule, "CHECK_INTERVAL_S", 0.001)
    ticks: list[int] = []
    cancelled: list[bool] = []

    class Scheduler:
        async def watch(self) -> None:
            ticks.append(1)
            try:
                await setup.scheduler.watch()
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

    setup.now = datetime(2026, 12, 29, 21, 0)
    unused: Any = None
    scheduler: Any = Scheduler()
    app = create_app(
        unused, unused, setup.store, unused, unused, setup.events, unused, unused, "t", scheduler
    )
    with TestClient(app) as client:
        for _ in range(500):
            if client.get("/events", headers={"X-Jarvis-Token": "t"}).json()["last"]:
                break
    assert setup.daily() == ["2026-12-29"]
    assert (ticks, cancelled) == ([1], [True])
