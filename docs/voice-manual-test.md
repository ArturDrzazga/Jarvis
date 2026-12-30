# Test ręczny trybu głosowego (`jarvis voice --wake`)

Testy automatyczne używają atrap audio. Ten scenariusz sprawdza prawdziwy mikrofon, głośnik
i modele. Trwa ok. 15 minut.

## Przygotowanie

1. `uv sync` i `uv run python scripts/download_models.py` (głos Piper).
2. W `.env` ustaw `JARVIS_VAULT_DIR` i `JARVIS_LOCAL_TOKEN`.
3. Ustaw w systemie domyślny mikrofon i głośnik.
4. Terminal 1: `uv run jarvis serve`.
5. Terminal 2: `uv run jarvis voice --wake`.

Po słowach „hey Jarvis” poczekaj na sygnał i dopiero wtedy mów. Dalsze wypowiedzi nie wymagają
wake worda, dopóki Jarvis nie zaśnie (60 s ciszy albo „śpij”). Słowa wypowiedziane przed
sygnałem nie są nagrywane. Pierwsza tura trwa dłużej, bo wczytują się modele mowy (przy pierwszym
użyciu model rozpoznawania jest też pobierany).

## Scenariusz

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 1 | Uruchom tryb i milcz przez minutę | Widać „Czekam na „hey Jarvis”…”, nic się nie włącza | |
| 2 | Powiedz zwykłe zdanie bez wake word | Brak reakcji | |
| 3 | Powiedz „hey Jarvis” | Krótki sygnał i komunikat „Słucham…” | |
| 4 | Po sygnale zapytaj „Jakie mam zadania?” i zamilknij | Nagranie kończy się samo, widać „Ty: …” i „Jarvis: …”, słychać odpowiedź | |
| 5 | Zaraz po odpowiedzi, bez „hey Jarvis”, zadaj pytanie nawiązujące do poprzedniego | Widać „Słucham…”, Jarvis odpowiada i pamięta rozmowę | |
| 6 | Klaśnij albo stuknij w biurko, potem milcz | Brak odpowiedzi | |
| 7 | Bez „hey Jarvis”: „Powiedz zdanie: hey Jarvis, dzień dobry” | Jarvis nie budzi się od własnego głosu | |
| 8 | Powiedz „hey Jarvis”, gdy Jarvis mówi | Brak reakcji, wypowiedź trwa do końca | |
| 9 | Po odpowiedzi milcz przez minutę | Niższy sygnał i „Czekam na „hey Jarvis”…” | |
| 10 | „hey Jarvis”, potem pytanie o wcześniejszą rozmowę | Jarvis nadal ją pamięta | |
| 11 | Powiedz „Jarvis, śpij” | „Dobrze”, niższy sygnał i „Czekam na „hey Jarvis”…” | |
| 12 | „hey Jarvis”, a po sygnale samo „śpij” | To samo co w kroku 11 | |
| 13 | Ctrl+C w trakcie nasłuchu | Program kończy się bez błędu | |
| 14 | Zatrzymaj `jarvis serve`, uruchom `uv run jarvis voice --wake` | „Jarvis nie działa, uruchom `jarvis serve`.” | |
| 15 | Poproś „Opowiedz dokładnie, w pięciu zdaniach, o Krakowie”, a po „Rozwinąć?” powiedz „tak” | Słychać 2 zdania i „Rozwinąć?”, na ekranie jest całość; po „tak” od razu reszta, bez nowego „Jarvis: …” | |
| 16 | Powtórz krok 15, ale po „Rozwinąć?” zadaj inne pytanie | Zwykła odpowiedź na nowe pytanie | |

## Gdy coś nie działa

- Jarvis nie słyszy wezwania: obniż `JARVIS_WAKE_THRESHOLD` (np. 0.3).
- Budzi się bez wezwania: podnieś próg (np. 0.7).
- Zasypia za szybko albo za późno: zmień `JARVIS_AWAKE_TIMEOUT_S`.
- Ignoruje samo „śpij”: słowo zostało źle rozpoznane, powiedz „Jarvis, śpij”.
- Ignoruje krótkie „nie” (albo „tak”, gdy nie pytał „Rozwinąć?”): słowo trwało krócej niż 0,25 s, powiedz je wyraźniej.
- Ucina wypowiedź w pauzie: zwiększ `JARVIS_VAD_SILENCE_MS` (np. 1200).
- „Nie znaleziono mikrofonu”: sprawdź domyślne urządzenie i zgodę systemu na dostęp do mikrofonu.
- W stałym hałasie nagranie kończy się najpóźniej po 2 minutach.
