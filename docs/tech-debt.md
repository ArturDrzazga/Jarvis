# Dług techniczny po fazie 1

Uwagi niekrytyczne z przeglądu fazy 1 (zadanie 6.3). Uwagi krytyczne naprawiono w tym samym
zadaniu:

- `TaskStore.create` odrzuca treść z liniami `## `. Wcześniej taka notatka powstawała, ale
  potem nie dało się jej odczytać, a `list()` przestawało działać.
- Friday działa z `setting_sources=[]`. Wcześniej ustawienia `.claude/` repo poszerzały
  dozwolone komendy Bash, np. `uv run git commit`. Do zabronionych komend dopisano też
  `uv run git`, `uv add`, `uv remove` i `uv pip`.

## Runner Fridaya i recenzent

- **Commit bierze wszystko (`review.py`, `git_commit`).** `git add -A` opiera się wyłącznie
  na `.gitignore`. Przed `claim` nie ma sprawdzenia czystego drzewa, więc wcześniejsze zmiany
  użytkownika trafią do commita `[T-NNNN]`. Jeśli Friday zmieni `.gitignore`, pliki prywatne
  też mogą zostać zacommitowane lokalnie. Nie ma też sprawdzenia, czy bieżąca gałąź to `main`.
  Jeśli Friday sam zrobi commit, zadanie dostaje `done` z wpisem „brak zmian do commita”.
- **Przerwanie procesu zostawia zadanie w toku (`friday.py`).** `except Exception` nie łapie
  `CancelledError` ani `KeyboardInterrupt`. Zatrzymanie `jarvis serve` w trakcie pracy
  zostawia zadanie w `in_progress` albo `review`, a API i CLI nie pozwalają go odblokować.
  Pomaga tylko ręczna edycja notatki. Po awarii w `claim` może też zostać stary plik `.lock`.
- **`append_log` przed blokiem `try` (`friday.py`).** Błąd zapisu tuż po `claim` (np. plik
  zablokowany na Windows) zostawia zadanie w `in_progress` bez przejścia do `blocked`.
- **Równoczesne `run` (`api.py`).** Nic nie blokuje dwóch zadań uruchomionych naraz w tym
  samym `FRIDAY_WORKDIR`. Ich zmiany się mieszają, a pierwszy `APPROVED` commituje obie.
- **Recenzent może zmieniać pliki (`review.py`).** `Bash(uv run ruff:*)` dopuszcza
  `ruff check --fix` i `ruff format`, a `git diff:*` dopuszcza `--output=<plik>`.
- **Ograniczenia Bash są miękkie.** `uv run pytest` wykonuje dowolny kod napisany przez
  Fridaya (`conftest.py`, `pyproject.toml`), także w sesji recenzenta. Edit i Write nie mają
  ograniczenia ścieżki do `cwd`. Reguły `disallowed_tools` dopasowują prefiks komendy, więc
  warianty typu `uv run --with x git …` czy `uvx` ich omijają. Blokuje je tylko to, że nie ma
  ich w `ALLOWED_TOOLS` (tryb `dontAsk`).

## Odporność na uszkodzone dane

- **`TaskStore.list()` przerywa całość na pierwszej uszkodzonej notatce**, np. edytowanej
  ręcznie w Obsidianie. Lepiej pominąć taki plik i zapisać ostrzeżenie w logu.
- **`UsageLog.read()`**: jeden uszkodzony wiersz `usage.jsonl` (np. ucięty przy awarii) daje
  trwały błąd 500 na `GET /usage`.

## Bezpieczeństwo konfiguracji

- **Strażnik subskrypcji (`guard.py`) sprawdza tylko `ANTHROPIC_API_KEY`.** Pomija inne
  płatne drogi: `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_USE_BEDROCK`, `CLAUDE_CODE_USE_VERTEX`
  oraz `apiKeyHelper` i `env` w ustawieniach Claude Code.

## Drobne

- `make_client` (`cli.py`) wymaga `JARVIS_VAULT_DIR`, choć klient go nie używa.
- `fail_under = 80` (`pyproject.toml`) pilnuje całego pakietu, a nie osobno `tasks`, `api`
  i `cli`.
- `reset_hint` (`engine.py`) podaje samą godzinę resetu limitu, bez daty.
- Błędy startu usługi sprzed `setup_logging` trafiają tylko na konsolę, nie do `jarvis.log`.
- `tests/test_readme.py`: `split("#")` utnie argument zawierający `#`, a bloki kodu oznaczone
  innym językiem (np. `console`) nie są sprawdzane.
- `ruff format --check` zgłasza blok kodu w `docs/agent-sdk-notes.md`.
- W publicznych dokumentach (`docs/agent-sdk-notes.md`, `docs/task-format.md`) pada imię
  właściciela. Lepiej pisać „użytkownik”.
