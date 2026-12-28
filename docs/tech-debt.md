# Dług techniczny

Uwagi niekrytyczne z przeglądów faz 1 i 2.

# Faza 1: rdzeń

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

# Faza 2: głos

Uwagi niekrytyczne z przeglądu fazy 2 (zadanie 11.3). Uwagi krytyczne naprawiono w tym samym
zadaniu:

- Fragment bez mowy (np. linia `---`) jest pomijany. Wcześniej ucinał resztę wypowiedzi.
- Błąd wczytania głosu Piper lub syntezy daje komunikat (`TtsError`). Wcześniej kończył
  `jarvis voice` tracebackiem.

## Rozmowa głosowa

- **Whisper zmyśla tekst na szumie (`stt.py`).** Push-to-talk bez mówienia daje np. „Dzień
  dobry.” i zbędne wywołanie modelu. W próbie na sztucznym szumie `vad_filter=True` dało
  pusty tekst.
- **Pojedynczy błąd usługi kończy `--wake` (`handsfree.py`).** Timeout albo HTTP 500 w jednej
  turze zamyka tryb i gubi sesję. Lepiej wypisać błąd i wrócić do nasłuchu. Trzeba wtedy też
  zamykać strumień, gdy `stream.start()` zawiedzie (`ptt.py`).
- **Ctrl+C na Windows działa z opóźnieniem (`client.py`, `tts.py`).** W trakcie czekania na
  odpowiedź usługi przerwanie następuje dopiero po jej nadejściu (najgorzej po 600 s).
  Dotyczy też `jarvis chat`. Przy odtwarzaniu prawdopodobnie dopiero po końcu zdania.
- **Markdown jest czytany dosłownie (`speech.py`).** `**` to „gwiazdka gwiazdka”, a `[[…]]`
  Piper traktuje jako fonemy i zniekształca tekst. Linie `***`, „```” i `|---|` też są
  czytane (pomijane są tylko fragmenty, dla których Piper nie zwraca audio). Domyślny prompt w
  `engine.py` zabrania Markdownu, ale model może go mimo to użyć.
- **Jedna sesja `--wake` bez końca (`handsfree.py`).** Kontekst rozmowy rośnie i zużywa limit
  subskrypcji, a reset to tylko restart.
- **Problemy wychodzą późno (`cli.py`).** Zły token, brak mikrofonu, modelu STT lub głosu widać
  dopiero przy pierwszym użyciu, bo `/health` nie sprawdza tokenu, a modele są wczytywane
  leniwie.
- **Obcy program na porcie usługi (`client.py`).** Odpowiedź 200 bez JSON daje traceback.
- **Tryby `--vad` i `--wake` nie były sprawdzone na prawdziwym mikrofonie.** Scenariusz:
  `docs/voice-manual-test.md`.

## Drobne (głos)

- `split_sentences` skleja zdanie zakończone liczbą („Mam 5.”) z następnym, więc głos startuje
  później.
- Cisza sprzed pierwszego słowa (do 10 s) trafia do STT.
- `speak_sentences` przy przerwaniu czeka na trwającą syntezę. Istotne przy przyszłym
  przerywaniu wypowiedzi.
- `voice_benchmark.py --repeats 0` daje `AssertionError` zamiast komunikatu.
- `download_models.py` nie sprawdza sumy kontrolnej, a `ruff format --check` zgłasza ten plik.
- `tests/test_download_models.py` używa ogólnej nazwy w `sys.modules`.
- `tests/test_vad.py`: dolna granica 300 ms w teście `slow` jest luźna.
