# Jarvis

Lokalny asystent głosowy i tekstowy po polsku, oparty na Claude Agent SDK, który prowadzi zadania w vaulcie Obsidiana i przekazuje je agentowi programistycznemu.

To projekt osobisty, a nie produkt. Kod jest publiczny, ale Jarvis jest pisany na potrzeby
jednej osoby i działa na jej własnym koncie Claude. Jeśli chcesz go uruchomić, używasz własnego
logowania i własnej subskrypcji.

## Jak to działa

```
klienci (CLI, głos, Telegram, aplikacja)
        │  HTTP, tylko 127.0.0.1, token w nagłówku
        ▼
usługa Jarvisa (FastAPI) ──► silnik rozmowy (Agent SDK + narzędzia Jarvisa)
        │                ──► vault: zadania, Inbox, raporty, pamięć
        └──► runner Fridaya (Agent SDK, katalog roboczy repo) ──► recenzent
```

- **Jarvis** rozmawia po polsku, może szukać w internecie (narzędzia wbudowane w Agent SDK)
  i prowadzi zadania jako notatki Markdown w vaulcie Obsidiana
  (`<vault>/20 Zadania/Aktywne/`, format w [`docs/task-format.md`](docs/task-format.md)).
  Rozpoznaje prośby o pracę i zleca ją agentom (dziś tylko Friday) propozycją w `<vault>/00 Inbox/`
  ([`docs/inbox-format.md`](docs/inbox-format.md)), a decyzję podejmuje użytkownik. Od razu
  tworzy zadanie tylko na wyraźne polecenie „utwórz zadanie”; sam nigdy żadnego nie uruchamia.
- **Friday** to agent programistyczny. Na komendę bierze zadanie `todo`, pracuje w swoim
  katalogu roboczym, a niezależny **recenzent** sprawdza wynik. Po zatwierdzeniu zmiany są
  commitowane, po trzech odrzuceniach zadanie dostaje status `blocked`.
- Klienci nie mają własnej logiki: wysyłają tekst do usługi i wyświetlają odpowiedź.

Głos działa w całości lokalnie: Piper (synteza), faster-whisper (rozpoznawanie mowy),
Silero VAD (koniec wypowiedzi) i budzenie na „Jarvis” (faster-whisper albo openWakeWord). Nagranie nie opuszcza komputera.
Do usługi, a z niej do modelu, trafia tylko rozpoznany tekst.

## Wymagania

- Python 3.12 lub nowszy
- [uv](https://docs.astral.sh/uv/)
- git
- [Claude Code](https://code.claude.com/docs) i konto z subskrypcją Claude (Pro lub wyższą)
- vault Obsidiana (zwykły folder poza repo)
- do trybu głosowego: mikrofon i głośnik
- opcjonalnie karta NVIDIA: przyspiesza rozpoznawanie mowy. Na Windows `uv sync` sam pobiera
  darmowe biblioteki CUDA 12 (cuBLAS i cuDNN, ok. 1,3 GB); wystarczy sterownik karty

## Instalacja

```bash
git clone <adres-repo> jarvis
cd jarvis
uv sync
```

Komendy uruchamiasz przez `uv run jarvis …` z katalogu repo.

## Logowanie subskrypcją

Jarvis nie używa klucza API ani żadnej płatnej usługi. Agent SDK uruchamia Claude Code, który
korzysta z Twojego logowania claude.ai.

1. Zaloguj się raz w terminalu: uruchom `claude` i wpisz `/login`, wybierając konto z
   subskrypcją.
2. Upewnij się, że **nie** masz ustawionej żadnej z tych zmiennych (ani w środowisku, ani w
   `.env`): `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_USE_BEDROCK`,
   `CLAUDE_CODE_USE_VERTEX`, `CLAUDE_CODE_USE_FOUNDRY`. Mają pierwszeństwo przed subskrypcją, dlatego Jarvis sprawdza je
   przy starcie i odmawia uruchomienia, gdy któraś jest ustawiona, nawet z pustą wartością.
   Jeśli w `~/.claude/settings.json` jest `apiKeyHelper` albo blok `env` zawiera
   `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` lub `CLAUDE_CODE_USE_*`, `jarvis serve` tylko
   ostrzega.

Gdy skończy się limit subskrypcji, Jarvis odpowiada komunikatem (z godziną odnowienia, gdy jest znana), a
zadanie Fridaya dostaje status `blocked` z powodem `limit`. Usługa sama wznawia tę samą sesję po
odnowieniu limitu, a gdy jego czas nie jest znany, przy następnym starcie. Zadania ruszają po jednym,
przez kolejkę. Można też nie czekać i użyć `jarvis run`. Wznowienie wymaga repozytorium bez zmian
innych niż te, które zostawił Friday; `jarvis task unblock` je odwołuje. Nie odkładaj wtedy jego zmian
przez `git stash`: praca ruszyłaby dalej bez nich. Nowe zlecenia zatwierdzaj dopiero po wznowieniu.

## Konfiguracja (`.env`)

Skopiuj wzór i uzupełnij:

```bash
cp .env.example .env
```

| Zmienna | Opis | Domyślnie |
|---|---|---|
| `JARVIS_VAULT_DIR` | ścieżka do vaulta Obsidiana (wymagana) | — |
| `JARVIS_PRIVATE_DIR` | prywatne pliki: prompty, słownik wymowy, podpowiedzi dla rozpoznawania mowy | `./private` |
| `JARVIS_LOG_DIR` | logi: `jarvis.log`, `telegram.log`, `usage.jsonl`, `events.jsonl` (wyniki zadań i skróty raportów), `report_schedule.json` (ostatnie raporty automatyczne), `conversations/` (zapis rozmów z 35 dni) | `./logs` |
| `JARVIS_HOST` | adres usługi, tylko `127.0.0.1` lub `localhost` | `127.0.0.1` |
| `JARVIS_PORT` | port usługi | `8765` |
| `JARVIS_LOCAL_TOKEN` | token API usługi (wymagany przez `serve` i klienta) | — |
| `FRIDAY_WORKDIR` | repo, w którym pracuje Friday | katalog repo Jarvisa |
| `FRIDAY_BRANCH` | gałąź, na której pracuje Friday; na innej `run` odmawia startu | `main` |
| `JARVIS_LOG_LEVEL` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` | `INFO` |
| `JARVIS_CHAT_MODEL` | model Claude do rozmowy i raportów (nie dla Fridaya): `haiku` (zalecany, szybki), `sonnet` albo `opus`; inna wartość to błąd konfiguracji | domyślny model SDK |
| `JARVIS_STT_MODEL` | model rozpoznawania mowy: `tiny`, `base`, `small`, `medium`, `large-v3`, `turbo` albo ścieżka | automatycznie: `medium` na GPU, `small` na CPU |
| `JARVIS_STT_DEVICE` | urządzenie dla rozpoznawania mowy: `auto` (karta NVIDIA, a gdy nie działa — procesor, z wpisem w logu), `cuda`, `cpu` | `auto` |
| `JARVIS_STT_COMPUTE_TYPE` | typ obliczeń rozpoznawania mowy: `float16`, `int8_float16`, `bfloat16`, `int8_bfloat16` (tylko GPU), `int8`, `int8_float32`, `int16`, `float32` | automatycznie: `float16` na GPU, `int8` na CPU |
| `JARVIS_TTS_VOICE` | głos Piper, którym mówi Jarvis; pobrane głosy pokazuje `jarvis voices` | `pl_PL-mc_speech-medium` |
| `JARVIS_VAD_SILENCE_MS` | cisza w ms, po której kończy się nagranie (`--vad`, `--wake`) | `800` |
| `JARVIS_WAKE_ENGINE` | budzenie w `voice --wake`: `whisper` (samo „Jarvis”) albo `openwakeword` („hey Jarvis”) | `whisper` |
| `JARVIS_WAKE_STT_MODEL` | lekki model, który szuka imienia (silnik `whisper`) | `base` |
| `JARVIS_WAKE_WORDS` | słowa budzące po przecinku (silnik `whisper`) | `jarvis,dżarwis,dżarvis,jarwis` |
| `JARVIS_WAKE_THRESHOLD` | próg wykrycia „hey Jarvis” (0–1, silnik `openwakeword`); wyższy = mniej fałszywych pobudek | `0.5` |
| `JARVIS_AWAKE_TIMEOUT_S` | cisza w sekundach, po której `voice --wake` zasypia i znów czeka na „Jarvis” | `60` |
| `JARVIS_VOICE_MAX_SENTENCES` | tyle zdań odpowiedzi najwyżej mówi `voice`; po dłuższej pyta „Rozwinąć?” | `2` |
| `JARVIS_EXPAND_WORDS` | odpowiedzi na „Rozwinąć?”, po których `voice` czyta resztę (po przecinku) | `tak,rozwiń,dalej` |
| `JARVIS_SLEEP_WORDS` | słowa po przecinku, które kończą rozmowę i usypiają `voice --wake` | `kończymy` |
| `JARVIS_SESSION_IDLE_MIN` | przerwa w minutach, po której `chat` (w pętli), `voice` i `telegram` zaczynają nową rozmowę | `30` |
| `JARVIS_DAILY_REPORT_TIME` | godzina automatycznego raportu dziennego (`GG:MM`) | `21:00` |
| `TELEGRAM_BOT_TOKEN` | token bota od @BotFather (dla `jarvis telegram`) | — |
| `TELEGRAM_ALLOWED_USER_ID` | Twoje numeryczne ID w Telegramie; bot odpowiada tylko tej osobie | — |
| `TELEGRAM_VOICE_REPLY` | `true`: na głosówkę bot odpowiada tekstem i głosówką; `false`: samym tekstem | `false` |

Ścieżki względne są liczone od katalogu repo. Zmienne środowiska mają pierwszeństwo przed
`.env`. Token możesz wygenerować tak:

```bash
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Plik `.env` jest prywatny i jest w `.gitignore`. Nie commituj go.

Prompty agentów są opcjonalne: `private/prompts/jarvis.md`, `private/prompts/friday.md`,
`private/prompts/reviewer.md`. Jeśli pliku brak, kod używa krótkiego promptu domyślnego.

## Komendy

Najpierw uruchom usługę (w osobnym terminalu, działa do Ctrl+C):

```bash
uv run jarvis serve
```

Pozostałe komendy łączą się z usługą przez HTTP:

```bash
uv run jarvis chat "Utwórz zadanie: dodać testy do modułu X"  # jedna wiadomość
uv run jarvis chat                                            # rozmowa do pustej linii lub „koniec”
uv run jarvis chat --session <id> "A co z terminem?"          # kontynuacja rozmowy
uv run jarvis task list                                       # wszystkie zadania
uv run jarvis task list --status todo                         # zadania o danym statusie
uv run jarvis task show T-0001                                # pełne zadanie z sekcjami
uv run jarvis task unblock T-0001                             # odblokuj zadanie (blocked → todo)
uv run jarvis run T-0001                                      # przekaż zadanie Fridayowi
uv run jarvis usage                                           # licznik wywołań modelu
uv run jarvis report daily                                    # raport dzienny za dziś
uv run jarvis report daily --date 2026-12-28                  # raport za wybrany dzień
uv run jarvis report monthly                                  # raport za poprzedni miesiąc
uv run jarvis report monthly --month 2026-12                  # raport za wybrany miesiąc
```

Każda komenda ma opis w `--help`, np. `uv run jarvis task --help`.

`jarvis run` startuje tylko wtedy, gdy repo Fridaya nie ma niezacommitowanych zmian i jest na
gałęzi `FRIDAY_BRANCH`. Praca trwa w tle w usłudze, a komenda czeka na wynik; Ctrl+C kończy tylko
czekanie. Naraz działa jedno zadanie, następne czekają w kolejce. Repo jest sprawdzane jeszcze raz,
gdy przyjdzie ich kolej, więc po zadaniu `blocked`, które zostawiło zmiany, dostaną odmowę i zostaną
`todo`. Kolejka znika po zatrzymaniu usługi. Wznowienie po limicie dopuszcza
niezacommitowane zmiany, bo to przerwana praca Fridaya. Jeśli w trakcie zadania zmieni się
`.gitignore`, zadanie dostaje status `blocked` i nie ma commita.

Zadanie `blocked` ma powód w sekcji „Log wykonania” (`jarvis task show`). `jarvis task unblock`
zmienia je na `todo`, a następne `jarvis run` zaczyna od nowa. Najpierw zacommituj albo odłóż
zmiany, które Friday zostawił w repo. Po limicie subskrypcji nie używaj `unblock`: samo
`jarvis run` wznawia przerwaną sesję. Zatrzymanie usługi w trakcie zadania też daje `blocked`.

Statusy zadań: `todo` → `in_progress` → `review` → `done`, a w razie problemu `blocked`
(szczegóły w [`docs/task-format.md`](docs/task-format.md)).

## Aplikacja desktopowa

```bash
uv run jarvis app
```

Otwiera okno i bierze token z `.env`. Wymaga Windows i
[WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/), który Windows 11 ma
zwykle od razu.

| Zakładka | Co w niej zrobisz |
|---|---|
| Rozmowa | piszesz z Jarvisem; „Nowa rozmowa” czyści widok i zaczyna od zera |
| Zadania | przeglądasz zadania z logiem, uruchamiasz `todo` (po potwierdzeniu) i odblokowujesz `blocked` |
| Inbox | zatwierdzasz lub odrzucasz propozycje, przeglądasz archiwum decyzji |
| Status | widzisz pracę Fridaya, kolejkę i liczbę wywołań modelu z dziś i z 7 dni |
| Raporty | czytasz raporty dzienne i miesięczne |

Zadania, Inbox, Status i Raporty nie odświeżają się same: użyj przycisku „Odśwież”. Historia
rozmowy jest tylko w oknie i znika po zakończeniu aplikacji.

Zamknięcie okna chowa je do zasobnika (ikona obok zegara, czasem pod strzałką „Pokaż ukryte
ikony”), a aplikacja działa dalej. Kliknięcie ikony otwiera okno, a prawy przycisk myszy menu:
Otwórz, Nowa rozmowa, Status, Zakończ. Aplikację kończy dopiero „Zakończ” albo Ctrl+C.

Jeśli usługa już działa, aplikacja z niej korzysta i zostawia ją po zakończeniu. Jeśli nie,
uruchamia ją sama i zatrzymuje, gdy kończy pracę. Wtedy tracą ją też inni klienci (np. bot
Telegram), a zadanie, nad którym pracuje Friday, dostaje status `blocked`.

Ta sama strona działa w przeglądarce pod `http://127.0.0.1:8765/app` (port z `JARVIS_PORT`), gdy
działa `jarvis serve`. Token wpisujesz wtedy ręcznie po każdym odświeżeniu strony.

Jak uruchamiać aplikację razem z Windows:
[`docs/desktop-autostart.md`](docs/desktop-autostart.md).

## Zlecanie pracy

Powiedz lub napisz, co ma być zrobione, bez słów „zadanie” czy „zaproponuj”, np. „Przydałaby się w
projekcie funkcja, która liczy słowa w tekście”. Jarvis wybiera agenta (dziś tylko `friday`), sam
pisze tytuł, cel i kryteria i zapisuje jedno zlecenie w Inboxie. Jedno kliknięcie ✅ w aplikacji
albo w Telegramie tworzy zadanie i od razu je uruchamia. Bez tego kliknięcia nic nie rusza, także
gdy prosisz głosem.

Gdy prośba jest niejasna, Jarvis może zadać jedno pytanie. Drobne rzeczy (wyszukiwanie, notatka do
pamięci, zwykła odpowiedź) robi od razu. O tym, co jest zleceniem, decyduje model według promptu.
Jeśli masz własny `private/prompts/jarvis.md`, dopisz w nim te zasady.

## Inbox

Jarvis nie tworzy ani nie uruchamia zadań z własnej inicjatywy, tylko zapisuje propozycję w
`<vault>/00 Inbox/P-NNNN.md`. Decyzję podejmujesz przyciskiem w aplikacji
(`jarvis app`, zakładka „Inbox”) albo w Telegramie (`jarvis telegram`).

| Propozycja | Po zatwierdzeniu |
|---|---|
| zlecenie (`delegate`) | powstaje zadanie i od razu rusza albo czeka w kolejce, na tych samych warunkach co `jarvis run` |
| nowe zadanie (`task`) | powstaje zadanie `todo` |
| uruchomienie zadania (`run`) | Friday zaczyna pracę albo zadanie czeka w kolejce, na tych samych warunkach co `jarvis run` |
| inna sprawa (`other`) | zapisywana jest tylko decyzja |

Decyzja jest ostateczna, a plik trafia do `00 Inbox/Archiwum/`. Jeśli zatwierdzenia nie da się wykonać
(np. repo Fridaya ma niezacommitowane zmiany), propozycja dalej czeka. Format pliku:
[`docs/inbox-format.md`](docs/inbox-format.md).

## Raporty

Usługa sama robi raport dzienny o `JARVIS_DAILY_REPORT_TIME` i miesięczny pierwszego dnia miesiąca
(za poprzedni). Raport dzienny zastępuje wtedy ten zrobiony wcześniej ręcznie. Jeśli usługa była
wyłączona, po starcie nadrabia tylko ostatni zaległy raport, a starsze zrobisz komendą z `--date`.
Po błędzie modelu próbuje ponownie co 30 minut.

Raport dzienny obejmuje rozmowy od końca poprzedniego raportu, więc te po godzinie raportu
i z dni bez raportu trafiają do następnego. Okres jest zapisany w polach `od` i `do` na początku
pliku; nie zmieniaj ich, bo od `do` zaczyna się następny raport. Pierwszy raport obejmuje bieżący
dzień. Liczby w sekcji „Agenci” dotyczą zawsze samego dnia z nazwy pliku.

`jarvis report daily` zapisuje w vaulcie `30 Raporty/Dzienne/YYYY-MM-DD.md`: streszczenie rozmów
(pisze je model z `JARVIS_CHAT_MODEL`) oraz liczbę zadań zrobionych, zablokowanych i wywołań modelu.
Okres bez rozmów daje same liczby, bez wywołania modelu. Ponowna komenda zastępuje raport z tego
dnia, także Twoje poprawki w pliku. Tokeny, klucze i wpisy w stylu `.env` są zastępowane tekstem
`[ukryto]`.

`jarvis report monthly` zapisuje `30 Raporty/Miesięczne/YYYY-MM.md` z sekcjami Decyzje, Ustalenia,
Preferencje i Otwarte sprawy, najwyżej 600 słów. Źródłem są streszczenia rozmów z raportów
dziennych. Pole `dni` na początku pliku mówi, które dni i w jakiej wersji są ujęte; nie zmieniaj
go. Ponowna komenda zastępuje raport.

**Stare raporty dzienne są usuwane bez pytania.** Po każdym raporcie dziennym w `Dzienne/` zostaje
30 najnowszych. Najpierw powstaje raport miesięczny, który je ujmuje; jeśli się nie uda, nic
z tego miesiąca nie znika. Usuwane są tylko pliki o nazwie `YYYY-MM-DD.md`. Twoje dopiski w sekcji
„Rozmowy” trafiają do źródeł raportu miesięcznego, a raport z dopiskami w innym miejscu nie jest
usuwany (wpis w `jarvis.log`). Raporty miesięczne zostają na zawsze.

## Pamięć, profil i preferencje

Jarvis pamięta ustalenia między rozmowami w zwykłych notatkach w vaulcie. Możesz je czytać i
poprawiać w Obsidianie.

| Miejsce w vaulcie | Co zawiera | Kto zapisuje |
|---|---|---|
| `10 Profil/` | informacje o Tobie; `Preferencje.md` to Twoje preferencje | tylko Ty |
| `50 Agenci/Jarvis/pamiec.md` | datowane notatki, po jednej w linii | Jarvis dopisuje |
| `40 Decyzje/` | decyzje z rozmów, każda w osobnym pliku `RRRR-MM-DD <tytuł>.md` | Jarvis tworzy, istniejących nie zmienia |
| `50 Agenci/Jarvis/preferencje.md` | jak Jarvis ma się zachowywać, np. długość odpowiedzi | Jarvis na Twoją prośbę |

- **Pamięć.** „Zapamiętaj, że…” dopisuje notatkę. Jarvis zapisuje też trwałe informacje, które
  podajesz o sobie, i mówi o tym. Usunąć lub poprawić wpis możesz tylko ręcznie.
- **Wyszukiwanie.** Pytany o wcześniejsze ustalenia Jarvis przeszukuje `50 Agenci/Jarvis/`,
  `40 Decyzje/`, `30 Raporty/Miesięczne/` i `10 Profil/`, bez wywołania modelu. Porównuje początki
  słów, więc niektórych odmienionych form nie znajdzie.
- **Decyzje.** Powstają, gdy podejmujesz decyzję w rozmowie. Wymagany jest szablon
  `90 Szablony/decyzja.md` z sekcjami `## Polecenie`, `## Decyzja` i `## Uzasadnienie`; bez niego nie
  zapisze się ani decyzja, ani zmiana preferencji.
- **Profil.** `Preferencje.md` poniżej 2 KB trafia do każdej rozmowy. Resztę profilu Jarvis czyta w
  razie potrzeby, najwyżej 20 000 znaków.
- **Preferencje Jarvisa.** „Od teraz odpowiadaj krócej” dodaje, zmienia lub usuwa jedną preferencję i
  zapisuje decyzję. Zmiana działa od następnej wiadomości.

Jeśli edytujesz `preferencje.md` ręcznie:

- Jedna preferencja to jedna linia. Z wpisu wieloliniowego rozmowa zmieni lub usunie tylko jedną.
- Plik musi mieć mniej niż 2 KB. Większy jest w całości pomijany (wpis w `jarvis.log`) i trzeba go
  skrócić ręcznie.
- Bardzo długą linię (ok. 1000 znaków) albo tekst podobny do hasła usuniesz tylko ręcznie.

Tekstu, który wygląda na hasło lub klucz, Jarvis nie zapisuje, ale hasła podanego zwykłym zdaniem może
nie rozpoznać. O tym, kiedy coś zapisać, decyduje model według zasad z promptu. Jeśli masz własny
`private/prompts/jarvis.md`, dopisz w nim te zasady, bo zastępuje on prompt domyślny. Przeczytane
notatki trafiają do modelu, a w odpowiedzi także do Telegrama, jeśli tam rozmawiasz.

## Głos

Najpierw pobierz polskie głosy Piper (raz, trzy głosy po ok. 60 MB):

```bash
uv run python scripts/download_models.py
```

Model rozpoznawania mowy pobiera się sam przy pierwszym użyciu (na karcie NVIDIA
`medium`, ok. 1,5 GB; na procesorze `small`, ok. 460 MB). Wszystko trafia do `models/`.

Samo mówienie działa bez usługi:

```bash
uv run jarvis say "Dzień dobry"                               # wypowiedz tekst
uv run jarvis say "Dzień dobry" --output powitanie.wav        # zapisz do pliku WAV
uv run jarvis say "Dzień dobry" --voice pl_PL-gosia-medium    # innym głosem
uv run jarvis voices                                          # wypisz głosy i odtwórz każdy
```

Wybrany głos wpisz do `.env` jako `JARVIS_TTS_VOICE`. Działa w `say`, `voice` i głosówkach
Telegrama po ponownym uruchomieniu programu.

Rozmowa głosowa wymaga działającej usługi (`jarvis serve`) i mikrofonu:

```bash
uv run jarvis voice                                           # push-to-talk
uv run jarvis voice --vad                                     # nagranie kończy się samo po ciszy
uv run jarvis voice --wake                                    # bez klawiatury
```

| Tryb | Początek nagrania | Koniec nagrania | Wyjście |
|---|---|---|---|
| `voice` | Enter | Enter | „koniec” + Enter albo Ctrl+C |
| `voice --vad` | Enter | cisza po wypowiedzi | „koniec” + Enter albo Ctrl+C |
| `voice --wake` | „Jarvis”, a w trakcie rozmowy sama mowa | cisza po wypowiedzi | Ctrl+C |

W trybie `--wake` powiedz pytanie od razu z imieniem („Jarvis, jaka jutro pogoda?”) albo samo
„Jarvis” i po krótkim sygnale mów dalej. Imienia szuka w mowie lekki model lokalny. Potem rozmowa
trwa bez wake worda: po każdej odpowiedzi Jarvis od razu słucha dalej. Gdy mówi,
przerwiesz mu, mówiąc „Jarvis”, albo spacją w terminalu (tylko Windows): milknie, daje sygnał i
słucha nowej wypowiedzi. Nowe polecenie powiedz po sygnale. Gdy zdanie Jarvisa samo zawiera jego
imię, głos go nie przerwie, żeby nie reagował na własne echo; spacja działa zawsze.

Jarvis zasypia (niższy sygnał) i znów czeka na „Jarvis”, gdy przez `JARVIS_AWAKE_TIMEOUT_S`
sekund nic nie powiesz albo gdy powiesz „kończymy” lub „Jarvis, kończymy”
(`JARVIS_SLEEP_WORDS`); wtedy odpowiada „Dobrze”. Po ponownym wybudzeniu
rozmowa trwa dalej, chyba że minęła przerwa z `JARVIS_SESSION_IDLE_MIN`. Dźwięki krótsze niż
0,25 s są pomijane, więc bardzo krótkie słowo (np. samo „nie”) może zostać zignorowane. Niezależnie
od długości działają „kończymy” oraz „tak”, „rozwiń” i „dalej” zaraz po pytaniu „Rozwinąć?”.

Po chwilowym błędzie usługi Jarvis mówi „Nie udało się, spróbuj jeszcze raz” i słucha dalej;
trzy takie błędy z rzędu kończą tryb.

Z długiej odpowiedzi słychać tylko pierwsze zdania (`JARVIS_VOICE_MAX_SENTENCES`) i pytanie
„Rozwinąć?”. Powiedz „tak”, „rozwiń” albo „dalej” (`JARVIS_EXPAND_WORDS`), a Jarvis przeczyta
resztę bez wywołania modelu. Każda inna wypowiedź to zwykłe pytanie, a reszta przepada.

Markdown z odpowiedzi (pogrubienia, listy, linki) nie jest czytany, a bloki kodu i tabele są
pomijane. Pełny tekst widać na ekranie.

Angielskie nazwy możesz zapisać tak, jak mają brzmieć, w pliku `private/pronunciation.txt`
(opcjonalny, w katalogu z `JARVIS_PRIVATE_DIR`):

```
# komentarz
GitHub = githab
Claude = klod
```

Podmieniane są całe słowa, bez względu na wielkość liter i tylko w mowie. Odmiana („GitHuba”)
wymaga osobnego wpisu. Zmiana pliku działa po ponownym uruchomieniu `jarvis voice`.

Nazwy, które Jarvis źle rozpoznaje, dopisz do pliku `private/stt-hints.txt` (opcjonalny, w tym
samym katalogu), po jednej w linii:

```
# komentarz
GitHub
Obsidian
```

To podpowiedź dla modelu mowy w `jarvis voice` i w głosówkach Telegrama, a nie gwarancja. Trzymaj
listę krótką (do kilkudziesięciu słów), bo model czyta tylko jej początek. Lekki model, który
szuka imienia, jej nie dostaje. Zmiana działa po ponownym uruchomieniu programu.

Dobór modelu i czasy działania: [`docs/voice-benchmark.md`](docs/voice-benchmark.md).
Sprawdzenie na własnym sprzęcie i rozwiązywanie problemów:
[`docs/voice-manual-test.md`](docs/voice-manual-test.md).

## Telegram

Bot to osobny proces. Łączy się z Telegramem tylko wychodząco (long polling), bez otwierania
portów. Wymaga `TELEGRAM_BOT_TOKEN` i `TELEGRAM_ALLOWED_USER_ID` w `.env`. Jak utworzyć bota,
odczytać swoje ID i sprawdzić całość: [`docs/telegram-manual-test.md`](docs/telegram-manual-test.md).

```bash
uv run jarvis telegram                                        # działa do Ctrl+C
```

Zwykła wiadomość trafia do Jarvisa, więc potrzebna jest też działająca usługa (`jarvis serve`).
Rozmowa trwa do przerwy z `JARVIS_SESSION_IDLE_MIN` albo do komendy `/nowa`. Długie odpowiedzi
przychodzą w kilku wiadomościach. Pozostałe komendy to `/start`, `/pomoc` i `/inbox`.

Nową propozycję z Inboxu bot wysyła sam, zwykle w ciągu kilkunastu sekund, z przyciskami
✅ Zatwierdź i ❌ Odrzuć. Po kliknięciu dopisuje do wiadomości wynik. Zatwierdzone uruchomienie
trwa w tle albo czeka w kolejce. `/inbox` pokazuje wszystkie oczekujące propozycje, a po
ponownym starcie bot wysyła je jeszcze raz.

Gdy Friday skończy zadanie, bot wysyła status (`done` albo `blocked`), tytuł i wynik w jednym
zdaniu. Pisze też, gdy zadanie z kolejki nie mogło ruszyć albo przerwało je zatrzymanie usługi.
Po automatycznym raporcie dziennym przychodzi jego skrót: do pięciu pierwszych punktów i liczby.
Powiadomienia z czasu, gdy bot był wyłączony, przychodzą po jego starcie. Przy pierwszym uruchomieniu bot
pomija wcześniejsze wyniki.

Głosówkę (do 10 minut) bot rozpoznaje lokalnie modelem z `JARVIS_STT_MODEL` i odpowiada tekstem,
a z `TELEGRAM_VOICE_REPLY=true` także głosówką. Pierwsza głosówka po starcie trwa dłużej, bo
wczytuje się model.

Bot odpowiada wyłącznie właścicielowi w czacie prywatnym. Innych ignoruje, a w
`telegram.log` zostaje ich ID bez treści wiadomości. Uruchamiaj tylko jednego bota naraz: drugi
proces z tym samym tokenem powoduje błędy `TelegramConflictError` w logu.

Tokeny, klucze i wpisy w stylu `.env` bot zastępuje tekstem `[ukryto]`. Wysyła najwyżej 20
wiadomości na minutę, a kolejne czekają. Rozmowy przechodzą przez serwery Telegrama; szczegóły:
[`docs/telegram-security.md`](docs/telegram-security.md).

## Bezpieczeństwo

- Usługa nasłuchuje tylko na `127.0.0.1` i wymaga tokenu w nagłówku `X-Jarvis-Token`.
  Bez tokenu dostępne są tylko `/health`, pliki strony `/app` i opis API (`/docs`, `/redoc`,
  `/openapi.json`); nie ma w nich sekretów ani danych.
- Jarvis ma dostęp tylko do internetu (wyszukiwanie i czytanie stron) oraz własnych narzędzi do
  zadań, propozycji, profilu, pamięci, decyzji i preferencji. Profilu nie może zmienić.
- Friday edytuje pliki tylko w swoim katalogu roboczym (Edit i Write poza nim są odrzucane) oraz
  uruchamia testy i `ruff`. Nie może robić `git push`, przepisywać historii ani zmieniać gałęzi.
  Commit robi kod Jarvisa dopiero po zatwierdzeniu przez recenzenta.
- Recenzent ma dostęp tylko do odczytu (plus testy i `ruff`).

## Testy

```bash
uv run pytest
uv run ruff check .
uv run pytest --cov
```

Ostatnia komenda mierzy pokrycie kodu (gałęzie też) i kończy się błędem, gdy spadnie poniżej 80%.

Testy z markerem `live` (wywołują model) i `slow` (ciężkie modele lokalne) są domyślnie
pomijane. Uruchomisz je jawnie, np. `uv run pytest -m live`.

## Dokumentacja

- [`docs/task-format.md`](docs/task-format.md): format notatki zadania i przejścia statusów
- [`docs/inbox-format.md`](docs/inbox-format.md): format propozycji i skutki zatwierdzenia
- [`docs/agent-sdk-notes.md`](docs/agent-sdk-notes.md): notatki o Claude Agent SDK
- [`docs/voice-benchmark.md`](docs/voice-benchmark.md): pomiary głosu i rekomendowany model
- [`docs/voice-manual-test.md`](docs/voice-manual-test.md): test ręczny trybu głosowego
- [`docs/live-test-2-5.md`](docs/live-test-2-5.md): test na żywo rozmowy, wymowy i `jarvis run`
- [`docs/live-test-5-5.md`](docs/live-test-5-5.md): test na żywo budzenia imieniem, przerywania, głosów i zlecania pracy
- [`docs/telegram-notes.md`](docs/telegram-notes.md): notatki o Telegram Bot API i bibliotece bota
- [`docs/telegram-manual-test.md`](docs/telegram-manual-test.md): test ręczny bota, Inboxu i raportów
- [`docs/telegram-security.md`](docs/telegram-security.md): co widzi Telegram i czego bot nie wysyła
- [`docs/desktop-notes.md`](docs/desktop-notes.md): notatki o oknie, ikonie i tokenie aplikacji desktopowej
- [`docs/desktop-manual-test.md`](docs/desktop-manual-test.md): test ręczny aplikacji desktopowej
- [`docs/desktop-autostart.md`](docs/desktop-autostart.md): dodanie aplikacji do autostartu Windows
- [`docs/tech-debt.md`](docs/tech-debt.md): znane ograniczenia
