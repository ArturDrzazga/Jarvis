# Notatki: Claude Agent SDK (Python)

Rozpoznanie przed budową silnika rozmowy i runnera Fridaya. Stan na 2026-12-16.

**Źródła:**

- oficjalna dokumentacja SDK: <https://code.claude.com/docs/en/agent-sdk/overview>,
- kod pakietu `claude-agent-sdk` **0.2.195** z dołączonym CLI Claude Code **2.1.348** (pliki
  `claude_agent_sdk/types.py`, `client.py`, `_errors.py`,
  `_internal/transport/subprocess_cli.py`).

Tam, gdzie dokumentacja milczy albo różni się od kodu, piszę to wprost. Jeśli opisy się
różnią, rozstrzyga kod zainstalowanej wersji.

## 1. Logowanie subskrypcją bez klucza

- SDK uruchamia CLI Claude Code jako podproces. CLI bierze dane logowania ze środowiska
  procesu i z własnego magazynu poświadczeń, więc działa tam, gdzie zadziała `claude` w
  terminalu.
  <https://code.claude.com/docs/en/agent-sdk/quickstart>
- Kolejność źródeł logowania w CLI, od najwyższego priorytetu: dostawcy chmurowi
  (`CLAUDE_CODE_USE_BEDROCK` / `_VERTEX` / `_FOUNDRY`), `ANTHROPIC_AUTH_TOKEN`,
  `ANTHROPIC_API_KEY`, `apiKeyHelper`, `CLAUDE_CODE_OAUTH_TOKEN` (z `claude setup-token`),
  a na końcu logowanie subskrypcją przez `/login`. Ustawiony `ANTHROPIC_API_KEY` **wygrywa** z
  subskrypcją, a w trybie nieinteraktywnym (z niego korzysta SDK) używany jest bez pytania.
  <https://code.claude.com/docs/en/authentication>
- Wniosek dla Jarvisa: wystarczy jednorazowy `claude` → `/login` na koncie z subskrypcją i
  **brak** `ANTHROPIC_API_KEY` oraz `ANTHROPIC_AUTH_TOKEN` w środowisku. Strażnik z
  `jarvis/guard.py` pilnuje przy starcie obu tych zmiennych oraz `CLAUDE_CODE_USE_BEDROCK`,
  `_VERTEX` i `_FOUNDRY`, a o `apiKeyHelper` i takich zmiennych w bloku `env` w
  `~/.claude/settings.json` tylko ostrzega. Pole `env` w
  `ClaudeAgentOptions` jest nakładane na środowisko rodzica, więc nie wolno w nim podawać klucza.
- Weryfikacja w trakcie działania: komunikat `SystemMessage` z `subtype == "init"` ma w `data`
  pole `apiKeySource`. Wartość `"none"` oznacza, że klucz API nie jest używany: logowanie
  claude.ai albo dostawca chmurowy, którego Jarvis nie ustawia. `"ANTHROPIC_API_KEY"`,
  `"apiKeyHelper"` i `"/login managed key"` oznaczają klucz, a **nie** subskrypcję. Można to
  sprawdzać w teście `live`. Źródło: docstring `SystemInitData` w `types.py`.
- **Zastrzeżenie z dokumentacji:** „Unless previously approved, Anthropic does not allow
  third party developers to offer claude.ai login or rate limits for their products, including
  agents built on the Claude Agent SDK.”
  <https://code.claude.com/docs/en/agent-sdk/overview>
  Zdanie dotyczy produktów udostępnianych innym. Dokumentacja nie mówi wprost o prywatnym
  użyciu na własnym komputerze, na własnym koncie. Jarvis jest narzędziem osobistym, więc
  przyjmuję, że ten przypadek mieści się w zasadach. Jeśli Jarvis kiedyś trafi do innych
  użytkowników, każdy z nich musi korzystać z własnego logowania.

## 2. Sesja w jednym procesie

- `query(prompt=..., options=...)` to jednorazowe zapytanie. Każde wywołanie zaczyna nową
  sesję, chyba że ustawisz `continue_conversation=True` albo `resume`.
  <https://code.claude.com/docs/en/agent-sdk/python#query>
- `ClaudeSDKClient` utrzymuje jedną rozmowę przez wiele tur w jednym procesie CLI:

  ```python
  async with ClaudeSDKClient(options=options) as client:
      await client.query("Cześć")
      async for message in client.receive_response():  # kończy się na ResultMessage
          ...
      await client.query("A teraz dalej")  # ta sama rozmowa
  ```

  Dostępne są też `connect()`, `disconnect()`, `interrupt()`, `set_model()`,
  `set_permission_mode()`.
  <https://code.claude.com/docs/en/agent-sdk/python#claudesdkclient>
- Ograniczenie z kodu: jednej instancji klienta nie można używać w różnych kontekstach async
  (inne grupy zadań anyio). Wszystkie operacje muszą zostać w kontekście, w którym wywołano
  `connect()`. Ważne dla FastAPI: klienta trzeba trzymać w jednym długo żyjącym zadaniu albo
  tworzyć go na turę z `resume`.
- Identyfikator sesji (UUID nadany przez CLI) jest w `ResultMessage.session_id`, w
  `SystemMessage(subtype="init").data["session_id"]`, a także w `AssistantMessage.session_id`
  i `RateLimitEvent.session_id`.
  <https://code.claude.com/docs/en/agent-sdk/sessions>
- Wznowienie i rozgałęzienie: `ClaudeAgentOptions.resume=<session_id>` wczytuje historię
  sesji. `fork_session=True` razem z `resume` tworzy nową sesję z kopii.
  `session_id=<uuid>` narzuca własny UUID nowej sesji (bez `resume` ani `continue_conversation`,
  chyba że jest też `fork_session`). Do tego jest funkcja `fork_session(session_id, ...)`.
  <https://code.claude.com/docs/en/agent-sdk/python#claudeagentoptions>
- Parametr `session_id` metody `ClaudeSDKClient.query(prompt, session_id="default")` to etykieta
  w strumieniu, a nie UUID sesji CLI. Rozmowę identyfikuje UUID z `ResultMessage.session_id`.
- Propozycja dla 3.2: Jarvis mapuje własny identyfikator rozmowy na UUID sesji SDK i przy
  kolejnej turze podaje `resume`.

## 3. Własne narzędzia w Pythonie

- Dekorator `@tool(name, description, input_schema, annotations=None)` opakowuje funkcję
  `async def handler(args: dict) -> dict`. Schemat może być słownikiem typów (`{"title": str}`),
  `TypedDict`, pełnym JSON Schema, a opisy parametrów dodaje się przez `Annotated[str, "opis"]`.
- Wynik: `{"content": [{"type": "text", "text": "..."}]}`, a błąd oznacza się kluczem
  `"is_error": True`. Wyjątek rzucony w handlerze też wraca do modelu jako błąd narzędzia.
- Serwer działa w tym samym procesie: `create_sdk_mcp_server(name="jarvis", version="1.0.0",
  tools=[create_task, ...])`. Rejestracja: `ClaudeAgentOptions(mcp_servers={"jarvis": server})`.
- Model widzi narzędzie pod nazwą `mcp__<klucz serwera>__<nazwa narzędzia>`, np.
  `mcp__jarvis__create_task`. Kluczem jest nazwa z `mcp_servers`.
  <https://code.claude.com/docs/en/agent-sdk/custom-tools>,
  <https://code.claude.com/docs/en/agent-sdk/python#tool>
- Testy bez modelu: obiekt zwrócony przez `@tool` (`SdkMcpTool`) ma pole `handler`, więc
  narzędzie można wywołać w teście jako `await create_task.handler({...})`.

## 4. Ograniczenie listy narzędzi

Trzy różne opcje, łatwo je pomylić:

| Opcja | Co robi |
|---|---|
| `tools` | **Dostępność** wbudowanych narzędzi. Lista nazw to dokładnie te narzędzia, `[]` usuwa wszystkie wbudowane, `None` zostawia domyślny zestaw CLI. Nie dotyczy narzędzi MCP. |
| `allowed_tools` | **Zgoda** bez pytania. **Nie** ogranicza listy: niewymienione narzędzia dalej są dostępne. |
| `disallowed_tools` | Usuwa narzędzie z kontekstu (sama nazwa, np. `"Bash"`) albo blokuje pasujące wywołania (reguła, np. `"Bash(rm *)"`). |

- `permission_mode`: `"default"`, `"acceptEdits"`, `"plan"`, `"dontAsk"` (wszystko, czego nie
  zatwierdzono wcześniej, jest odrzucane), `"bypassPermissions"`, `"auto"`.
- `can_use_tool(tool_name, input, context)` jest wywoływany tylko wtedy, gdy reguły kończą się
  pytaniem. Nie jest wywoływany dla narzędzi z `allowed_tools` ani w `bypassPermissions`. Żeby
  obejrzeć każde wywołanie, trzeba użyć hooka `PreToolUse`.
  <https://code.claude.com/docs/en/agent-sdk/permissions>,
  <https://code.claude.com/docs/en/agent-sdk/python#canusetool>
- `strict_mcp_config=True` ładuje tylko serwery MCP z `mcp_servers`. Bez tej opcji CLI może
  dołożyć serwery z `.mcp.json`, ustawień użytkownika i pluginów. Źródło: `types.py`.
- Recepta „tylko te narzędzia” dla Jarvisa:

  ```python
  ClaudeAgentOptions(
      tools=["WebSearch", "WebFetch"],            # jedyne wbudowane
      mcp_servers={"jarvis": jarvis_server},       # narzędzia z jarvis.tools
      strict_mcp_config=True,                      # żadnych obcych serwerów MCP
      allowed_tools=["WebSearch", "WebFetch", "mcp__jarvis__delegate",
                     "mcp__jarvis__propose_task",
                     "mcp__jarvis__propose_run", "mcp__jarvis__create_task",
                     "mcp__jarvis__list_tasks", "mcp__jarvis__show_task",
                     "mcp__jarvis__read_profile", "mcp__jarvis__remember",
                     "mcp__jarvis__recall", "mcp__jarvis__record_decision",
                     "mcp__jarvis__update_preference"],
      permission_mode="dontAsk",                   # reszta odrzucana
      setting_sources=[],                          # patrz punkt 8
  )
  ```

  Faktyczną listę narzędzi widać w `SystemMessage(subtype="init").data["tools"]`, co nadaje
  się do testu `live`.

## 5. Wbudowane wyszukiwanie w internecie

- Narzędzia `WebSearch` (wejście: `query`, opcjonalnie `allowed_domains`, `blocked_domains`)
  i `WebFetch` (wejście: `url`, `prompt`). Są wbudowane w CLI, więc nie potrzeba żadnego
  zewnętrznego API.
  <https://code.claude.com/docs/en/agent-sdk/claude-code-features>
- Włączenie: nazwa w `tools` (dostępność) i w `allowed_tools` (bez pytania o zgodę, ważne przy
  `dontAsk`). Przykład z quickstartu: `allowed_tools=["Read", "Glob", "WebSearch"]`.
  <https://code.claude.com/docs/en/agent-sdk/quickstart>

## 6. Podagenci

- Definicja: `AgentDefinition(description=..., prompt=..., tools=[...], model="sonnet")`.
  Pozostałe pola mają nazwy camelCase: `disallowedTools`, `skills`, `memory`, `mcpServers`,
  `initialPrompt`, `maxTurns`, `background`, `effort`, `permissionMode`. Brak `tools` oznacza
  dziedziczenie narzędzi rodzica.
- Rejestracja: `ClaudeAgentOptions(agents={"reviewer": AgentDefinition(...)})`.
- Model wywołuje podagenta narzędziem `Agent` (w CLI starszych niż 2.1.63 nazywało się `Task`),
  więc `Agent` musi być dostępne w `tools`, jeśli lista jest ograniczona. Wiadomości podagenta
  mają `parent_tool_use_id` równe id wywołania `Agent`.
  <https://code.claude.com/docs/en/agent-sdk/subagents>,
  <https://code.claude.com/docs/en/agent-sdk/python#agentdefinition>
- Uwaga: błąd API (np. limit), który przerwie podagenta, nie wraca jako jego wynik.
  <https://code.claude.com/docs/en/agent-sdk/subagents#what-subagents-inherit>
- Dla 5.2 prostszy i bardziej niezależny jest recenzent jako osobna sesja `query()` z własnymi
  opcjami (tylko odczyt) niż podagent w sesji Fridaya. Tę decyzję podejmie zadanie 5.2.

## 7. Inny katalog roboczy

- `ClaudeAgentOptions(cwd="ścieżka")` ustawia katalog roboczy sesji (domyślnie bieżący katalog
  procesu). `add_dirs=[...]` dodaje kolejne katalogi, do których agent ma dostęp (ścieżki
  bezwzględne).
  <https://code.claude.com/docs/en/agent-sdk/python#claudeagentoptions>
- `cwd` wpływa też na to, które `CLAUDE.md` i `.claude/` zostaną wczytane (punkt 8), oraz na
  `continue_conversation` (ostatnia sesja w tym katalogu).
- Dla Fridaya `cwd` = katalog repo. Dla Jarvisa katalog roboczy nie ma znaczenia, bo nie ma
  narzędzi plikowych.

## 8. Czy SDK wczytuje `CLAUDE.md` i `.claude/`

- **Tak, domyślnie wczytuje.** `setting_sources=None` (wartość domyślna w 0.2.195) ładuje
  wszystkie źródła jak CLI: ustawienia `user` (`~/.claude/settings.json`), `project`
  (`.claude/settings.json`) i `local` (`.claude/settings.local.json`), pliki `CLAUDE.md` oraz
  skille, agentów i komendy z `.claude/`. Starsze przykłady w sieci mogą opisywać inne
  zachowanie domyślne, więc zawsze ustawiaj `setting_sources` jawnie.
  <https://code.claude.com/docs/en/agent-sdk/claude-code-features#control-filesystem-settings-with-settingsources>
- `setting_sources=[]` daje tryb izolowany bez ustawień z dysku. Dokumentacja zaleca go, gdy
  `cwd` może być niezaufany, bo ustawienia projektu mogą uruchamiać hooki. `CLAUDE.md` wczytuje
  się tylko wtedy, gdy lista zawiera `"project"`.
- Prompt systemowy: `system_prompt=None` daje minimalny prompt (kod przekazuje do CLI
  `--system-prompt ""`) bez treści presetu Claude Code. Zwykły tekst zastępuje prompt.
  `{"type": "preset", "preset": "claude_code", "append": "..."}` to pełny prompt Claude Code z
  dopiskiem. Sam preset **nie** wczytuje `CLAUDE.md`, bo o tym decyduje `setting_sources`.
  <https://code.claude.com/docs/en/agent-sdk/modifying-system-prompts>
- Wnioski:
  - **Jarvis**: `setting_sources=[]` i własny prompt tekstowy. Inaczej przy uruchomieniu z
    katalogu repo wczytałby prywatne `CLAUDE.md` z zasadami Fridaya i ustawienia `.claude/`.
  - **Friday (5.1, zmiana w 6.3)**: `cwd` = repo, preset `claude_code`, `setting_sources=[]`.
    Ustawienia projektu (`.claude/settings.json`) poszerzałyby dozwolone komendy Bash ponad
    listę runnera (np. `Bash(uv:*)` przepuszcza `uv run git commit`), a `CLAUDE.md` opisuje
    inny przebieg pracy (commit, tag). Zasady i treść zadania daje wyłącznie prompt runnera.

## 9. Rozpoznanie błędu limitu

Sygnały, od najwcześniejszego:

1. **`RateLimitEvent`** (wiadomość w strumieniu) z `rate_limit_info: RateLimitInfo`.
   Pole `status` przyjmuje wartości `"allowed"`, `"allowed_warning"` (zbliża się limit) albo
   `"rejected"` (limit osiągnięty). Są też pola `rate_limit_type` (`"five_hour"`, `"seven_day"`,
   `"seven_day_opus"`, `"seven_day_sonnet"`, `"overage"`), `resets_at` (znacznik Unix) i
   `utilization` (0–1). CLI wysyła zdarzenie przy każdej zmianie stanu.
2. **`AssistantMessage.error == "rate_limit"`**. Inne wartości: `"authentication_failed"`,
   `"billing_error"`, `"invalid_request"`, `"server_error"`, `"unknown"`.
3. **`ResultMessage`** z `is_error=True`. Pole `api_error_status` zawiera kod HTTP nieudanego
   wywołania (`429` dla limitu, `529` dla przeciążenia), `terminal_reason` może mieć wartość
   `"api_error"`, a `result` tekst „API Error: …”. Przy błędzie API `subtype` bywa `"success"`
   (pętla agenta skończyła się normalnie), więc sprawdza się `is_error`, nie `subtype`.
4. **Wyjątek `ResultError`** (podklasa `ProcessError`, od SDK 0.2.140). CLI kończy się kodem
   różnym od zera po wyniku z błędem. Wyjątek ma te same pola: `subtype`, `errors`, `result`,
   `api_error_status`, `terminal_reason`, `session_id`, `data`. W `except` musi stać przed
   `ProcessError`.

<https://code.claude.com/docs/en/agent-sdk/python#ratelimitevent>,
<https://code.claude.com/docs/en/agent-sdk/python#assistantmessage>,
<https://code.claude.com/docs/en/agent-sdk/python#resultmessage>,
<https://code.claude.com/docs/en/agent-sdk/python#error-types>

Pozostałe wyjątki (wszystkie dziedziczą po `ClaudeSDKError`): `CLIConnectionError`,
`CLINotFoundError` (brak CLI), `ProcessError` (`exit_code`, `stderr`), `CLIJSONDecodeError`,
`MessageParseError`. Dokumentacja nie opisuje osobnego typu dla błędów sieci. Z opisu
`ResultError` wynika, że nieudane wywołanie API (np. przekroczony czas) kończy się wynikiem z
`terminal_reason="api_error"`, a problem z samym podprocesem daje `CLIConnectionError` albo
`ProcessError`. W 3.3 bezpieczniej łapać `ClaudeSDKError` jako ostatnią linię.

CLI samo ponawia błędy `429` i `529`: `CLAUDE_CODE_MAX_RETRIES` (domyślnie 10). Zmienną można
podać przez `ClaudeAgentOptions.env`.

Dokumentacja nie podaje dokładnego tekstu komunikatu o wyczerpaniu limitu subskrypcji, więc
nie należy go rozpoznawać po treści.

Propozycja dla 3.3: limit = `RateLimitEvent` ze statusem `"rejected"` **albo**
`AssistantMessage.error == "rate_limit"` **albo** `api_error_status == 429` (w
`ResultMessage` lub `ResultError`). Wtedy Jarvis odpowiada po polsku i podaje godzinę z
`resets_at`, jeśli jest znana.
