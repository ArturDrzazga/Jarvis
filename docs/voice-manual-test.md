# Test ręczny trybu głosowego (`jarvis voice --wake`)

Testy automatyczne używają atrap audio. Ten scenariusz sprawdza prawdziwy mikrofon, głośnik
i modele. Trwa ok. 15 minut.

## Przygotowanie

1. `uv sync` i `uv run python scripts/download_models.py` (głos Piper).
2. W `.env` ustaw `JARVIS_VAULT_DIR` i `JARVIS_LOCAL_TOKEN`.
3. Ustaw w systemie domyślny mikrofon i głośnik.
4. Terminal 1: `uv run jarvis serve`.
5. Terminal 2: `uv run jarvis voice --wake`.

Powiedz pytanie od razu z imieniem albo samo „Jarvis” i poczekaj na sygnał. Dalsze wypowiedzi nie wymagają
wake worda, dopóki Jarvis nie zaśnie (60 s ciszy albo „kończymy”). Po samym
„Jarvis” słowa wypowiedziane przed sygnałem nie są nagrywane. Pierwsza tura trwa dłużej, bo wczytują się modele mowy (przy pierwszym
użyciu model rozpoznawania jest też pobierany).

## Scenariusz

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 1 | Uruchom tryb i milcz przez minutę | Widać „Czekam na „Jarvis”…”, nic się nie włącza | |
| 2 | Powiedz zwykłe zdanie bez wake word | Brak reakcji | |
| 3 | Powiedz „Jarvis” | Krótki sygnał i komunikat „Słucham…” | |
| 4 | Po sygnale zapytaj „Jakie mam zadania?” i zamilknij | Nagranie kończy się samo, widać „Ty: …” i „Jarvis: …”, słychać odpowiedź | |
| 5 | Zaraz po odpowiedzi, bez „Jarvis”, zadaj pytanie nawiązujące do poprzedniego | Widać „Słucham…”, Jarvis odpowiada i pamięta rozmowę | |
| 6 | Klaśnij albo stuknij w biurko, potem milcz | Brak odpowiedzi | |
| 7 | Bez „Jarvis”: „Powiedz zdanie: Jarvis, dzień dobry” | Jarvis nie budzi się od własnego głosu | |
| 8 | Poproś o dłuższą odpowiedź i powiedz „Jarvis”, gdy Jarvis mówi | W ciągu ok. 2–3 s milknie, słychać sygnał i widać „Słucham…”; nowe pytanie działa | |
| 9 | Po odpowiedzi milcz przez minutę | Niższy sygnał i „Czekam na „Jarvis”…” | |
| 10 | „Jarvis”, potem pytanie o wcześniejszą rozmowę | Jarvis nadal ją pamięta | |
| 11 | Powiedz „Jarvis, kończymy” | „Dobrze”, niższy sygnał i „Czekam na „Jarvis”…” | |
| 12 | „Jarvis”, a po sygnale samo „kończymy” | To samo co w kroku 11 | |
| 13 | Ctrl+C w trakcie nasłuchu | Program kończy się bez błędu | |
| 14 | Zatrzymaj `jarvis serve`, uruchom `uv run jarvis voice --wake` | „Jarvis nie działa, uruchom `jarvis serve`.” | |
| 15 | Poproś „Opowiedz dokładnie, w pięciu zdaniach, o Krakowie”, a po „Rozwinąć?” powiedz „tak” | Słychać 2 zdania i „Rozwinąć?”, na ekranie jest całość; po „tak” od razu reszta, bez nowego „Jarvis: …” | |
| 16 | Powtórz krok 15, ale po „Rozwinąć?” zadaj inne pytanie | Zwykła odpowiedź na nowe pytanie | |
| 17 | Uśpiony Jarvis: „Jarvis, jaka jutro pogoda?” jednym ciągiem | Bez sygnału: „Ty: jaka jutro pogoda?” i odpowiedź | |
| 18 | Uśpiony Jarvis: jednym ciągiem polecenie dłuższe niż 3 s, zaczęte od „Jarvis” | „Ty: …” zawiera całe polecenie | |
| 19 | Włącz radio albo film na 2 minuty | Jarvis się nie budzi (chyba że padnie jego imię) | |
| 20 | Naciśnij spację, gdy Jarvis mówi | Milknie od razu, sygnał i „Słucham…” | |
| 21 | Poproś „Powtórz: Jarvis to mój asystent i ma na imię Jarvis” i nic nie mów | Jarvis nie przerywa sam sobie | |
| 22 | Powtórz krok 21, ale w trakcie zdania z imieniem powiedz „Jarvis”, a potem naciśnij spację | Na głos nie reaguje, na spację milknie | |
| 23 | Poproś o dłuższą odpowiedź na głośnikach i nic nie mów | Jarvis mówi do końca, echo go nie przerywa | |
| 24 | Przerwij pierwsze zdanie długiej odpowiedzi, po sygnale powiedz „dalej” | Jarvis czyta resztę odpowiedzi (od trzeciego zdania) | |

## Gdy coś nie działa

- Jarvis nie słyszy wezwania: dopisz do `JARVIS_WAKE_WORDS` pisownię, którą daje model, albo ustaw
  `JARVIS_WAKE_STT_MODEL=small` (dokładniejszy, ale wolniejszy).
- Nie daje się przerwać głosem: jego własny głos zagłusza Twój. Ścisz głośnik, użyj słuchawek albo
  spacji (okno terminala musi być aktywne).
- Budzi się bez wezwania: skróć listę `JARVIS_WAKE_WORDS`.
- Z `JARVIS_WAKE_ENGINE=openwakeword` wezwanie to „hey Jarvis”, a czułość ustawia
  `JARVIS_WAKE_THRESHOLD` (0.3 czulej, 0.7 ostrożniej).
- Zasypia za szybko albo za późno: zmień `JARVIS_AWAKE_TIMEOUT_S`.
- Ignoruje „kończymy”: słowo zostało źle rozpoznane. Dopisz do `JARVIS_SLEEP_WORDS` pisownię, którą
  widać po „Ty: …”.
- Przekręca nazwę własną: dopisz ją do `private/stt-hints.txt` i uruchom tryb ponownie.
- Ignoruje krótkie „nie” (albo „tak”, gdy nie pytał „Rozwinąć?”): słowo trwało krócej niż 0,25 s, powiedz je wyraźniej.
- Ucina wypowiedź w pauzie: zwiększ `JARVIS_VAD_SILENCE_MS` (np. 1200).
- „Nie znaleziono mikrofonu”: sprawdź domyślne urządzenie i zgodę systemu na dostęp do mikrofonu.
- W stałym hałasie nagranie kończy się najpóźniej po 2 minutach.
