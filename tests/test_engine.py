"""Testy silnika rozmowy z atrapą SDK (bez modelu)."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, ResultMessage, TextBlock

from jarvis.decisions import DecisionLog
from jarvis.engine import (
    DEFAULT_SYSTEM_PROMPT,
    PREFERENCES_HEADING,
    VOICE_INSTRUCTION,
    ConversationEngine,
    load_system_prompt,
)
from jarvis.inbox import InboxStore
from jarvis.memory import Memory
from jarvis.preferences import JarvisPreferences
from jarvis.profile import ProfileReader
from jarvis.tasks import TaskStore
from jarvis.usage import UsageLog
from jarvis.voice.speech import EXPAND_QUESTION


class FakeQuery:
    """Atrapa `claude_agent_sdk.query`: zapisuje wywołania i zwraca przygotowane wiadomości."""

    def __init__(self, session_id: str = "sesja-1", result: str | None = "Dzień dobry.") -> None:
        self.calls: list[tuple[str, ClaudeAgentOptions]] = []
        self.messages: list[Any] = [
            AssistantMessage(content=[TextBlock(text="Dzień dobry.")], model="m"),
            ResultMessage(
                subtype="success",
                duration_ms=1,
                duration_api_ms=1,
                is_error=False,
                num_turns=1,
                session_id=session_id,
                result=result,
            ),
        ]

    async def __call__(self, *, prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
        self.calls.append((prompt, options))
        for message in self.messages:
            yield message


def make_engine(tmp_path: Path, fake: FakeQuery, model: str | None = None) -> ConversationEngine:
    return ConversationEngine(
        TaskStore(tmp_path / "vault"),
        InboxStore(tmp_path / "vault"),
        ProfileReader(tmp_path / "vault"),
        Memory(tmp_path / "vault"),
        DecisionLog(tmp_path / "vault"),
        JarvisPreferences(tmp_path / "vault", DecisionLog(tmp_path / "vault")),
        tmp_path / "private",
        UsageLog(tmp_path / "logs"),
        query_fn=fake,
        model=model,
    )


def test_prompt_from_private_file(tmp_path: Path) -> None:
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "jarvis.md").write_text("\nJesteś Jarvisem.\n", encoding="utf-8")
    assert load_system_prompt(tmp_path) == "Jesteś Jarvisem."


def test_default_prompt_when_file_missing(tmp_path: Path) -> None:
    assert load_system_prompt(tmp_path) == DEFAULT_SYSTEM_PROMPT


def test_default_prompt_when_file_empty(tmp_path: Path) -> None:
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "jarvis.md").write_text("  \n", encoding="utf-8")
    assert load_system_prompt(tmp_path) == DEFAULT_SYSTEM_PROMPT


def test_default_prompt_is_neutral() -> None:
    assert "Friday" not in DEFAULT_SYSTEM_PROMPT
    assert "Artur" not in DEFAULT_SYSTEM_PROMPT


def test_default_prompt_forbids_formatting_and_sources() -> None:
    ban = "bez list, nagłówków, pogrubień, linków i źródeł, chyba że użytkownik wprost"
    assert ban in DEFAULT_SYSTEM_PROMPT


def test_default_prompt_describes_conversation_style() -> None:
    assert "od razu na sedno, w 1–2 zdaniach" in DEFAULT_SYSTEM_PROMPT
    assert f"nie rób wykładu: podaj samo sedno i zakończ pytaniem „{EXPAND_QUESTION}”" in (
        DEFAULT_SYSTEM_PROMPT
    )
    assert "Dłużej odpowiadaj tylko wtedy, gdy użytkownik o to prosi" in DEFAULT_SYSTEM_PROMPT


def test_default_prompt_forbids_saying_own_name() -> None:
    assert "Nigdy nie wypowiadaj własnego imienia" in DEFAULT_SYSTEM_PROMPT
    assert DEFAULT_SYSTEM_PROMPT.count("Jarvis") == 1  # tylko przedstawienie roli


def test_default_prompt_describes_proposals() -> None:
    assert "zlecasz agentom narzędziem delegate" in DEFAULT_SYSTEM_PROMPT
    assert "Narzędzia propose_task używaj, gdy użytkownik chce odłożyć" in DEFAULT_SYSTEM_PROMPT
    assert "create_task tylko wtedy, gdy użytkownik wyraźnie" in DEFAULT_SYSTEM_PROMPT
    assert "Nigdy nie uruchamiasz zadania" in DEFAULT_SYSTEM_PROMPT
    assert "propose_run" in DEFAULT_SYSTEM_PROMPT


def test_default_prompt_describes_dispatching() -> None:
    assert "gdy nie padają słowa „zadanie” ani „zaproponuj”" in DEFAULT_SYSTEM_PROMPT
    assert "Sam napisz tytuł, cel i kryteria" in DEFAULT_SYSTEM_PROMPT
    assert "najwyżej jednym pytaniem" in DEFAULT_SYSTEM_PROMPT
    assert "rób od razu, bez propozycji" in DEFAULT_SYSTEM_PROMPT


def test_default_prompt_limits_remembering() -> None:
    assert "trwałą informację o sobie lub ustalenie, zapisz to narzędziem remember" in (
        DEFAULT_SYSTEM_PROMPT
    )
    assert "Niczego innego nie zapisuj z własnej inicjatywy" in DEFAULT_SYSTEM_PROMPT
    assert "narzędziem recall" in DEFAULT_SYSTEM_PROMPT


def test_default_prompt_limits_decisions() -> None:
    assert "Gdy użytkownik sam podejmuje w rozmowie decyzję" in DEFAULT_SYSTEM_PROMPT
    assert "narzędziem record_decision zamiast remember" in DEFAULT_SYSTEM_PROMPT
    assert "opcji nie zapisuj jako decyzji" in DEFAULT_SYSTEM_PROMPT


def test_default_prompt_forbids_own_preference_changes() -> None:
    assert "wprost prosi o trwałą zmianę Twojego zachowania" in DEFAULT_SYSTEM_PROMPT
    assert "narzędziem update_preference" in DEFAULT_SYSTEM_PROMPT
    assert "Nigdy nie zmieniaj preferencji z własnej inicjatywy" in DEFAULT_SYSTEM_PROMPT


def test_tool_list_is_exact(tmp_path: Path) -> None:
    options = make_engine(tmp_path, FakeQuery()).options()
    assert options.tools == ["WebSearch", "WebFetch"]
    assert list(options.mcp_servers) == ["jarvis"]  # type: ignore[arg-type]
    assert options.strict_mcp_config is True
    assert sorted(options.allowed_tools) == sorted(
        [
            "WebSearch",
            "WebFetch",
            "mcp__jarvis__delegate",
            "mcp__jarvis__propose_task",
            "mcp__jarvis__propose_run",
            "mcp__jarvis__create_task",
            "mcp__jarvis__list_tasks",
            "mcp__jarvis__show_task",
            "mcp__jarvis__read_profile",
            "mcp__jarvis__remember",
            "mcp__jarvis__recall",
            "mcp__jarvis__record_decision",
            "mcp__jarvis__update_preference",
        ]
    )
    assert options.permission_mode == "dontAsk"
    for name in ("Bash", "Write", "Edit"):
        assert name not in options.tools
        assert name not in options.allowed_tools
        assert name in options.disallowed_tools


def test_options_ignore_disk_settings(tmp_path: Path) -> None:
    options = make_engine(tmp_path, FakeQuery()).options()
    assert options.setting_sources == []
    assert options.env == {}


def test_system_prompt_passed_to_sdk(tmp_path: Path) -> None:
    (tmp_path / "private" / "prompts").mkdir(parents=True)
    (tmp_path / "private" / "prompts" / "jarvis.md").write_text("Prompt.", encoding="utf-8")
    fake = FakeQuery()
    asyncio.run(make_engine(tmp_path, fake).chat("Cześć"))
    assert fake.calls[0][1].system_prompt == "Prompt."


def write_preferences(tmp_path: Path, text: str) -> None:
    folder = tmp_path / "vault" / "10 Profil"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Preferencje.md").write_text(text, encoding="utf-8")


def test_small_preferences_join_prompt_and_refresh_each_turn(tmp_path: Path) -> None:
    engine = make_engine(tmp_path, FakeQuery())
    assert engine.options().system_prompt == DEFAULT_SYSTEM_PROMPT
    for text in ("Mów krótko.", "Mów dłużej."):
        write_preferences(tmp_path, text)
        assert engine.options("sesja-1").system_prompt == (
            f"{DEFAULT_SYSTEM_PROMPT}\n\nPreferencje użytkownika z jego profilu:\n{text}"
        )


def test_large_preferences_and_other_notes_stay_out_of_prompt(tmp_path: Path) -> None:
    write_preferences(tmp_path, "x" * 2048)
    (tmp_path / "vault" / "10 Profil" / "O mnie.md").write_text("Lubię góry.", encoding="utf-8")
    options = make_engine(tmp_path, FakeQuery()).options()
    assert options.system_prompt == DEFAULT_SYSTEM_PROMPT


def test_jarvis_preferences_follow_profile_and_refresh_each_turn(tmp_path: Path) -> None:
    write_preferences(tmp_path, "Mów krótko.")
    engine = make_engine(tmp_path, FakeQuery())
    before = engine.options().system_prompt
    path = tmp_path / "vault" / "50 Agenci" / "Jarvis" / "preferencje.md"
    path.parent.mkdir(parents=True)
    for text in ("- Bez żartów.", "- Z żartami."):
        path.write_text(text, encoding="utf-8")
        assert (
            engine.options("sesja-1").system_prompt == f"{before}\n\n{PREFERENCES_HEADING}\n{text}"
        )
    path.write_text("x" * 2048, encoding="utf-8")
    assert engine.options().system_prompt == before


def test_model_passed_to_sdk_in_new_and_resumed_conversation(tmp_path: Path) -> None:
    fake = FakeQuery()
    engine = make_engine(tmp_path, fake, model="haiku")
    first = asyncio.run(engine.chat("Cześć"))
    asyncio.run(engine.chat("A dalej?", session_id=first.session_id))
    assert [options.model for _, options in fake.calls] == ["haiku", "haiku"]


def test_default_sdk_model_when_not_configured(tmp_path: Path) -> None:
    assert make_engine(tmp_path, FakeQuery()).options().model is None


def test_new_conversation_returns_session_id(tmp_path: Path) -> None:
    fake = FakeQuery(session_id="abc")
    reply = asyncio.run(make_engine(tmp_path, fake).chat("Cześć"))
    assert (reply.session_id, reply.text) == ("abc", "Dzień dobry.")
    prompt, options = fake.calls[0]
    assert prompt == "Cześć"
    assert options.resume is None


def test_continuation_resumes_session(tmp_path: Path) -> None:
    fake = FakeQuery(session_id="abc")
    engine = make_engine(tmp_path, fake)
    first = asyncio.run(engine.chat("Cześć"))
    second = asyncio.run(engine.chat("A dalej?", session_id=first.session_id))
    assert fake.calls[1][1].resume == "abc"
    assert second.session_id == "abc"


def test_empty_result_text(tmp_path: Path) -> None:
    reply = asyncio.run(make_engine(tmp_path, FakeQuery(result=None)).chat("Cześć"))
    assert reply.text == ""


def test_missing_result_raises(tmp_path: Path) -> None:
    fake = FakeQuery()
    fake.messages = fake.messages[:1]
    with pytest.raises(RuntimeError):
        asyncio.run(make_engine(tmp_path, fake).chat("Cześć"))


def test_text_mode_sends_message_unchanged(tmp_path: Path) -> None:
    fake = FakeQuery()
    asyncio.run(make_engine(tmp_path, fake).chat("Cześć"))
    assert fake.calls[0][0] == "Cześć"


def test_voice_mode_adds_short_answer_instruction(tmp_path: Path) -> None:
    fake = FakeQuery()
    asyncio.run(make_engine(tmp_path, fake).chat("Cześć", mode="voice"))
    assert fake.calls[0][0] == f"Cześć\n\n{VOICE_INSTRUCTION}"
    assert "najwyżej 2 zdaniami, zwykłym tekstem" in VOICE_INSTRUCTION
    assert "tylko wtedy, gdy użytkownik o nie prosi" in VOICE_INSTRUCTION
