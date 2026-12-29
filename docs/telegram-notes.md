# Notatki: bot Telegram

Rozpoznanie przed budową `jarvis telegram`. Stan na 2026-12-29.

**Źródła:**

- Telegram Bot API **10.5**: <https://core.telegram.org/bots/api>,
- Bots FAQ (limity wysyłania): <https://core.telegram.org/bots/faq>,
- dokumentacja aiogram 3: <https://docs.aiogram.dev/en/latest/>,
- kod pakietu `aiogram` **3.34.0**, uruchomiony w osobnym środowisku z atrapą sesji.

„Sprawdzone” oznacza próbę na kodzie z atrapą, bez prawdziwego bota i tokenu.

## 1. Wybór biblioteki: aiogram

| Biblioteka | Licencja | Ocena |
|---|---|---|
| [`aiogram`](https://pypi.org/project/aiogram/) 3.34.0 | MIT | **Wybrana.** Asynchroniczna, zgodna z zależnościami projektu |
| [`python-telegram-bot`](https://pypi.org/project/python-telegram-bot/) 22.8 | LGPL-3.0 | Wymaga `httpx<0.29`, a projekt ma `httpx>=0.29.0`: `uv` nie znajduje rozwiązania |
| [`pyTelegramBotAPI`](https://pypi.org/project/pyTelegramBotAPI/) 4.38.1 | GPL-2.0 | Odrzucona ze względu na licencję (repo jest publiczne); nie sprawdzałem dalej |

- Starsza wersja `python-telegram-bot` (22.1, maj 2025) instaluje się z naszym `httpx`, ale zna
  tylko Bot API 9.0. Obniżanie wersji `httpx` dla jednego klienta też nie ma sensu.
- `aiogram` dodaje głównie `aiohttp`, `aiofiles` i `magic-filter`. Wymaga Pythona 3.11–3.15 i
  `pydantic<2.15` (projekt ma 2.14.4), więc przyszła aktualizacja `pydantic` może się o to oprzeć.
- Bot API i biblioteka są darmowe. Płatne są tylko masowe wysyłki
  (`allow_paid_broadcast`), których nie używamy.
- Zależność dodaje zadanie 15.2: `uv add "aiogram>=3.34,<4"`.

## 2. Long polling

- Bot sam pyta serwer metodą `getUpdates` z parametrem `timeout`; serwer trzyma połączenie, aż coś
  przyjdzie. Połączenia są tylko wychodzące, więc nie trzeba otwierać portów.
  <https://core.telegram.org/bots/api#getupdates>
- `getUpdates` nie działa, gdy bot ma ustawiony webhook. Przed startem warto wywołać
  `deleteWebhook`. <https://core.telegram.org/bots/api#deletewebhook>
- Aktualizacje czekają na serwerze najwyżej 24 godziny
  (<https://core.telegram.org/bots/api#getting-updates>). Po starcie bot dostanie więc zaległe
  wiadomości. `delete_webhook(drop_pending_updates=True)` je odrzuca; do decyzji w 15.2.
- W aiogram: `await Dispatcher().start_polling(bot)`.
  <https://docs.aiogram.dev/en/latest/dispatcher/long_polling.html>
  - Lista `allowed_updates` wynika sama z zarejestrowanych handlerów.
  - Błędy `getUpdates` są ponawiane bez końca z rosnącą przerwą.
  - Zły token: `TelegramUnauthorizedError` wychodzi ze `start_polling` już przy pierwszym
    zapytaniu (`getMe`), więc można pokazać czytelny błąd (sprawdzone).
  - Drugi proces z tym samym tokenem: `TelegramConflictError` (HTTP 409) tylko w logu i ponawianie
    bez końca (sprawdzone). Naraz może działać jeden `jarvis telegram`.
  - Na Windows obsługa sygnałów w pętli nie działa i aiogram ją pomija, więc Ctrl+C przychodzi
    jako przerwanie `asyncio.run`. Trzeba je obsłużyć w komendzie.
  - Domyślnie każda aktualizacja to osobne zadanie asyncio (`handle_as_tasks=True`). Dwie szybkie
    wiadomości poszłyby do `/chat` równolegle, więc rozmowa potrzebuje blokady (`asyncio.Lock`).
    `handle_as_tasks=False` też daje kolejność, ale przyciski czekałyby na odpowiedź modelu.

## 3. Wiadomości tekstowe

- Handler: `@dp.message(F.text)`, treść w `message.text`. Komendy: `Command("nowa")` i
  `CommandStart()`, rejestrowane **przed** ogólnym handlerem tekstu, bo wygrywa pierwszy pasujący.
  <https://docs.aiogram.dev/en/latest/dispatcher/filters/command.html>
- Nazwa komendy może mieć do 32 znaków: małe litery łacińskie, cyfry i podkreślenia. `/pomoc`,
  `/nowa` i `/inbox` pasują. <https://core.telegram.org/bots/api#botcommand>
- Odpowiedź: `message.answer(text)`. Bez `parse_mode` tekst idzie dosłownie. To najbezpieczniejsze,
  bo Markdown z modelu z niedomkniętym znacznikiem dałby błąd 400.
- „Pisze…”: `sendChatAction` z `typing` działa najwyżej 5 s, więc trzeba go powtarzać. Robi to
  `async with ChatActionSender.typing(bot=bot, chat_id=chat_id):`.
  <https://core.telegram.org/bots/api#sendchataction>,
  <https://docs.aiogram.dev/en/latest/utils/chat_action.html>

## 4. Głosówki

- Handler: `@dp.message(F.voice)`. `message.voice` ma `file_id`, `duration` oraz opcjonalne
  `mime_type` i `file_size`. <https://core.telegram.org/bots/api#voice>
- Pobranie: `await bot.download(message.voice)` zwraca `BytesIO`, bez pliku na dysku. Limit
  pobierania to **20 MB**; `duration` i `file_size` warto sprawdzić przed pobraniem.
  <https://core.telegram.org/bots/api#getfile>,
  <https://docs.aiogram.dev/en/latest/api/download_file.html>
- Dekodowanie: wystarczy **PyAV** (`av`), które jest już w projekcie przez `faster-whisper`.
  Sprawdzone: OGG/Opus zapisany i odczytany w pamięci, `av.AudioResampler` daje mono 16 kHz `int16`.
  Osobny program ffmpeg nie jest potrzebny. <https://pyav.basswood-io.com/docs/stable/>
- **Uwaga:** `faster_whisper.audio.decode_audio` nie działa z zainstalowaną parą wersji
  (`faster-whisper` 1.2.1 i `av` 19.1.0): `open() got an unexpected keyword argument
  'metadata_errors'`. Trzeba dekodować bezpośrednio przez PyAV i podać do STT tablicę. Skoro kod
  zacznie importować `av`, 15.4 powinno dopisać je do zależności w `pyproject.toml`.
- Wysyłka: `sendVoice` przyjmuje OGG z Opusem, MP3 lub M4A, do 50 MB. WAV z Pipera trzeba więc
  zakodować; PyAV ma koder `libopus`. W aiogram: `BufferedInputFile(dane, filename="odpowiedz.ogg")`.
  <https://core.telegram.org/bots/api#sendvoice>

## 5. Przyciski inline

- Przycisk ma `text` i `callback_data` o długości **1–64 bajtów** (bajtów, nie znaków). Wystarczy
  akcja i ID propozycji, np. `inbox:approve:P-0001`.
  <https://core.telegram.org/bots/api#inlinekeyboardbutton>
- W aiogram format opisuje klasa `CallbackData` (`prefix="inbox"`), a klawiaturę buduje
  `InlineKeyboardBuilder`. Za długie dane dają `ValueError` jeszcze przed wysyłką (sprawdzone).
  <https://docs.aiogram.dev/en/latest/dispatcher/filters/callback_data.html>,
  <https://docs.aiogram.dev/en/latest/utils/keyboard.html>
- Kliknięcie przychodzi jako `CallbackQuery`: `@dp.callback_query(InboxAction.filter())`.
- Zawsze trzeba wywołać `query.answer()`, bo do tego czasu Telegram pokazuje pasek postępu. Tekst
  powiadomienia ma do 200 znaków. <https://core.telegram.org/bots/api#answercallbackquery>
- Wynik wpisuje się przez `query.message.edit_text(...)`; bez `reply_markup` przyciski znikają.
  `query.message` może być `None` albo `InaccessibleMessage`, więc najpierw
  `isinstance(query.message, Message)`. <https://core.telegram.org/bots/api#editmessagetext>
- Danym z przycisku nie należy ufać: stan propozycji sprawdza API, a drugie kliknięcie w już
  rozstrzygniętą propozycję musi być nieszkodliwe.

## 6. Limity

| Co | Limit | Źródło |
|---|---|---|
| Tekst wiadomości | 1–4096 znaków po przetworzeniu formatowania | [sendMessage](https://core.telegram.org/bots/api#sendmessage) |
| Podpis głosówki | 0–1024 znaków | [sendVoice](https://core.telegram.org/bots/api#sendvoice) |
| `callback_data` | 1–64 bajtów | [InlineKeyboardButton](https://core.telegram.org/bots/api#inlinekeyboardbutton) |
| Pobieranie / wysyłanie pliku | 20 MB / 50 MB | [FAQ](https://core.telegram.org/bots/faq) |
| Wiadomości w jednym czacie | ok. 1 na sekundę, krótkie serie dozwolone | [FAQ](https://core.telegram.org/bots/faq) |

- aiogram nie dzieli długich tekstów, robi to nasz kod (15.3): najpierw na granicy akapitu, potem
  linii, potem słowa, a na końcu twardo. Pustego tekstu nie wolno wysłać.
- Dokumentacja nie mówi, jak liczy „znaki”. Pozycje formatowania podaje w jednostkach UTF-16, gdzie
  większość emoji zajmuje dwie. Bezpiecznie jest liczyć tak samo: `len(text.encode("utf-16-le")) // 2`.
- Przekroczenie limitu to błąd 429 z polem `retry_after`
  (<https://core.telegram.org/bots/api#responseparameters>), w aiogram `TelegramRetryAfter`.
  Przy wysyłaniu biblioteka sama nie ponawia: trzeba odczekać `retry_after` sekund.

## 7. Tylko jeden użytkownik

- Bota może znaleźć i zaczepić każdy, Telegram nie ma listy dozwolonych osób. Filtr musi być u nas,
  po numerycznym `from.id`. Nazwa użytkownika się nie nadaje, bo jest opcjonalna.
  <https://core.telegram.org/bots/api#user>
- Jedno miejsce dla wszystkich typów aktualizacji: **zewnętrzny middleware** na `dp.update`. Działa
  przed filtrami i handlerami, więc obejmuje też przyciski i handlery dodane później.
  <https://docs.aiogram.dev/en/latest/dispatcher/middlewares.html>

```python
@dp.update.outer_middleware
async def only_owner(handler, event, data):
    user = data.get("event_from_user")
    if user is None or user.id != allowed_user_id:
        logger.warning("Zignorowano aktualizację od obcego użytkownika")
        return None
    return await handler(event, data)
```

- Sprawdzone: tekst i kliknięcie obcego nie docierają do handlerów, tekst, głosówka i kliknięcie
  właściciela docierają. Aktualizacja bez nadawcy jest odrzucana.
- Filtr nadawcy przepuszcza właściciela także w grupie, gdzie odpowiedź widzieliby inni. Bot
  powinien dodatkowo wymagać czatu prywatnego (`chat.type == "private"`), a w @BotFather można
  wyłączyć dodawanie do grup (`/setjoingroups`).
  <https://core.telegram.org/bots/features>
- W czacie prywatnym `chat.id` jest równe ID użytkownika, więc powiadomienia można wysyłać na
  `TELEGRAM_ALLOWED_USER_ID`. Bot nie może napisać pierwszy: użytkownik musi raz nacisnąć Start.
  <https://core.telegram.org/bots>

## 8. Token i logi

- Token jest częścią adresu każdego zapytania (`https://api.telegram.org/bot<token>/...`), też przy
  pobieraniu plików. <https://core.telegram.org/bots/api#making-requests>
- aiogram maskuje token w błędach sieci (funkcja `_redact`); w próbie z odmową połączenia nie było
  go ani w treści błędu, ani w śladzie. Nie zwalnia to nas z testu, że token nie trafia do
  `jarvis.log`.
- **Treść wiadomości może trafić do logów biblioteki:** `ClientDecodeError` dołącza całą surową
  odpowiedź serwera, a `aiogram.dispatcher` loguje błędy `getUpdates` z treścią. Loggery `aiogram.*`
  nie są częścią loggera `jarvis`, więc do `jarvis.log` nie trafią, ale ostrzeżenia pokażą się na
  konsoli. Przy podłączaniu ich do pliku należy zapisywać tylko typ błędu.

## 9. Testy bez Telegrama

- Atrapa: klasa dziedzicząca po `aiogram.client.session.base.BaseSession` z własnym
  `make_request`, podana jako `Bot(token, session=...)`. Zapisuje wywołane metody i zwraca
  przygotowane odpowiedzi.
- Aktualizację podaje się przez `await dp.feed_update(bot, Update.model_validate({...}))`. Cały tor
  (middleware, filtry, handlery) działa bez sieci (sprawdzone).
- Token w testach musi mieć poprawny kształt (`123456:cokolwiek`), bo `Bot` go sprawdza.
