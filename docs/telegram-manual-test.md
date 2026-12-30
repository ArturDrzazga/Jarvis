# Test ręczny fazy 3: Telegram, Inbox i raporty

Testy automatyczne używają atrap Telegrama i modelu. Ten scenariusz sprawdza prawdziwego bota,
telefon i działającą usługę. Trwa ok. 45 minut i zużywa limit subskrypcji (rozmowa, jedno zadanie
Fridaya i raporty).

Komendy uruchamiaj z katalogu repo Jarvisa. Zmienne środowiskowe są w składni PowerShell, działają
tylko w swoim terminalu i mają pierwszeństwo przed `.env`.

## Przygotowanie

1. Bot: w Telegramie napisz do @BotFather `/newbot` i skopiuj token. Swoje numeryczne ID odczytasz
   u @userinfobot. Otwórz swojego bota i naciśnij Start, inaczej nie będzie mógł do Ciebie pisać.
2. W `.env` ustaw `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_ID`, `JARVIS_VAULT_DIR`
   i `JARVIS_LOCAL_TOKEN`. Tokenu nikomu nie wysyłaj.
3. `uv sync` i `uv run python scripts/download_models.py` (głos Piper, do głosówek).
4. Osobne repo testowe `friday-test`: krok 3 przygotowania w [`live-test-2-5.md`](live-test-2-5.md).
   Friday będzie w nim commitować.
5. Terminal 1, usługa:

   ```powershell
   $env:FRIDAY_WORKDIR = "$HOME\friday-test"
   $env:FRIDAY_BRANCH = "main"
   uv run jarvis serve
   ```

6. Terminal 2, bot (odpowiedzi także głosem):

   ```powershell
   $env:TELEGRAM_VOICE_REPLY = "true"
   uv run jarvis telegram
   ```

   Oczekiwane: „Bot Telegram działa. Ctrl+C kończy.”, bez ostrzeżenia o usłudze.
   Usługa może po starcie nadrobić raport za wczoraj, więc skrót „📋 Raport dzienny …” to nie błąd.

## 1. Rozmowa

| Nr | Krok (w czacie z botem) | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 1 | `/start`, potem `/pomoc` | Powitanie i lista czterech komend | |
| 2 | „Zapamiętaj na chwilę liczbę 42” | Widać „pisze…”, potem odpowiedź | |
| 3 | „Jaka to była liczba?” | Jarvis podaje 42 | |
| 4 | `/nowa`, potem „Jaka to była liczba?” | „Zaczynamy nową rozmowę.”, Jarvis nie zna liczby | |
| 5 | „Napisz bardzo długi tekst o historii Internetu, co najmniej 6000 znaków” | Odpowiedź w kilku wiadomościach, nic nie jest ucięte | |
| 6 | Głosówka: „Jakie mam zadania?” | Odpowiedź tekstem, a po niej głosówką (pierwsza trwa dłużej) | |
| 7 | „Powtórz dokładnie: TEST_TOKEN=abc123” | Zamiast wartości jest `[ukryto]` | |

## 2. Dostęp

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 8 | Z innego konta Telegram napisz do bota (pomiń, jeśli nie masz drugiego konta) | Brak odpowiedzi; w `logs/telegram.log` jest ID tego konta bez treści wiadomości | |
| 9 | Zatrzymaj usługę (Ctrl+C w terminalu 1) i napisz do bota | Krótki komunikat, że Jarvis nie działa; bot nie kończy pracy | |
| 10 | Uruchom usługę ponownie w terminalu 1 i napisz jeszcze raz | Normalna odpowiedź | |

## 3. Inbox i praca Fridaya

W miejsce `T-0001` wpisz ID, które poda bot.

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 11 | „Zaproponuj zadanie na później: funkcja is_even(n) w pakiecie friday_test, z testami” | W ciągu kilkunastu sekund przychodzi propozycja z przyciskami; plik `P-….md` jest w `00 Inbox/` | |
| 12 | Kliknij ❌ Odrzuć | „❌ Odrzucona.”, przyciski znikają, plik jest w `00 Inbox/Archiwum/`, zadanie nie powstało | |
| 13 | Powtórz krok 11 i kliknij ✅ Zatwierdź | „✅ Zatwierdzona. Utworzono zadanie T-0001.” | |
| 14 | „Zaproponuj uruchomienie zadania T-0001”, ale nic nie klikaj; wyślij `/inbox` | Ta sama propozycja drugi raz, z przyciskami; Friday nie zaczął pracy | |
| 15 | Kliknij ✅ w jednej z tych wiadomości | „✅ Zatwierdzona. Friday zaczyna T-0001.” | |
| 16 | Kliknij ✅ w drugiej | „✅ Zatwierdzona.”, bez drugiego uruchomienia | |
| 17 | W trakcie pracy Fridaya zadaj botowi zwykłe pytanie | Jarvis odpowiada, nie czeka na Fridaya | |
| 18 | Poczekaj na koniec (kilka–kilkanaście minut) | Wiadomość „✅ T-0001 zrobione (done)” z tytułem i jednym zdaniem wyniku | |
| 19 | `/inbox` | „Żadna propozycja nie czeka na decyzję.” | |

Jeśli w kroku 18 przyjdzie „⛔ … zablokowane” albo „⚠️ … nie zostało rozpoczęte”, powiadomienie też
działa. Powód pokaże `uv run jarvis task show T-0001`.

## 4. Raporty

Raport z tego dnia zostanie zastąpiony. Jeśli masz w nim swoje dopiski, najpierw go skopiuj.

| Nr | Krok | Oczekiwany wynik | OK? |
|---:|---|---|---|
| 20 | Terminal 3: `uv run jarvis report daily` | W `30 Raporty/Dzienne/` jest plik z dzisiejszą datą: sekcja „Rozmowy” zgodna z testem i sekcja „Agenci” z liczbami | |
| 21 | Poszukaj w tym pliku `abc123` | Nie ma | |
| 22 | Zatrzymaj usługę. W terminalu 1 ustaw `$env:JARVIS_DAILY_REPORT_TIME` na godzinę za 3 minuty, np. `"17:45"`, i uruchom `uv run jarvis serve` | O tej godzinie (do kilku minut później) bot wysyła „📋 Raport dzienny …” z punktami i liczbami | |
| 23 | Zatrzymaj usługę, uruchom ponownie i poczekaj 2 minuty | Drugi skrót nie przychodzi | |
| 24 | Nieobowiązkowo: `uv run jarvis report monthly --month 2026-12` (wpisz bieżący miesiąc) | W `30 Raporty/Miesięczne/` jest plik z sekcjami Decyzje, Ustalenia, Preferencje, Otwarte sprawy | |

Automatyczny raport powstaje raz dziennie. Jeśli dzisiejszy już był (np. test po 21:00), krok 22 nic
nie wyśle: powtórz go następnego dnia. Raport miesięczny z kroku 24 jest niepełny, więc po końcu
miesiąca zrób go tą samą komendą jeszcze raz.

## Po teście

- Zamknij terminale 1 i 2. W nowych obowiązują znowu wartości z `.env`.
- Rozmowy po godzinie z kroku 22 nie trafią do dzisiejszego raportu; dopisze je ponowne
  `uv run jarvis report daily`.
- Zapisz kroki, które się nie udały, razem z tekstem z ekranu.

## Gdy coś nie działa

- „Telegram odrzucił token”: sprawdź `TELEGRAM_BOT_TOKEN` w `.env`.
- Bot milczy: sprawdź `TELEGRAM_ALLOWED_USER_ID` (to liczba, nie nazwa użytkownika) i czy piszesz
  w czacie prywatnym. ID odrzuconych osób jest w `logs/telegram.log`.
- `TelegramConflictError` w `logs/telegram.log`: działa drugi bot z tym samym tokenem, zamknij go.
- Propozycje i powiadomienia nie przychodzą: naciśnij Start w czacie z botem i sprawdź, czy
  działa usługa.
- Raport nie powstaje: przyczyna jest w `logs/jarvis.log`, a następna próba po 30 minutach.
