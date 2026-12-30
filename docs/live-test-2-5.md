# Test na żywo fazy 2.5

Krótki scenariusz dla użytkownika: rozmowa głosowa, wymowa i `jarvis run` na zadaniu testowym.
Trwa ok. 30 minut i zużywa limit subskrypcji (rozmowa i jedno lub dwa zadania Fridaya).
Dokładniejszy test głosu: [`voice-manual-test.md`](voice-manual-test.md).

Komendy `jarvis` uruchamiaj z katalogu repo Jarvisa. Zmienne środowiska są w składni PowerShell.

## Przygotowanie

1. `uv sync` i `uv run python scripts/download_models.py` (głos Piper).
2. W `.env` muszą być `JARVIS_VAULT_DIR` i `JARVIS_LOCAL_TOKEN`. Szybszą rozmowę daje
   `JARVIS_CHAT_MODEL=haiku`.
3. Utwórz osobne repo testowe, poza repo Jarvisa. Friday będzie w nim edytować i commitować
   pliki, więc nie używaj repo z prawdziwą pracą:

   ```powershell
   cd ~
   uv init --lib friday-test
   cd friday-test
   uv add --dev pytest ruff
   git add -A
   git commit -m "Start"
   git branch -M main
   git status
   ```

   `git status` ma pokazać gałąź `main` i brak zmian.
4. Terminal 1, w repo Jarvisa: uruchom usługę z tym katalogiem roboczym. Zmienne działają tylko
   w tym terminalu i mają pierwszeństwo przed `.env`:

   ```powershell
   $env:FRIDAY_WORKDIR = "$HOME\friday-test"
   $env:FRIDAY_BRANCH = "main"
   uv run jarvis serve
   ```

5. Resztę komend wpisuj w terminalu 2, także w repo Jarvisa.

## 1. Wymowa

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 1 | `uv run jarvis say "GitHub, Claude, Python, Gmail i Windows"` | Nazwy brzmią naturalnie | |
| 2 | `uv run jarvis say "**Ważne:** zobacz [stronę](https://example.com)"` | Słychać „Ważne: zobacz stronę”, bez gwiazdek i adresu | |
| 3 | Popraw wpis w `private/pronunciation.txt` i powtórz krok 1 | Słychać nową wymowę | |

## 2. Rozmowa głosowa

Uruchom `uv run jarvis voice --wake`.

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 4 | „hey Jarvis”, po sygnale „Co to jest GitHub?” | Odpowiedź w 1–2 zdaniach, bez list i źródeł; „GitHub” wymówiony jak w słowniku | |
| 5 | Bez „hey Jarvis”: „A kto go używa?” | Jarvis odpowiada i wie, o czym mowa | |
| 6 | Powiedz krótko „tak”, a potem „nie” | Zapisz, czy Jarvis reaguje (bardzo krótkie słowa może pominąć) | |
| 7 | Powiedz „Jarvis, śpij” | „Dobrze”, niższy sygnał, „Czekam na „hey Jarvis”…” | |
| 8 | Zatrzymaj usługę (Ctrl+C w terminalu 1), potem „hey Jarvis” i dowolne pytanie | „Nie udało się, spróbuj jeszcze raz”, tryb działa dalej | |
| 9 | Uruchom usługę ponownie w terminalu 1 i zadaj pytanie (jeśli Jarvis zasnął, najpierw „hey Jarvis”) | Normalna odpowiedź | |

Zakończ tryb przez Ctrl+C.

## 3. Zadanie Fridaya

W miejsce `T-0001` wpisz id, które poda Jarvis.

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 10 | `uv run jarvis chat "Utwórz zadanie: funkcja slugify(text) w pakiecie friday_test. Kryteria: małe litery, polskie znaki zamienione na łacińskie, odstępy na myślniki, testy w tests/, pytest i ruff przechodzą."` | Jarvis podaje id nowego zadania | |
| 11 | `uv run jarvis task show T-0001` | Status `todo`, cel i kryteria zgodne z prośbą | |
| 12 | W `friday-test` utwórz plik `brudny.txt`, potem `uv run jarvis run T-0001` | Odmowa: niezacommitowane zmiany; zadanie nadal `todo` | |
| 13 | Usuń `brudny.txt` i powtórz `uv run jarvis run T-0001` | Po kilku–kilkunastu minutach status `done` | |
| 14 | W `friday-test`: `git log --oneline`, `git status`, `uv run pytest` | Jeden nowy commit `[T-0001] …`, brak zmian, testy przechodzą | |
| 15 | W repo Jarvisa: `git status` i `git log -1` | Friday nic tu nie zmienił | |

## 4. Przerwanie i `unblock` (opcjonalnie)

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 16 | Załóż drugie małe zadanie, uruchom `run` i po minucie zatrzymaj usługę: Ctrl+C w terminalu 1 | Usługa kończy się po kilku sekundach, `run` zgłasza błąd | |
| 17 | Uruchom usługę ponownie w tym samym terminalu 1 (nowy wymaga zmiennych z przygotowania), potem `uv run jarvis task show <id>` | Status `blocked`, w logu wpis o przerwaniu albo błędzie sesji | |
| 18 | W `friday-test`: `git status`; jeśli są zmiany, `git stash -u` | Czyste drzewo | |
| 19 | `uv run jarvis task unblock <id>` | Status `todo` | |
| 20 | `uv run jarvis run <id>` | Friday zaczyna od nowa i kończy statusem `done` | |

## Po teście

- Zamknij terminal 1. Następne `jarvis serve` w nowym terminalu użyje `FRIDAY_WORKDIR` z `.env`.
- Repo `friday-test` możesz zostawić na kolejne testy albo usunąć.
- Zapisz kroki, które się nie udały, razem z tekstem z ekranu. Szczegóły są w
  `logs/jarvis.log`, a przebieg zadania w sekcji „Log wykonania” (`jarvis task show`).
