# Autostart aplikacji desktopowej

Jak dodać `jarvis app` do autostartu Windows 11. Robisz to samodzielnie: Jarvis niczego nie
instaluje i nie zmienia ustawień systemu. Wystarczy skrót w folderze Autostart, bez uprawnień
administratora.

## Zanim zaczniesz

1. W katalogu repo uruchom `uv run jarvis app`. Okno ma się otworzyć od razu z rozmową. Jeśli
   pojawia się błąd, najpierw go napraw, bo z autostartu trudniej go zobaczyć.
2. Zakończ aplikację: prawy przycisk myszy na ikonie w zasobniku, „Zakończ”.

## Dodanie

1. Naciśnij `Win+R`, wpisz `shell:startup` i naciśnij Enter. Otworzy się folder Autostart Twojego
   konta.
2. Kliknij w nim prawym przyciskiem myszy i wybierz „Nowy” → „Skrót”.
3. Jako lokalizację wpisz poniższą linię, ze swoją ścieżką do repo zamiast `C:\sciezka\do\jarvis`
   i z cudzysłowami:

   ```text
   "C:\sciezka\do\jarvis\.venv\Scripts\jarvis.exe" app
   ```

4. Nazwij skrót `Jarvis` i zakończ kreator.
5. Kliknij skrót prawym przyciskiem myszy, wybierz „Właściwości” i w polu „Uruchom” ustaw
   „Zminimalizowane”. Dzięki temu okno konsoli nie zasłoni pulpitu.

Plik `.env` jest czytany z katalogu repo, więc tokenu nie wpisuj do skrótu.

## Sprawdzenie

1. Kliknij skrót dwukrotnie. Powinno otworzyć się okno Jarvisa, a obok zegara pojawić się ikona.
2. Zakończ aplikację z menu ikony, wyloguj się z Windows i zaloguj ponownie. Jarvis powinien
   uruchomić się sam; Windows może to zrobić z opóźnieniem.

## Co warto wiedzieć

- **Okno konsoli** zostaje zminimalizowane na pasku zadań. Nie zamykaj go, bo zakończy to także
  aplikację.
- **Okno Jarvisa** otwiera się przy każdym logowaniu. Krzyżyk chowa je do zasobnika.
- **Usługa** działa tak długo jak aplikacja, która ją uruchomiła. „Zakończ” zatrzymuje ją też dla
  bota Telegram, a zadanie, nad którym pracuje Friday, dostaje status `blocked`.
- **`jarvis serve`** nie wystartuje, gdy usługę uruchomiła już aplikacja, bo port jest zajęty.
  Osobna usługa jest wtedy niepotrzebna.
- **Drugie uruchomienie** otwiera drugie okno i drugą ikonę, więc nie klikaj skrótu, gdy Jarvis
  już działa.
- **Aktualizacja:** przed `uv sync` zakończ aplikację. Windows blokuje plik `jarvis.exe`, dopóki
  działa.
- **Przeniesienie repo:** usuń folder `.venv`, uruchom `uv sync` i popraw ścieżkę w skrócie.
- Bot (`jarvis telegram`) to osobny proces i ten skrót go nie uruchamia.

## Wyłączenie

- Na jakiś czas: Menedżer zadań (`Ctrl+Shift+Esc`) → „Aplikacje autostartu” → `Jarvis` → „Wyłącz”.
- Na stałe: `Win+R`, `shell:startup` i usuń skrót `Jarvis`.

## Gdy nie działa

| Objaw | Co zrobić |
|---|---|
| Konsola miga i znika, okna nie ma | Uruchom `uv run jarvis app` w terminalu, w katalogu repo: tam zobaczysz komunikat błędu |
| Komunikat, że nie można uruchomić usługi | Uruchom `uv run jarvis serve`, które pokaże przyczynę; zajrzyj też do `jarvis.log` w folderze logów |
| Windows nie znajduje pliku ze skrótu | Sprawdź ścieżkę w skrócie; jeśli brakuje `.venv`, uruchom `uv sync` |
| Po zalogowaniu nic się nie dzieje | Sprawdź w Menedżerze zadań, czy pozycja `Jarvis` jest włączona |
