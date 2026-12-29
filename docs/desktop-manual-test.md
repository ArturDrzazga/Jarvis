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
