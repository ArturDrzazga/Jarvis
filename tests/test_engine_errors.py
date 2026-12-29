"""Testy silnika przy błędzie limitu i sieci oraz zapisu licznika (atrapa SDK, bez modelu)."""

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    CLIConnectionError,
    ProcessError,
    RateLimitEvent,
    RateLimitInfo,
    ResultError,
    ResultMessage,
    TextBlock,
)

from jarvis.decisions import DecisionLog
from jarvis.engine import MODEL_ERROR_TEXT, ConversationEngine, Reply
from jarvis.inbox import InboxStore
from jarvis.memory import Memory
from jarvis.preferences import JarvisPreferences
from jarvis.profile import ProfileReader
from jarvis.tasks import TaskStore
from jarvis.usage import UsageLog

RESETS_AT = 1_797_400_800


def result(
    session_id: str = "s-1",
    text: str | None = "Dzień dobry.",
    is_error: bool = False,
    status: int | None = None,
) -> ResultMessage:
    return ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=is_error,
        num_turns=1,
        session_id=session_id,
        result=text,
        api_error_status=status,
    )


def rate_event(status: str, resets_at: int | None = RESETS_AT) -> RateLimitEvent:
    info = RateLimitInfo(status=status, resets_at=resets_at)  # type: ignore[arg-type]
    return RateLimitEvent(rate_limit_info=info, uuid="u", session_id="s-1")


class ScriptedQuery:
    """Atrapa `query`: zwraca podane wiadomości, potem opcjonalnie rzuca wyjątek."""

    def __init__(self, messages: list[Any], error: BaseException | None = None) -> None:
        self.messages = messages
        self.error = error

    async def __call__(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        for message in self.messages:
            yield message
        if self.error is not None:
            raise self.error


def run(tmp_path: Path, fake: ScriptedQuery, session_id: str | None = None) -> Reply:
    engine = ConversationEngine(
        TaskStore(tmp_path / "vault"),
        InboxStore(tmp_path / "vault"),
        ProfileReader(tmp_path / "vault"),
        Memory(tmp_path / "vault"),
        DecisionLog(tmp_path / "vault"),
        JarvisPreferences(tmp_path / "vault", DecisionLog(tmp_path / "vault")),
        tmp_path / "private",
        usage(tmp_path),
        query_fn=fake,
    )
    return asyncio.run(engine.chat("Cześć", session_id=session_id))


def usage(tmp_path: Path) -> UsageLog:
    return UsageLog(tmp_path / "logs")


def single_entry(tmp_path: Path) -> dict[str, object]:
    entries = usage(tmp_path).read()
    assert len(entries) == 1
    return entries[0]


def expected_hour() -> str:
    return datetime.fromtimestamp(RESETS_AT).strftime("%H:%M")


def test_success_is_recorded(tmp_path: Path) -> None:
    reply = run(tmp_path, ScriptedQuery([result()]))
    assert reply == Reply("s-1", "Dzień dobry.", "ok")
    entry = single_entry(tmp_path)
    assert entry["component"] == "jarvis"
    assert entry["session_id"] == "s-1"
    assert entry["task_id"] is None
    assert entry["outcome"] == "ok"
    assert isinstance(entry["duration_ms"], int) and entry["duration_ms"] >= 0
    assert datetime.fromisoformat(str(entry["time"])).tzinfo is not None


def test_rate_limit_result_429(tmp_path: Path) -> None:
    fake = ScriptedQuery([result(text="API Error: 429", is_error=True, status=429)])
    reply = run(tmp_path, fake)
    assert reply.outcome == "rate_limit"
    assert reply.session_id == "s-1"
    assert "limit" in reply.text and "później" in reply.text
    assert "API Error" not in reply.text
    assert single_entry(tmp_path)["outcome"] == "rate_limit"


def test_rate_limit_result_error_exception_with_reset_hour(tmp_path: Path) -> None:
    error = ResultError(
        "błąd", data={"api_error_status": 429, "session_id": "s-2", "is_error": True}, exit_code=1
    )
    fake = ScriptedQuery([rate_event("rejected")], error=error)
    reply = run(tmp_path, fake)
    assert reply.outcome == "rate_limit"
    assert reply.session_id == "s-2"
    assert f"po {expected_hour()}" in reply.text
    entry = single_entry(tmp_path)
    assert (entry["outcome"], entry["session_id"]) == ("rate_limit", "s-2")


def test_rate_limit_from_assistant_error(tmp_path: Path) -> None:
    message = AssistantMessage(content=[TextBlock(text="x")], model="m", error="rate_limit")
    fake = ScriptedQuery([message, result(text="API Error", is_error=True)])
    assert run(tmp_path, fake).outcome == "rate_limit"


def test_rejected_event_then_error_result(tmp_path: Path) -> None:
    fake = ScriptedQuery([rate_event("rejected"), result(text="API Error", is_error=True)])
    reply = run(tmp_path, fake)
    assert reply.outcome == "rate_limit"
    assert f"po {expected_hour()}" in reply.text


def test_warning_event_with_success_is_ok(tmp_path: Path) -> None:
    reply = run(tmp_path, ScriptedQuery([rate_event("allowed_warning"), result()]))
    assert reply == Reply("s-1", "Dzień dobry.", "ok")


def test_rejected_event_but_success_after_retry_is_ok(tmp_path: Path) -> None:
    reply = run(tmp_path, ScriptedQuery([rate_event("rejected"), result()]))
    assert reply.outcome == "ok"


@pytest.mark.parametrize(
    "error",
    [
        CLIConnectionError("brak połączenia"),
        ProcessError("CLI padło", exit_code=1),
        ConnectionResetError("reset"),
        TimeoutError("timeout"),
    ],
)
def test_network_error_new_conversation(tmp_path: Path, error: Exception) -> None:
    reply = run(tmp_path, ScriptedQuery([], error=error))
    assert reply == Reply(None, MODEL_ERROR_TEXT, "model_error")
    entry = single_entry(tmp_path)
    assert (entry["outcome"], entry["session_id"]) == ("model_error", None)


def test_network_error_keeps_session(tmp_path: Path) -> None:
    reply = run(tmp_path, ScriptedQuery([], error=CLIConnectionError("x")), session_id="abc")
    assert reply == Reply("abc", MODEL_ERROR_TEXT, "model_error")
    assert single_entry(tmp_path)["session_id"] == "abc"


def test_api_error_result_overloaded(tmp_path: Path) -> None:
    fake = ScriptedQuery([result(text="API Error: 529", is_error=True, status=529)])
    reply = run(tmp_path, fake)
    assert reply == Reply("s-1", MODEL_ERROR_TEXT, "model_error")


def test_error_after_result_message(tmp_path: Path) -> None:
    error = ResultError("błąd", data={"session_id": "s-1"}, exit_code=1)
    fake = ScriptedQuery([result(text="API Error: timeout", is_error=True)], error=error)
    assert run(tmp_path, fake).outcome == "model_error"


def test_messages_are_polish() -> None:
    assert "połączyć" in MODEL_ERROR_TEXT


def test_unexpected_error_is_recorded_and_raised(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        run(tmp_path, ScriptedQuery([], error=ValueError("błąd w kodzie")))
    assert single_entry(tmp_path)["outcome"] == "failure"


def test_missing_result_is_recorded_and_raised(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError):
        run(tmp_path, ScriptedQuery([]))
    assert single_entry(tmp_path)["outcome"] == "failure"


def test_each_call_is_recorded(tmp_path: Path) -> None:
    engine = ConversationEngine(
        TaskStore(tmp_path / "vault"),
        InboxStore(tmp_path / "vault"),
        ProfileReader(tmp_path / "vault"),
        Memory(tmp_path / "vault"),
        DecisionLog(tmp_path / "vault"),
        JarvisPreferences(tmp_path / "vault", DecisionLog(tmp_path / "vault")),
        tmp_path / "private",
        usage(tmp_path),
        query_fn=ScriptedQuery([result()]),
    )
    asyncio.run(engine.chat("Raz"))
    asyncio.run(engine.chat("Dwa", session_id="s-1"))
    assert [e["outcome"] for e in usage(tmp_path).read()] == ["ok", "ok"]
