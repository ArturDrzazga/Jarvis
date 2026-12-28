# Test ręczny trybu głosowego (`jarvis voice --wake`)

Testy automatyczne używają atrap audio. Ten scenariusz sprawdza prawdziwy mikrofon, głośnik
i modele. Trwa ok. 10 minut.

## Przygotowanie

1. `uv sync` i `uv run python scripts/download_models.py` (głos Piper).
2. W `.env` ustaw `JARVIS_VAULT_DIR` i `JARVIS_LOCAL_TOKEN`.
3. Ustaw w systemie domyślny mikrofon i głośnik.
4. Terminal 1: `uv run jarvis serve`.
5. Terminal 2: `uv run jarvis voice --wake`.

Po słowach „hey Jarvis” poczekaj na sygnał i dopiero wtedy mów. Słowa wypowiedziane przed
sygnałem nie są nagrywane. Pierwsza tura trwa dłużej, bo wczytują się modele mowy (przy pierwszym
użyciu model rozpoznawania jest też pobierany).

## Scenariusz

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 1 | Uruchom tryb i milcz przez minutę | Widać „Czekam na „hey Jarvis”…”, nic się nie włącza | |
| 2 | Powiedz zwykłe zdanie bez wake word | Brak reakcji | |
| 3 | Powiedz „hey Jarvis” | Krótki sygnał i komunikat „Słucham…” | |
| 4 | Po sygnale zapytaj „Jakie mam zadania?” i zamilknij | Nagranie kończy się samo, widać „Ty: …” i „Jarvis: …”, słychać odpowiedź | |
| 5 | Po odpowiedzi poczekaj | Wraca „Czekam na „hey Jarvis”…” | |
| 6 | „hey Jarvis”, potem pytanie nawiązujące do poprzedniego | Jarvis pamięta rozmowę | |
| 7 | „hey Jarvis”, potem „Powiedz zdanie: hey Jarvis, dzień dobry” | Jarvis nie budzi się od własnego głosu | |
| 8 | Powiedz „hey Jarvis”, gdy Jarvis mówi | Brak reakcji, wypowiedź trwa do końca | |
| 9 | „hey Jarvis”, a po sygnale milcz 10 s | „Nic nie usłyszałem…” i powrót do nasłuchu | |
| 10 | Ctrl+C w trakcie nasłuchu | Program kończy się bez błędu | |
| 11 | Zatrzymaj `jarvis serve`, uruchom `uv run jarvis voice --wake` | „Jarvis nie działa, uruchom `jarvis serve`.” | |

## Gdy coś nie działa

- Jarvis nie słyszy wezwania: obniż `JARVIS_WAKE_THRESHOLD` (np. 0.3).
- Budzi się bez wezwania: podnieś próg (np. 0.7).
- Ucina wypowiedź w pauzie: zwiększ `JARVIS_VAD_SILENCE_MS` (np. 1200).
- „Nie znaleziono mikrofonu”: sprawdź domyślne urządzenie i zgodę systemu na dostęp do mikrofonu.
- W stałym hałasie nagranie kończy się najpóźniej po 2 minutach.
