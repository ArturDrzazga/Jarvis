"""Silnik rozmowy Jarvisa na Claude Agent SDK (logowanie subskrypcją, bez klucza API)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, create_sdk_mcp_server, query
from claude_agent_sdk.types import McpSdkServerConfig

from jarvis.tasks import TaskStore
from jarvis.tools import SERVER_NAME, TOOL_NAMES, build_tools

PROMPT_FILE = Path("prompts") / "jarvis.md"
DEFAULT_SYSTEM_PROMPT = "Jesteś Jarvisem, asystentem. Rozmawiasz po polsku i odpowiadasz zwięźle."
BUILTIN_TOOLS = ("WebSearch", "WebFetch")
FORBIDDEN_TOOLS = ("Bash", "Write", "Edit")
ALLOWED_TOOLS = (*BUILTIN_TOOLS, *(f"mcp__{SERVER_NAME}__{name}" for name in TOOL_NAMES))

QueryFn = Callable[..., AsyncIterator[Any]]


@dataclass(frozen=True)
class Reply:
    """Odpowiedź Jarvisa i identyfikator sesji do kontynuacji rozmowy."""

    session_id: str
    text: str


def load_system_prompt(private_dir: Path) -> str:
    """Wczytaj `private/prompts/jarvis.md`; gdy pliku brak, zwróć neutralny prompt domyślny."""
    path = private_dir / PROMPT_FILE
    if path.is_file():
        text = path.read_text(encoding="utf-8").strip()
        if text:
            return text
    return DEFAULT_SYSTEM_PROMPT


def build_options(
    system_prompt: str, server: McpSdkServerConfig, resume: str | None = None
) -> ClaudeAgentOptions:
    """Opcje sesji: tylko narzędzia Jarvisa i wyszukiwanie, bez ustawień z dysku."""
    return ClaudeAgentOptions(
        system_prompt=system_prompt,
        tools=list(BUILTIN_TOOLS),
        mcp_servers={SERVER_NAME: server},
        strict_mcp_config=True,
        allowed_tools=list(ALLOWED_TOOLS),
        disallowed_tools=list(FORBIDDEN_TOOLS),
        permission_mode="dontAsk",
        setting_sources=[],
        resume=resume,
    )


class ConversationEngine:
    """Rozmowy z Jarvisem; każda tura to wywołanie SDK, kontynuacja przez `resume`.

    `query_fn` domyślnie to `claude_agent_sdk.query` (w testach można podać atrapę).
    """

    def __init__(self, store: TaskStore, private_dir: Path, query_fn: QueryFn = query) -> None:
        self.system_prompt = load_system_prompt(private_dir)
        self.server = create_sdk_mcp_server(name=SERVER_NAME, tools=build_tools(store))
        self._query = query_fn

    def options(self, session_id: str | None = None) -> ClaudeAgentOptions:
        """Opcje dla nowej rozmowy albo kontynuacji sesji `session_id`."""
        return build_options(self.system_prompt, self.server, resume=session_id)

    async def chat(self, message: str, session_id: str | None = None) -> Reply:
        """Wyślij wiadomość; `session_id=None` zaczyna nową rozmowę."""
        result: ResultMessage | None = None
        async for item in self._query(prompt=message, options=self.options(session_id)):
            if isinstance(item, ResultMessage):
                result = item
        if result is None:
            raise RuntimeError("SDK nie zwróciło wyniku rozmowy.")
        return Reply(session_id=result.session_id, text=result.result or "")
