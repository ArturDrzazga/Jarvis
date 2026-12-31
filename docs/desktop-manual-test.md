# Test ręczny fazy 5: aplikacja desktopowa

Testy automatyczne sprawdzają serwowanie plików i API z atrapą modelu. Ten scenariusz sprawdza
prawdziwą stronę i rozmowę. Kolejne zadania fazy 5 dopisują tu swoje sekcje.

## Przygotowanie

1. W `.env` jest `JARVIS_LOCAL_TOKEN`. Tokenu nikomu nie wysyłaj.
2. Terminal, w katalogu repo: `uv run jarvis serve`.
3. Przeglądarka (Edge lub Chrome): <http://127.0.0.1:8765/app>. Jeśli w `.env` jest inny
   `JARVIS_PORT`, użyj jego.

## 1. Token

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 1 | Otwórz stronę | Ciemna strona z polem „Token”; rozmowy nie widać | |
| 2 | Wpisz `zly-token` i naciśnij „Połącz” | „Token jest nieprawidłowy…”, pole zostaje | |
| 3 | Wklej właściwy token i naciśnij „Połącz” | „W czym pomóc?” i pole wiadomości; tokenu nie ma w adresie | |
| 4 | Odśwież stronę (F5) | Strona znów prosi o token | |

## 2. Rozmowa

Zużywa limit subskrypcji (kilka krótkich wiadomości).

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 5 | „Zapamiętaj na chwilę liczbę 42”, Enter | Wiadomość po prawej, licznik sekund, potem odpowiedź | |
| 6 | „Jaka to była liczba?” | Jarvis podaje 42; wcześniejsze wiadomości nadal widać | |
| 7 | Wpisz dwie linie (Shift+Enter) i wyślij | Pole rośnie, a w rozmowie są dwie linie | |
| 8 | „Odpisz dokładnie: `<b>test</b> <img src=x>`” | Widać znaczniki jako tekst, bez pogrubienia i obrazka | |
| 9 | „Nowa rozmowa”, potem „Jaka to była liczba?” | Historia znika, Jarvis nie zna liczby | |
| 10 | „Napisz długi tekst o historii Internetu” | Długa odpowiedź się przewija, pole wiadomości zostaje na dole | |

## 3. Błędy i wygląd

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 11 | Zatrzymaj usługę (Ctrl+C) i wyślij wiadomość | „Jarvis nie działa…”, treść wiadomości wraca do pola | |
| 12 | Uruchom usługę ponownie i wyślij jeszcze raz | Normalna odpowiedź, bez ponownego podawania tokenu | |
| 13 | Zwęź okno do ok. 400 px | Nic się nie nakłada i nie ma poziomego paska przewijania | |
| 14 | Przejdź po stronie klawiszem Tab | Widać, który element jest zaznaczony | |

## 4. Zadania

Potrzebne są dwa zadania w vaulcie: jedno `todo` i jedno `blocked`. Kroki 21 i 22 uruchamiają
prawdziwego Fridaya, więc wybierz małe zadanie; zużywa to limit subskrypcji.

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 15 | Kliknij „Zadania” | Lista od najnowszych, z numerem i statusem; „Nowa rozmowa” znika | |
| 16 | Zmień „Status” na „Zablokowane”, potem na „Wszystkie” | Lista pokazuje tylko wybrane zadania, potem znów wszystkie | |
| 17 | Kliknij zadanie | Obok widać cel, kryteria i log jako zwykły tekst | |
| 18 | Otwórz zadanie `blocked` i naciśnij „Odblokuj” | „Odblokowano…”, status „Do zrobienia”, nowy wpis w logu | |
| 19 | Otwórz zadanie `todo` i naciśnij „Uruchom” | Pytanie o potwierdzenie; zadanie jeszcze nie rusza | |
| 20 | „Anuluj” | Wraca „Uruchom”, status bez zmian | |
| 21 | „Uruchom”, potem „Uruchom zadanie” | „Friday zaczyna…” albo powód odmowy (np. zła gałąź, brudne repo) | |
| 22 | Po chwili „Odśwież” | Status „W toku”, w logu są nowe wpisy | |
| 23 | Wróć do „Rozmowa” | Wcześniejsza rozmowa nadal jest widoczna | |
| 24 | Zwęź okno do ok. 400 px i otwórz zadanie | Widać same szczegóły; „Wróć do listy” pokazuje listę | |

## 5. Inbox

Potrzebne są trzy propozycje. Poproś Jarvisa w rozmowie o zaproponowanie dwóch małych zadań na później
i uruchomienia istniejącego zadania `todo`. Krok 30 uruchamia prawdziwego Fridaya, więc wybierz
małe zadanie; zużywa to limit subskrypcji.

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 25 | Kliknij „Inbox” | Propozycje od najstarszej, z całą treścią jako zwykły tekst i przyciskami ✅ / ❌; niżej „Archiwum decyzji” | |
| 26 | „✅ Zatwierdź” przy nowym zadaniu | „P-…: zatwierdzona. Utworzono zadanie T-…”, propozycja przechodzi do archiwum | |
| 27 | „❌ Odrzuć” przy drugim zadaniu | „P-…: odrzucona.”, propozycja jest pierwsza w archiwum | |
| 28 | Kliknij pozycję w archiwum, potem „Odśwież” | Widać treść, typ, decyzję i jej datę; po odświeżeniu pozycja zostaje rozwinięta | |
| 29 | Otwórz „Zadania” | Jest zadanie z kroku 26, nie ma zadania z kroku 27 | |
| 30 | W „Inbox” zatwierdź uruchomienie zadania | „Friday zaczyna T-…” albo „czeka w kolejce”; przy odmowie powód, a propozycja nadal czeka | |
| 31 | Odrzuć propozycję w Telegramie, a potem zatwierdź ją w niezmienionym widoku aplikacji | „…ma już decyzję…”, lista sama się odświeża | |
| 32 | Zatrzymaj usługę (Ctrl+C) i naciśnij „Odśwież” | „Jarvis nie działa…”, lista zostaje na ekranie | |

## 6. Status

Krok 35 uruchamia prawdziwego Fridaya, więc wybierz dwa małe zadania `todo`; zużywa to limit
subskrypcji.

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 33 | Uruchom usługę i kliknij „Status” | „Usługa działa. Stan z …”, „Friday nad niczym nie pracuje.”, tabela zużycia | |
| 34 | Wyślij wiadomość w „Rozmowa” i wróć do „Status” | „Rozmowa” i „Razem” większe o 1 w obu kolumnach | |
| 35 | Uruchom dwa zadania w „Zadania” i wróć do „Status” | Pierwsze jako bieżące z czasem pracy, drugie w kolejce | |
| 36 | Po minucie „Odśwież” | Czas pracy i godzina stanu są nowsze | |
| 37 | Kliknij numer zadania | Otwiera się „Zadania” ze szczegółami tego zadania | |
| 38 | Zatrzymaj usługę (Ctrl+C) i w „Status” naciśnij „Odśwież” | „Jarvis nie działa…”, stare dane znikają | |

## 7. Raporty

Potrzebne są raporty w `30 Raporty/` w vaulcie. Jeśli ich nie ma, przy działającej usłudze zrób je
komendami `uv run jarvis report daily` i `uv run jarvis report monthly`; streszczenie rozmów
zużywa limit subskrypcji.

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 39 | Uruchom usługę i kliknij „Raporty” | Lista dni od najnowszego; „Rodzaj” to „Dzienne” | |
| 40 | Kliknij raport | Obok tytuł z datą i treść jako zwykły tekst, taka jak w Obsidianie | |
| 41 | Zmień „Rodzaj” na „Miesięczne” i otwórz raport | Lista miesięcy; treść zaczyna się od „Decyzje”, bez pola `dni` | |
| 42 | Dopisz w Obsidianie linię w otwartym raporcie i naciśnij „Odśwież” | Podgląd pokazuje nową linię | |
| 43 | Zwęź okno do ok. 400 px i otwórz raport | Widać sam podgląd; „Wróć do listy” pokazuje listę | |
| 44 | Zatrzymaj usługę (Ctrl+C) i naciśnij „Odśwież” | „Jarvis nie działa…” | |

## 8. Okno aplikacji

Zacznij bez działającej usługi (`jarvis serve` zatrzymane). Kroki 46–48 dotyczą usługi
uruchomionej przez aplikację, a 49–51 usługi uruchomionej wcześniej.

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 45 | `uv run jarvis app` | Po chwili otwiera się ciemne okno „Jarvis” od razu z rozmową, bez pytania o token | |
| 46 | Wyślij wiadomość i zaznacz odpowiedź myszą | Jarvis odpowiada, tekst da się skopiować | |
| 47 | W drugim terminalu `uv run jarvis usage` | Licznik: usługa działa razem z oknem | |
| 48 | Kliknij „Zakończ” w menu ikony w zasobniku i powtórz `uv run jarvis usage` | Komenda `app` kończy się po kilku sekundach, potem „Jarvis nie działa…” | |
| 49 | `uv run jarvis serve`, a w drugim terminalu `uv run jarvis app` | Okno otwiera się i korzysta z działającej usługi | |
| 50 | Kliknij „Zakończ” w menu ikony i uruchom `uv run jarvis usage` | Licznik: usługa nadal działa | |
| 51 | Zatrzymaj usługę (Ctrl+C) | Terminal `serve` kończy pracę jak zwykle | |

## 9. Ikona w zasobniku

Zacznij bez działającej usługi. Ikona jest obok zegara, czasem pod strzałką „Pokaż ukryte ikony”.

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 52 | `uv run jarvis app` | Obok okna pojawia się ikona z literą J i podpowiedzią „Jarvis” | |
| 53 | Wyślij wiadomość i zamknij okno krzyżykiem | Okno znika także z paska zadań, ikona zostaje, komenda działa dalej | |
| 54 | Kliknij ikonę | Okno wraca z tą samą rozmową | |
| 55 | Zminimalizuj okno i wybierz „Otwórz” z menu (prawy przycisk myszy) | Okno wraca na wierzch | |
| 56 | Zamknij okno i wybierz „Status” | Okno otwiera się na widoku „Status” | |
| 57 | Zamknij okno i wybierz „Nowa rozmowa” | Okno otwiera się na pustej rozmowie | |
| 58 | Wyślij wiadomość i przed odpowiedzią wybierz „Nowa rozmowa” | Widać rozmowę i oczekiwanie; trwająca rozmowa nie jest czyszczona | |
| 59 | Zamknij okno i wybierz „Zakończ” | Ikona znika, komenda kończy się po kilku sekundach | |
| 60 | Uruchom `uv run jarvis app` jeszcze raz i naciśnij Ctrl+C w terminalu | Okno i ikona znikają, komenda się kończy | |
| 61 | Przy schowanym oknie wyloguj się z Windows | Jarvis nie wstrzymuje wylogowania | |
