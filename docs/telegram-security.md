# Bezpieczeństwo bota Telegram

Co przechodzi przez serwery Telegrama, czego bot nie wysyła i gdzie są granice tej ochrony.

## Co przechodzi przez serwery Telegrama

Rozmowa z botem to zwykły czat w chmurze, a nie tajny czat, więc **nie jest szyfrowana
end-to-end**: Telegram ma techniczną możliwość jej odczytania
(<https://telegram.org/faq#q-so-how-do-you-encrypt-data>). Przez jego serwery przechodzą:

- Twoje wiadomości i głosówki do bota,
- odpowiedzi Jarvisa, a przy `TELEGRAM_VOICE_REPLY=true` także jako głosówki,
- pełna treść propozycji z Inboxu, decyzje z przycisków i ich wyniki,
- numer, tytuł, status i jednozdaniowy wynik zadań Fridaya,
- krótkie komunikaty o błędach,
- token bota: jest częścią adresu każdego zapytania, bo tak działa Bot API.

Rozpoznawanie i synteza mowy działają lokalnie, ale samo nagranie jest w Telegramie. Historia
zostaje na Twoim koncie, dopóki jej nie usuniesz.

## Czego bot nigdy nie wysyła

Bot nie wysyła plików z dysku, logów ani notatek z vaulta w całości; jedyny załącznik to
głosówka z odpowiedzią. Poniższe fragmenty zastępuje w tekstach napisem `[ukryto]`:

- wartości z `.env`: każdą spod nazwy z `TOKEN`, `KEY`, `SECRET`, `PASS`, `HASLO` lub `CREDENTIAL`
  (od 4 znaków) i każdą inną od 12 znaków, np. ścieżkę vaulta,
- wartości zmiennych środowiskowych o takich nazwach,
- wpisy w stylu `.env`, czyli `NAZWA=wartość` z nazwą wielkimi literami,
- hasła i tokeny podpisane nazwą: po `=` zawsze, a po dwukropku (`password: ...`), gdy wartość ma
  literę i cyfrę (od 5 znaków), samą cyfrę wśród innych znaków (od 8) albo jest jedynym słowem
  w linii (od 12 znaków),
- `Bearer ...` z cyfrą (od 8 znaków) i hasło w adresie `https://login:hasło@host`,
- tokeny botów Telegram, klucze o znanym początku (np. `sk-`, `ghp_`, `AKIA`), JWT, klucze prywatne,
- długie losowe ciągi (od 32 znaków).

Filtr działa dwa razy: na całym tekście, zanim zostanie podzielony lub skrócony, i na każdym
zapytaniu tuż przed wysłaniem (`telegram_guard.py`). Głosówka powstaje z już oczyszczonego tekstu.

## Czego filtr nie wykryje

- sekretu opisanego słowami („hasło to nazwa mojego psa”), zakodowanego albo rozbitego na części,
- prywatnych informacji, które nie wyglądają jak sekret (adres, zdrowie, plany),
- krótkiego hasła bez nazwy, którego nie ma w `.env`,
- podpisanego hasła bez cyfr, jeśli jest krótkie albo stoi w środku zdania (`hasło: kotek`),
  albo ma polskie litery,
- wpisu `NAZWA = wartość` ze spacjami wokół `=`, jeśli nazwa nie zaczyna się od `JARVIS_`,
  `TELEGRAM_` lub `FRIDAY_` ani nie wskazuje na sekret,
- dalszych słów hasła ze spacjami (`hasło = moje tajne słowa`): znika tylko pierwsze, chyba że
  całość jest w cudzysłowie,
- tego, co **sam** napiszesz do bota: to jest w Telegramie, zanim bot cokolwiek zrobi.

Nie wysyłaj więc botowi haseł. Filtr może też ukryć zwykły tekst podobny do sekretu; pełna treść
propozycji i zadań jest w vaulcie.

## Limit wiadomości

Bot wysyła najwyżej 20 wiadomości (tekstów i głosówek) na minutę. Kolejne czekają i przychodzą
w tej samej kolejności, nic nie przepada. Chroni to przed zalaniem czatu po błędzie. Zmiana
istniejącej wiadomości, potwierdzenie przycisku i „pisze…” nie wliczają się do limitu.

## Pozostałe zabezpieczenia

- Bot odpowiada tylko `TELEGRAM_ALLOWED_USER_ID` w czacie prywatnym. W logu zostaje ID obcej
  osoby, bez treści wiadomości.
- Połączenia są tylko wychodzące (long polling), żaden port nie jest otwierany.
- Token bota i treść wiadomości nie trafiają do `telegram.log`.

## Gdy token wycieknie

1. W @BotFather wyślij `/revoke` i wybierz bota. Stary token przestaje działać.
2. Wpisz nowy token do `.env` i uruchom `jarvis telegram` ponownie.

Kto przejmie Twoje konto Telegram, może rozmawiać z Jarvisem i zatwierdzać propozycje, więc warto
włączyć weryfikację dwuetapową (Ustawienia → Prywatność i bezpieczeństwo).
