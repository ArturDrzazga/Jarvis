# Dług techniczny

Uwagi niekrytyczne z przeglądów faz 1, 2, 2.5, 3, 4, 5 i 5.5. Punkty z ✅ są naprawione (w nawiasie numer zadania),
a 🟡 częściowo: dopisek mówi, co zostało.

# Faza 1: rdzeń

Uwagi niekrytyczne z przeglądu fazy 1 (zadanie 6.3). Uwagi krytyczne naprawiono w tym samym
zadaniu:

- `TaskStore.create` odrzuca treść z liniami `## `. Wcześniej taka notatka powstawała, ale
  potem nie dało się jej odczytać, a `list()` przestawało działać.
- Friday działa z `setting_sources=[]`. Wcześniej ustawienia `.claude/` repo poszerzały
  dozwolone komendy Bash, np. `uv run git commit`. Do zabronionych komend dopisano też
  `uv run git`, `uv add`, `uv remove` i `uv pip`.

## Runner Fridaya i recenzent

- 🟡 (14.1) **Commit bierze wszystko (`review.py`, `git_commit`).** `git add -A` opiera się wyłącznie
  na `.gitignore`. Przed `claim` nie ma sprawdzenia czystego drzewa, więc wcześniejsze zmiany
  użytkownika trafią do commita `[T-NNNN]`. Jeśli Friday zmieni `.gitignore`, pliki prywatne
  też mogą zostać zacommitowane lokalnie. Nie ma też sprawdzenia, czy bieżąca gałąź to `main`.
  Jeśli Friday sam zrobi commit, zadanie dostaje `done` z wpisem „brak zmian do commita”.
  Zostało: ten ostatni przypadek i nowy `.gitignore` w podkatalogu, który ignoruje sam siebie.
  Zmiany dodane ręcznie między limitem a wznowieniem wstrzymują je od 29.3.
- ✅ (14.2) **Przerwanie procesu zostawia zadanie w toku (`friday.py`).** `except Exception` nie łapie
  `CancelledError` ani `KeyboardInterrupt`. Zatrzymanie `jarvis serve` w trakcie pracy
  zostawia zadanie w `in_progress` albo `review`, a API i CLI nie pozwalają go odblokować.
  Pomaga tylko ręczna edycja notatki. Po awarii w `claim` może też zostać stary plik `.lock`.
- ✅ (14.2) **`append_log` przed blokiem `try` (`friday.py`).** Błąd zapisu tuż po `claim` (np. plik
  zablokowany na Windows) zostawia zadanie w `in_progress` bez przejścia do `blocked`.
- ✅ (14.1) **Równoczesne `run` (`api.py`).** Nic nie blokuje dwóch zadań uruchomionych naraz w tym
  samym `FRIDAY_WORKDIR`. Ich zmiany się mieszają, a pierwszy `APPROVED` commituje obie.
- ✅ (14.3) **Recenzent może zmieniać pliki (`review.py`).** `Bash(uv run ruff:*)` dopuszcza
  `ruff check --fix` i `ruff format`, a `git diff:*` dopuszcza `--output=<plik>`.
- 🟡 (14.3) **Ograniczenia Bash są miękkie.** `uv run pytest` wykonuje dowolny kod napisany przez
  Fridaya (`conftest.py`, `pyproject.toml`), także w sesji recenzenta. Edit i Write nie mają
  ograniczenia ścieżki do `cwd`. Reguły `disallowed_tools` dopasowują prefiks komendy, więc
  warianty typu `uv run --with x git …` czy `uvx` ich omijają. Blokuje je tylko to, że nie ma
  ich w `ALLOWED_TOOLS` (tryb `dontAsk`).
  Naprawiono: Edit i Write Fridaya działają tylko w `FRIDAY_WORKDIR`, a recenzent ma zamkniętą
  listę komend. Zostało: `pytest` wykonuje dowolny kod, a Bash Fridaya nie jest objęty hookiem.

## Odporność na uszkodzone dane

- ✅ (14.5) **`TaskStore.list()` przerywa całość na pierwszej uszkodzonej notatce**, np. edytowanej
  ręcznie w Obsidianie. Lepiej pominąć taki plik i zapisać ostrzeżenie w logu.
- ✅ (14.5) **`UsageLog.read()`**: jeden uszkodzony wiersz `usage.jsonl` (np. ucięty przy awarii) daje
  trwały błąd 500 na `GET /usage`.
- ✅ (17.2) Wiersz `usage.jsonl` ucięty bez znaku nowej linii skleja się z następnym wpisem, więc `read()`
  pomija oba.

## Bezpieczeństwo konfiguracji

- ✅ (14.4, 14.7) **Strażnik subskrypcji (`guard.py`) sprawdza tylko `ANTHROPIC_API_KEY`.** Pomija inne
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
- ✅ (14.5) W publicznych dokumentach (`docs/agent-sdk-notes.md`, `docs/task-format.md`) pada imię
  właściciela. Lepiej pisać „użytkownik”.

# Faza 2: głos

Uwagi niekrytyczne z przeglądu fazy 2 (zadanie 11.3). Uwagi krytyczne naprawiono w tym samym
zadaniu:

- Fragment bez mowy (np. linia `---`) jest pomijany. Wcześniej ucinał resztę wypowiedzi.
- Błąd wczytania głosu Piper lub syntezy daje komunikat (`TtsError`). Wcześniej kończył
  `jarvis voice` tracebackiem.

## Rozmowa głosowa

- ✅ (13.3) **Whisper zmyśla tekst na szumie (`stt.py`).** Push-to-talk bez mówienia daje np. „Dzień
  dobry.” i zbędne wywołanie modelu. W próbie na sztucznym szumie `vad_filter=True` dało
  pusty tekst.
- ✅ (13.1) **Pojedynczy błąd usługi kończy `--wake` (`handsfree.py`).** Timeout albo HTTP 500 w jednej
  turze zamyka tryb i gubi sesję. Lepiej wypisać błąd i wrócić do nasłuchu. Trzeba wtedy też
  zamykać strumień, gdy `stream.start()` zawiedzie (`ptt.py`).
- **Ctrl+C na Windows działa z opóźnieniem (`client.py`, `tts.py`).** W trakcie czekania na
  odpowiedź usługi przerwanie następuje dopiero po jej nadejściu (najgorzej po 600 s).
  Dotyczy też `jarvis chat`. Przy odtwarzaniu prawdopodobnie dopiero po końcu zdania.
- ✅ (13.2) **Jedna sesja `--wake` bez końca (`handsfree.py`).** Kontekst rozmowy rośnie i zużywa limit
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
- ✅ (13.4) Cisza sprzed pierwszego słowa (do 10 s) trafia do STT.
- `speak_sentences` przy przerwaniu czeka na trwającą syntezę. Istotne przy przyszłym
  przerywaniu wypowiedzi.
- `voice_benchmark.py --repeats 0` daje `AssertionError` zamiast komunikatu.
- `download_models.py` nie sprawdza sumy kontrolnej, a `ruff format --check` zgłasza ten plik.
- `tests/test_download_models.py` używa ogólnej nazwy w `sys.modules`.
- `tests/test_vad.py`: dolna granica 300 ms w teście `slow` jest luźna.

# Faza 2.5: poprawki

Uwagi niekrytyczne z przeglądu fazy 2.5 (zadanie 14.6). Krytycznych nie było. W tym samym
zadaniu naprawiono zamykanie usługi: podłączony klient `jarvis run` blokował je bez końca,
a teraz `serve` anuluje trwające żądania po 5 s. Od 17.1 praca trwa w tle i przerywa ją zamknięcie
kolejki.

- 🟡 (14.8) **Friday i recenzent mogą czytać `.env` (`friday.py`, `review.py`).** `Read` i `Grep` nie mają
  ograniczeń, a hook pilnuje tylko zapisu. Gdy `FRIDAY_WORKDIR` to repo Jarvisa (domyślnie),
  wartości z `.env` mogą trafić do modelu. Warto zamknąć przed dodaniem tokenu Telegrama.
  Narzędzia plikowe i Bash odrzucają już `.env`. Zostaje kod uruchamiany przez `uv run pytest`,
  który nadal może przeczytać dowolny plik, oraz `git diff` i `git log`, gdy `.env` jest w gicie.
  Hook analizuje tekst komendy, więc inny program czytający cały katalog bez podania nazwy pliku
  może go ominąć. Szeroki Grep bez `glob` chroni reguła `Read(.env)`, nie hook. Reguł nie
  sprawdzono w prawdziwej sesji.
- **Błąd zapisu notatki po udanym commicie (`friday.py`, `_commit`).** Gdy inny program zablokuje
  plik notatki, zadanie dostaje `blocked` albo zostaje w `review`, choć commit już istnieje.
  Po `unblock` Friday zrobi je drugi raz.
- **Zapis w `.git/` (`toolguard.py`, `is_inside`).** Hook przepuszcza ścieżki w `.git/` katalogu
  roboczego, np. `.git/hooks/pre-commit`, który uruchomi potem `git_commit`. Nie sprawdzono, czy
  blokuje to samo Claude Code.

# Faza 3: Telegram i raporty

- ✅ (29.3) **Wznowienie po limicie z kolejki (`runqueue.py`, `friday.py`).** Wznowienie nie sprawdza
  czystości drzewa. Jeśli takie zadanie czeka za innym, które skończy się `blocked` i zostawi
  zmiany, ruszy samo na cudzych zmianach i może je zacommitować jako swoje.
- **Zdarzenia (`events.py`, `telegram_events.py`).** `events.jsonl` rośnie bez ograniczeń i jest w
  całości trzymany w pamięci usługi. Ręcznie zepsuty wpis z `id`, ale bez innych pól, zatrzyma
  wszystkie następne powiadomienia bota.
- **Filtr sekretów (`secret_filter.py`).** Działa na wzorcach i znanych wartościach, więc nie
  rozpozna sekretu opisanego słowami, zakodowanego (np. base64) ani rozbitego na części. Może też
  ukryć zwykły tekst, np. przykład `NAZWA=wartość` w odpowiedzi o konfiguracji.

Z przeglądu fazy 3 (zadanie 18.5). Uwagi krytyczne naprawiono w tym samym zadaniu:

- Decyzja o propozycji `pending` przeniesionej ręcznie do `Archiwum/` kasowała jej plik. To samo
  dotyczyło zadania kończonego w archiwum.
- Rotacja usuwała raport dzienny z dopiskami poza sekcją „Rozmowy”, których raport miesięczny nie
  ujmował. Teraz taki plik zostaje.

Przy okazji: zajęty plik propozycji nie blokuje już zatwierdzonego uruchomienia, a nietypowy wyjątek
SDK w raporcie miesięcznym nie psuje gotowego raportu dziennego.

Do zrobienia:

- ✅ (29.3) **Wznowienie po limicie z kolejki** (pierwszy punkt tej sekcji) potwierdzono w próbie: commit
  drugiego zadania zawierał zmiany odrzucone w pierwszym. Teraz przy limicie zapisywany jest skrót
  zmian w drzewie, a wznowienie wymaga takiego samego albo czystego drzewa.
- **Niepełna odpowiedź modelu (`monthly_report.py`).** Gdy model zwróci tylko część z czterech sekcji,
  pozostałe dostają „Brak.”, a dni liczą się jako ujęte i mogą zostać usunięte. Tak samo skrócona
  wersja z jedną sekcją zastąpi pełną.
- **Trwały błąd raportu dziennego wstrzymuje miesięczny (`report_schedule.py`).** Oba mają wspólne
  ponawianie co 30 minut.
- ~~Dni bez raportu przepadają po cichu.~~ Naprawione w 29.2: raport zaczyna się tam, gdzie skończył
  się poprzedni, więc obejmuje też rozmowy z dni bez raportu (najwyżej 35 dni wstecz, bo tyle jest
  przechowywany ich zapis).
- **Zepsuta sesja w Telegramie (`telegram.py`).** Gdy wznowienie rozmowy stale kończy się błędem
  modelu, pomaga dopiero `/nowa` albo przerwa z `JARVIS_SESSION_IDLE_MIN`.

# Faza 4: pamięć

Z przeglądu fazy 4 (zadanie 20.2). Uwagę krytyczną naprawiono w tym samym zadaniu:

- Znak NUL w `Preferencje.md` lub `preferencje.md` (np. plik zapisany w UTF-16) trafiał do promptu i
  Claude nie dawał się uruchomić, więc każda wiadomość kończyła się błędem. Teraz UTF-16 jest
  odczytywany, a znaki sterujące są pomijane i nie da się ich zapisać przez rozmowę.

Przy okazji: nieudany zapis decyzji nie zostawia pustego pliku, a `remember` nie dopisuje do pliku
w UTF-16.

Do zrobienia:

- **Usuwanie nietypowych preferencji (`preferences.py`).** Stara treść trafia do notatki decyzji, więc
  przez rozmowę nie da się usunąć wpisu podobnego do hasła ani linii o długości ok. 1000 znaków.
  Z wpisu wieloliniowego znika tylko jedna linia.
- **`recall` blokuje usługę (`memory.py`, `tools.py`).** Wyszukiwanie jest synchroniczne. Przy
  notatce ok. 2 MB trwa ponad sekundę i w tym czasie API nie odpowiada.

# Faza 5: aplikacja desktopowa

Uwagi niekrytyczne z przeglądu fazy 5 (zadanie 25.1). Krytycznych nie było. W tym samym zadaniu
naprawiono trzy z nich:

- Okno podawało token każdej stronie z adresu usługi, także `/docs`, które wczytuje skrypty z obcego
  serwera. Teraz dostaje go tylko `/app/`.
- Zawieszona strona mogła zablokować menu ikony razem z „Zakończ”.
- Spóźniona odpowiedź o tym samym zadaniu mogła ukryć pytanie o uruchomienie.

Do zrobienia:

- **Mylący komunikat po przekroczeniu czasu (`app.js`).** Gdy `run`, `unblock` albo decyzja trwa ponad
  10 s, strona pisze „Spróbuj ponownie”, choć usługa mogła przyjąć polecenie. Druga próba jest
  odrzucana, więc nic nie wykona się dwa razy.
- **Nieudane logowanie przy starcie okna (`app.js`).** Gdy działająca już usługa odpowiada dłużej niż
  10 s, okno pokazuje formularz tokenu, zamiast ponowić próbę. Pomaga ponowne uruchomienie aplikacji.
- `ruff format --check` zgłasza blok kodu w `docs/desktop-notes.md`.

# Faza 5.5: poprawki po testach na żywo

Uwagi niekrytyczne z recenzji zadań i przeglądu fazy 5.5 (zadanie 30.1).

## Głos

- **Budzenie przy ciągłej mowie (`wake.py`).** Gdy po „Jarvis” ktoś w tle mówi bez przerwy, wybudzenie
  następuje dopiero po ciszy albo po 120 s.
- **Imię spoza listy (`handsfree.py`).** Gdy główny model zapisze imię inaczej niż w `JARVIS_WAKE_WORDS`,
  do usługi idzie cały tekst razem z nim.
- **Szyk słowa kończącego.** „Kończymy, Jarvis” nie usypia, a imię przed słowem kończącym jest stałe
  i nie zależy od `JARVIS_WAKE_WORDS`.
- **Podwójne „Rozwinąć?” (`speech.py`).** Gdy model sam doda to pytanie do odpowiedzi dłuższej niż limit,
  pada ono dwa razy, a drugie „tak” idzie do modelu. Brak na to testu.
- **Wspólny lekki model (`stt.py`).** Gdy błąd GPU trafi naraz w nasłuch i przerywanie, jedno z nich
  zgłosi błąd zamiast przejść na procesor.
- **Przejście na procesor bez sieci.** `small` może wymagać pobrania dopiero w chwili awarii karty.
  Można go pobierać z góry w `download_models.py`.
- **Przerwana reszta odpowiedzi (`ptt.py`).** Po przerwaniu czytania reszty jest ona już skasowana, więc
  „dalej” idzie do modelu.
- **Brak pliku logu w `jarvis voice`.** Ostrzeżenie o przejściu na procesor widać tylko w terminalu.
- **Pomiary (`voice-benchmark.md`).** GPU mierzono przy włączonej grze, nasłuch budzący na `float32`
  (domyślny jest `int8`), a tabele syntezy są z głosu `darkman`. `large-v3` warto zmierzyć ponownie.

## Zlecenia, kolejka i raporty

- **Nieudany zapis decyzji (`decisions.py`).** Zostaje zadanie `todo` przy propozycji `pending`, więc
  ponowne kliknięcie utworzy drugie.
- **Stała nazwa „Friday”** w tekstach Telegrama i aplikacji. Do zmiany przy drugim agencie.
- **Odmowa tuż przed startem (`limit_resume.py`).** Gdy repo zmieni się w ostatniej chwili, usługa nie
  ponowi wznowienia po limicie do restartu. Zdarzenie o odmowie jest wysyłane.
- **`git stash` a wznowienie po limicie (`friday.py`).** Odmowa z powodu zmian w repo radzi
  `git stash -u`. Jeśli zmiany zostawiło zadanie wstrzymane limitem, wznowi się ono potem na czystym
  drzewie z poleceniem „kontynuuj”, bez swoich plików. Polecenie wznowienia powinno wtedy o tym mówić.
- **Zlecenie w kolejce za zadaniem z limitem (`runqueue.py`).** Dostaje odmowę przez pozostawione zmiany,
  zostaje `todo` i nie ruszy samo po wznowieniu. Powiadomienie o odmowie przychodzi.
- **Powiadomienie o limicie w Telegramie (`telegram_events.py`)** nie mówi, że zadanie wznowi się samo.
- **Wznowienie po limicie nie było sprawdzone na prawdziwym limicie**, tylko na atrapie SDK.
- **Jesienna zmiana czasu (`report_period.py`).** Raport zrobiony ręcznie między 2:00 a 3:00 może pominąć
  turę z powtórzonej godziny.
- **Raport z ostatniego dnia miesiąca.** Rozmowy po godzinie raportu trafiają do raportu miesięcznego
  z następnego miesiąca.
