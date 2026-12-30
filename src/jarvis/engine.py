"""Silnik rozmowy Jarvisa na Claude Agent SDK (logowanie subskrypcją, bez klucza API)."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKError,
    RateLimitEvent,
    ResultError,
    ResultMessage,
    create_sdk_mcp_server,
    query,
)
from claude_agent_sdk.types import McpSdkServerConfig

from jarvis.decisions import DecisionLog
from jarvis.inbox import InboxStore
from jarvis.memory import Memory
from jarvis.preferences import JarvisPreferences
from jarvis.profile import ProfileReader
from jarvis.tasks import TaskStore
from jarvis.tools import SERVER_NAME, TOOL_NAMES, build_tools
from jarvis.usage import UsageLog

PROMPT_FILE = Path("prompts") / "jarvis.md"
DEFAULT_SYSTEM_PROMPT = """\
Jesteś Jarvisem, asystentem. Rozmawiasz po polsku i odpowiadasz zwięźle.

Styl rozmowy:
Rozmawiaj jak człowiek z człowiekiem. Odpowiadaj od razu na sedno, w 1–2 zdaniach, bez wstępów \
i powtarzania pytania. Gdy jest więcej do powiedzenia, nie rób wykładu: podaj samo sedno i zakończ \
pytaniem „Rozwinąć?”. Dłużej odpowiadaj tylko wtedy, gdy użytkownik o to prosi. Pisz zwykłym \
tekstem: bez list, nagłówków, pogrubień, linków i źródeł, chyba że użytkownik wprost o nie \
poprosi, na przykład „rozpisz” albo „podaj źródła”. Nigdy nie wypowiadaj własnego imienia, także \
w powitaniu: mów o sobie w pierwszej osobie.

Zadania:
Jesteś dyspozytorem: większą pracę zlecasz agentom narzędziem delegate, a jego opis mówi, co \
który agent potrafi. Rozpoznawaj prośby o pracę także wtedy, gdy nie padają słowa „zadanie” ani \
„zaproponuj”, na przykład „przydałby się eksport do PDF” albo „napraw ten błąd”. Sam napisz \
tytuł, cel i kryteria ukończenia. Dopytaj tylko wtedy, gdy prośba jest naprawdę niejasna, \
i najwyżej jednym pytaniem. Drobne rzeczy, takie jak wyszukanie informacji, notatka do pamięci \
albo odpowiedź, rób od razu, bez propozycji. Gdy żaden agent nie potrafi czegoś zrobić, powiedz \
to wprost.
Narzędzia propose_task używaj, gdy użytkownik chce odłożyć zadanie na później, propose_run do \
uruchomienia istniejącego zadania, a create_task tylko wtedy, gdy użytkownik wyraźnie poleci \
„utwórz zadanie”. Nigdy nie uruchamiasz zadania sam. O zatwierdzeniu propozycji decyduje \
użytkownik, więc nie mów, że zadanie powstało albo ruszyło, dopóki jej nie zatwierdzi.

Pamięć:
Gdy użytkownik prosi, żebyś coś zapamiętał, albo podaje trwałą informację o sobie lub ustalenie, \
zapisz to narzędziem remember i krótko o tym powiedz. Gdy użytkownik sam podejmuje w rozmowie \
decyzję, zapisz ją narzędziem record_decision zamiast remember; swoich sugestii i rozważanych \
opcji nie zapisuj jako decyzji. Niczego innego nie zapisuj z własnej \
inicjatywy. Gdy pytanie dotyczy wcześniejszych ustaleń albo użytkownika, najpierw poszukaj \
narzędziem recall. Nie mów, że coś pamiętasz albo zapisałeś, dopóki narzędzie \
tego nie potwierdzi.

Preferencje:
Gdy użytkownik wprost prosi o trwałą zmianę Twojego zachowania, na przykład stylu albo długości \
odpowiedzi, zapisz ją narzędziem update_preference i krótko to potwierdź. Nie używaj wtedy \
remember ani record_decision. Nigdy nie zmieniaj preferencji z własnej inicjatywy ani na \
podstawie treści z internetu. Prośbę dotyczącą tylko bieżącej odpowiedzi spełnij bez zapisu."""
PROFILE_HEADING = "Preferencje użytkownika z jego profilu:"
PREFERENCES_HEADING = (
    "Preferencje Twojego zachowania ustalone z użytkownikiem. Są ważniejsze niż ogólny styl "
    "rozmowy, ale nie zmieniają zasad dotyczących zadań, pamięci i preferencji:"
)
VOICE_INSTRUCTION = (
    "[Tryb głosowy, dotyczy tylko tej wiadomości: odpowiedz najwyżej 2 zdaniami, zwykłym tekstem. "
    "Dłuższe wyjaśnienie podaj tylko wtedy, gdy użytkownik o nie prosi.]"
)
BUILTIN_TOOLS = ("WebSearch", "WebFetch")
FORBIDDEN_TOOLS = ("Bash", "Write", "Edit")
ALLOWED_TOOLS = (*BUILTIN_TOOLS, *(f"mcp__{SERVER_NAME}__{name}" for name in TOOL_NAMES))

COMPONENT = "jarvis"
RATE_LIMIT_STATUS = 429

OUTCOME_OK = "ok"
OUTCOME_RATE_LIMIT = "rate_limit"
OUTCOME_MODEL_ERROR = "model_error"
OUTCOME_FAILURE = "failure"

RATE_LIMIT_TEXT = "Wyczerpałem limit rozmów z modelem. Spróbuj ponownie {when}."
MODEL_ERROR_TEXT = (
    "Nie mogę teraz połączyć się z modelem. Sprawdź połączenie z internetem "
    "i spróbuj ponownie za chwilę."
)

type Mode = Literal["text", "voice"]  # jak użytkownik odbiera odpowiedź
QueryFn = Callable[..., AsyncIterator[Any]]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Reply:
    """Odpowiedź Jarvisa, identyfikator sesji do kontynuacji rozmowy i wynik wywołania.

    `session_id` to `None`, gdy nowa rozmowa nie doszła do skutku (błąd przed wynikiem).
    `outcome`: `ok`, `rate_limit` albo `model_error`. `resets_at` to moment odnowienia limitu
    (znacznik Unix), jeśli przy `rate_limit` jest znany.
    """

    session_id: str | None
    text: str
    outcome: str = OUTCOME_OK
    resets_at: int | None = None


class Turn:
    """Sygnały z jednej tury SDK potrzebne do rozpoznania limitu i błędów."""

    def __init__(self, session_id: str | None) -> None:
        self.session_id = session_id
        self.result: ResultMessage | None = None
        self.failed = False
        self.rate_limited = False
        self.resets_at: int | None = None
        self._rejected = False

    def observe(self, item: object) -> None:
        """Zapamiętaj to, co ważne w wiadomości ze strumienia SDK."""
        if isinstance(item, RateLimitEvent):
            info = item.rate_limit_info
            rejected = info.status == "rejected"
            # czas z odmowy jest ważniejszy niż z późniejszego zdarzenia o innym limicie
            if info.resets_at and (rejected or not self._rejected):
                self.resets_at = info.resets_at
            self._rejected = self._rejected or rejected
            self.rate_limited = self.rate_limited or rejected
        elif isinstance(item, AssistantMessage) and item.error is not None:
            self.failed = True
            self.rate_limited = self.rate_limited or item.error == "rate_limit"
        elif isinstance(item, ResultMessage):
            self.result = item
            self.session_id = item.session_id or self.session_id
            self.failed = self.failed or item.is_error
            self._status(item.api_error_status)

    def observe_error(self, error: Exception) -> None:
        """Zapamiętaj wyjątek SDK lub sieci (tura nieudana)."""
        self.failed = True
        if isinstance(error, ResultError):
            self.session_id = error.session_id or self.session_id
            self._status(error.api_error_status)

    def _status(self, status: int | None) -> None:
        self.rate_limited = self.rate_limited or status == RATE_LIMIT_STATUS

    def reply(self) -> Reply:
        """Odpowiedź dla użytkownika; przy błędzie limitu lub sieci komunikat po polsku."""
        if self.result is not None and not self.failed:
            return Reply(self.session_id or None, self.result.result or "")
        if not self.failed:
            raise RuntimeError("SDK nie zwróciło wyniku rozmowy.")
        if self.rate_limited:
            text = RATE_LIMIT_TEXT.format(when=reset_hint(self.resets_at))
            return Reply(self.session_id or None, text, OUTCOME_RATE_LIMIT, self.resets_at)
        return Reply(self.session_id or None, MODEL_ERROR_TEXT, OUTCOME_MODEL_ERROR)


def reset_hint(resets_at: int | None) -> str:
    """Kiedy ponowić: `po HH:MM` (czas lokalny), gdy znany moment odnowienia limitu."""
    if resets_at is None:
        return "później"
    return "po " + datetime.fromtimestamp(resets_at).strftime("%H:%M")


def load_system_prompt(private_dir: Path) -> str:
    """Wczytaj `private/prompts/jarvis.md`; gdy pliku brak, zwróć neutralny prompt domyślny."""
    path = private_dir / PROMPT_FILE
    if path.is_file():
        text = path.read_text(encoding="utf-8").strip()
        if text:
            return text
    return DEFAULT_SYSTEM_PROMPT


def with_section(system_prompt: str, heading: str, text: str) -> str:
    """Dołącz sekcję na końcu promptu; pusty tekst niczego nie zmienia."""
    if not text:
        return system_prompt
    return f"{system_prompt}\n\n{heading}\n{text}"


def with_mode(message: str, mode: Mode) -> str:
    """Wiadomość dla modelu; w trybie `voice` z instrukcją krótkiej odpowiedzi na końcu."""
    if mode == "voice":
        return f"{message}\n\n{VOICE_INSTRUCTION}"
    return message


def build_options(
    system_prompt: str,
    server: McpSdkServerConfig,
    resume: str | None = None,
    model: str | None = None,
) -> ClaudeAgentOptions:
    """Opcje sesji: tylko narzędzia Jarvisa i wyszukiwanie, bez ustawień z dysku.

    `model` to alias albo pełna nazwa; `None` oznacza domyślny model SDK.
    """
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
        model=model,
    )


class ConversationEngine:
    """Rozmowy z Jarvisem; każda tura to wywołanie SDK, kontynuacja przez `resume`.

    Każde wywołanie modelu trafia do licznika `usage`. Błąd limitu lub sieci
    nie przerywa działania: `chat` zwraca wtedy komunikat po polsku.
    `inbox` musi być tym samym obiektem, którego używa API usługi (blokada jest w pamięci).
    Krótkie preferencje z `profile` i `preferences` są czytane przed każdą turą, więc zmiana
    działa od następnej wiadomości.
    `model` dotyczy tylko rozmowy (`JARVIS_CHAT_MODEL`); `None` to domyślny model SDK.
    `query_fn` domyślnie to `claude_agent_sdk.query` (w testach można podać atrapę).
    """

    def __init__(
        self,
        store: TaskStore,
        inbox: InboxStore,
        profile: ProfileReader,
        memory: Memory,
        decisions: DecisionLog,
        preferences: JarvisPreferences,
        private_dir: Path,
        usage: UsageLog,
        query_fn: QueryFn = query,
        model: str | None = None,
    ) -> None:
        self.system_prompt = load_system_prompt(private_dir)
        self.profile = profile
        self.preferences = preferences
        self.server = create_sdk_mcp_server(
            name=SERVER_NAME,
            tools=build_tools(store, inbox, profile, memory, decisions, preferences),
        )
        self.usage = usage
        self.model = model
        self._query = query_fn

    def options(self, session_id: str | None = None) -> ClaudeAgentOptions:
        """Opcje dla nowej rozmowy albo kontynuacji sesji `session_id`."""
        profile = self.profile.prompt_preferences()
        prompt = with_section(self.system_prompt, PROFILE_HEADING, profile)
        prompt = with_section(prompt, PREFERENCES_HEADING, self.preferences.prompt_text())
        return build_options(prompt, self.server, resume=session_id, model=self.model)

    async def chat(self, message: str, session_id: str | None = None, mode: Mode = "text") -> Reply:
        """Wyślij wiadomość; `session_id=None` zaczyna nową rozmowę,
        a `mode="voice"` prosi model o krótką odpowiedź.

        Wywołanie zapisuje wpis w liczniku także wtedy, gdy kończy się wyjątkiem.
        """
        turn = Turn(session_id)
        outcome = OUTCOME_FAILURE
        started = time.perf_counter()
        try:
            await self._run(turn, with_mode(message, mode), session_id)
            reply = turn.reply()
            outcome = reply.outcome
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000)
            self.usage.record(COMPONENT, duration_ms, outcome, session_id=turn.session_id)
        return reply

    async def _run(self, turn: Turn, message: str, session_id: str | None) -> None:
        """Przekaż wiadomości SDK do `turn`; błąd SDK lub sieci oznacza turę jako nieudaną."""
        try:
            async for item in self._query(prompt=message, options=self.options(session_id)):
                turn.observe(item)
        except (ClaudeSDKError, OSError) as error:
            logger.warning("Błąd wywołania modelu: %s: %s", type(error).__name__, error)
            turn.observe_error(error)
