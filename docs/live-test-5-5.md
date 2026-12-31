# Test na żywo fazy 5.5

Krótki scenariusz dla użytkownika: budzenie imieniem, krótkie odpowiedzi, przerywanie, głosy
i zlecanie pracy jednym kliknięciem. Trwa ok. 30 minut i zużywa limit subskrypcji (rozmowa i jedno
małe zadanie Fridaya). Dokładniejszy test głosu: [`voice-manual-test.md`](voice-manual-test.md).

Komendy `jarvis` uruchamiaj z katalogu repo Jarvisa. Zmienne środowiska są w składni PowerShell.

## Przygotowanie

1. `uv sync` (pobiera też biblioteki CUDA, ok. 1,3 GB) i
   `uv run python scripts/download_models.py` (trzy głosy).
2. Zatrzymaj działającą usługę, aplikację i bota: zmiany działają dopiero po ponownym starcie.
3. Przygotuj repo testowe `friday-test` jak w [`live-test-2-5.md`](live-test-2-5.md)
   (Przygotowanie, krok 3). Jeśli już je masz, `git status` ma pokazać gałąź `main` i brak zmian.
4. Terminal 1:

   ```powershell
   $env:FRIDAY_WORKDIR = "$HOME\friday-test"
   $env:FRIDAY_BRANCH = "main"
   uv run jarvis serve
   ```

5. Resztę komend wpisuj w terminalu 2. Najlepiej zamknij gry, bo zajmują pamięć karty.

## 1. Głos Jarvisa

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 1 | `uv run jarvis voices` | Trzy głosy mówią to samo zdanie | |
| 2 | Wpisz najlepszy do `.env` jako `JARVIS_TTS_VOICE`, potem `uv run jarvis say "Dzień dobry"` | Słychać wybrany głos | |

## 2. Rozmowa

Uruchom `uv run jarvis voice --wake`. Pierwsze użycie może pobrać model mowy (ok. 1,5 GB).

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 3 | „Jarvis, która jest godzina w Tokio?” jednym ciągiem | Odpowiedź bez sygnału i bez powtarzania pytania, w 1–2 zdaniach; brak komunikatu „GPU niedostępne…” | |
| 4 | Bez imienia: „A w Nowym Jorku?” | Jarvis wie, o co chodzi | |
| 5 | „Opowiedz dokładnie, w pięciu zdaniach, o Krakowie” | Dwa zdania i „Rozwinąć?”; cały tekst na ekranie | |
| 6 | „Tak” | Od razu reszta tekstu | |
| 7 | Poproś o kolejną dłuższą odpowiedź i przerwij ją słowem „Jarvis” | Milknie w ok. 2–3 s, sygnał, słucha nowego pytania | |
| 8 | Jeszcze raz, ale przerwij spacją (okno terminala aktywne) | Milknie od razu | |
| 9 | Zdanie z nazwami, np. „Czym się różni GitHub od Obsidiana?” | Nazwy w „Ty: …” są poprawne; jeśli nie, dopisz je do `private/stt-hints.txt` | |
| 10 | Kilka krótkich odpowiedzi: „tak”, „nie”, „dobrze” | Żadna nie zamienia się w „kończymy” | |
| 11 | „Kończymy” | „Dobrze”, niższy sygnał, „Czekam na „Jarvis”…” | |
| 12 | Przez 2 minuty rozmawiaj lub włącz film, bez imienia | Jarvis się nie budzi | |

## 3. Zlecenie jednym kliknięciem

Otwórz `uv run jarvis app` w terminalu 3 albo bota Telegram (`uv run jarvis telegram`).

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 13 | Na głos: „Jarvis, przydałaby się w projekcie funkcja, która liczy słowa w tekście” | Jarvis sam proponuje zlecenie, bez słowa „zadanie”; najwyżej jedno pytanie | |
| 14 | Inbox (w aplikacji „Odśwież”) | Jedno „Zlecenie”: agent `friday`, tytuł, cel i kryteria; żadne zadanie jeszcze nie ruszyło | |
| 15 | Kliknij ✅ | Powstaje zadanie i Friday od razu zaczyna | |
| 16 | Po kilku–kilkunastu minutach `uv run jarvis task list` | Zadanie ma status `done`, a w `friday-test` jest jeden nowy commit | |
| 17 | „Jarvis, dodaj do projektu funkcję odwracającą tekst”, potem ❌ | Propozycja trafia do archiwum, zadanie nie powstaje | |
| 18 | „Jarvis, zapamiętaj, że wolę krótkie odpowiedzi” | Zapisuje od razu, bez propozycji w Inboxie | |

## 4. Raport

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 19 | `uv run jarvis report daily` i otwórz plik z `30 Raporty/Dzienne/` | Na początku pliku są pola `od` i `do`, a streszczenie obejmuje dzisiejsze rozmowy | |

Pierwszy raport po aktualizacji może powtórzyć rozmowy z dnia poprzedniego raportu.

## 5. Wznowienie po limicie (przy okazji)

Nie wyczerpuj limitu specjalnie. Gdy kiedyś skończy się w trakcie pracy Fridaya:

- `uv run jarvis task show <id>` pokazuje `blocked` i powód `limit`,
- zostaw usługę włączoną, nie zmieniaj plików w repo Fridaya i nie odkładaj ich przez `git stash`,
- nie klikaj „Odblokuj”, bo to odwołuje wznowienie,
- krótko po odnowieniu limitu zadanie rusza samo; gdy godzina odnowienia nie jest znana, dopiero po
  ponownym starcie usługi.

## Po teście

- Zamknij terminal 1. Następne `jarvis serve` w nowym terminalu użyje `FRIDAY_WORKDIR` z `.env`.
- Zapisz kroki, które się nie udały, razem z tekstem z ekranu. Szczegóły są w `logs/jarvis.log`.
  Komunikaty trybu głosowego widać tylko w terminalu.
