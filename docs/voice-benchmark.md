# Pomiar wydajności głosu (TTS, STT i wake word)

Czas syntezy mowy (Piper) i rozpoznawania mowy (faster-whisper) dla kilku rozmiarów modelu Whisper.
Wyniki służą do wyboru `JARVIS_STT_MODEL` i `JARVIS_STT_DEVICE`.

## Jak zmierzono

- Skrypt: `uv run python scripts/voice_benchmark.py --repeats 3` (opcje: `--models`, `--device`).
  Mierzy prawdziwe moduły `jarvis.voice.tts.Tts` i `jarvis.voice.stt.Stt`.
- Sprzęt: Intel Core i5-10400F (6 rdzeni, 12 wątków), 32 GB RAM, Windows 11, Python 3.13.
- STT na GPU: NVIDIA RTX 2060 (6 GB), `float16`. STT na CPU: `int8`. To typy domyślne dla tych
  urządzeń (`JARVIS_STT_COMPUTE_TYPE` puste). Pomiar z 2026-12-30.
- **Podczas pomiarów na karcie działała gra** (zajęte 2,3–3,6 GB pamięci, obciążenie 58–97%), więc
  czasy GPU są zawyżone i mocno zależą od tego, co gra akurat robi.
- „Pierwsze wywołanie” obejmuje wczytanie modelu z dysku (modele były już pobrane). Pozostałe czasy
  to mediana z 3 powtórzeń po rozgrzaniu (wyjątek: `medium` na CPU, 1 powtórzenie).
- Nagrania do STT generuje Piper: krótkie polecenie „Utwórz zadanie testowe.” (2,1 s audio) i zdanie
  wzorcowe (5,6 s audio). RTF, WER i tekst dotyczą zdania.
- RTF (real-time factor) = czas przetwarzania / długość audio. Mniej znaczy szybciej, a wartość
  poniżej 1 oznacza szybciej niż w czasie rzeczywistym.
- WER = błędne słowa / słowa wzorca (bez interpunkcji i wielkości liter). Na jednym zdaniu to
  wskaźnik orientacyjny. Liczba „15” zamiast „piętnastej” liczy się jako błąd, choć sens jest
  zachowany, a wynik tego samego modelu różnił się między przebiegami o jedno słowo.

## TTS (Piper, `pl_PL-darkman-medium`)

Pierwsze wywołanie (z wczytaniem głosu): 0.76 s

| Tekst | Znaki | Audio [s] | Synteza [s] | RTF |
|---|---:|---:|---:|---:|
| krótki | 23 | 2.09 | 0.07 | 0.033 |
| średni | 89 | 5.56 | 0.19 | 0.034 |
| długi | 239 | 16.01 | 0.55 | 0.034 |

Zmierzony jest tylko ten głos. Pozostałe (`mc_speech` — domyślny, `gosia`) mają ten sam rozmiar
modelu (`medium`). Synteza jest około 30 razy szybsza od czasu rzeczywistego.

## STT na GPU (faster-whisper, `cuda`, `float16`)

Wzorzec: „Dzisiaj o piętnastej mam spotkanie z zespołem, przypomnij mi o nim pół godziny wcześniej.”

| Model | Pierwsze wywołanie [s] | Krótkie polecenie [s] | Zdanie [s] | RTF | WER | Rozpoznany tekst |
|---|---:|---:|---:|---:|---:|---|
| small | 2.56 | 0.39 | 0.61 | 0.106 | 21% | Dzisiaj o 15 ma spotkanie z zespołem. Przypomnij mi o nim pół godzinie wcześniej. |
| medium | 3.91 | 0.80 | 1.33 | 0.230 | 7% | Dzisiaj o 15 mam spotkanie z zespołem. Przypomnij mi o nim pół godziny wcześniej. |
| large-v3 | 8.08 | 1.30 | 2.01 | 0.354 | 7% | Dzisiaj o 15 mam spotkanie z zespołem. Przypomnij mi o nim pół godziny wcześniej. |

To najszybszy pełny przebieg. Krótkie polecenie we wszystkich przebiegach (gra działała cały czas):

| Model | Czasy w kolejnych przebiegach [s] |
|---|---|
| small | 0.64, 0.63, 1.37, 0.39 |
| medium | 1.27, 1.28, 3.57, 0.80, 0.79 |
| large-v3 | przerwany po 280 s, 5.79, 1.30, przerwany po 45 s |

- 7% WER u `medium` i `large-v3` to tylko „15” zamiast „piętnastej”, czyli zapis bez błędu w treści.
  W dwóch przebiegach `medium` pomylił jednak drobne słowo („ma”, „Przypomnijmy”).
- `large-v3` potrzebuje tyle pamięci, że obok gry nie zawsze się mieści. Karta korzysta wtedy
  z pamięci komputera i liczy wielokrotnie wolniej (to przypuszczenie, nie zmierzono zajętości).
- `int8_float16` nie został porównany: `small` dał 1,46 s w czasie dużego obciążenia karty, a przebieg
  z `medium` i `large-v3` nie zmieścił się w limicie czasu.

## STT na CPU (faster-whisper, `cpu`, `int8`)

Ten sam wzorzec.

| Model | Pierwsze wywołanie [s] | Krótkie polecenie [s] | Zdanie [s] | RTF | WER | Rozpoznany tekst |
|---|---:|---:|---:|---:|---:|---|
| tiny | 1.62 | 0.43 | 0.59 | 0.104 | 64% | Dzisiaj obieć na z tej moc podkanie zespołon, przypomnij mi o nim półkodziny wcześniej. |
| base | 1.59 | 0.83 | 0.99 | 0.174 | 21% | Dzisiaj o 15 man spotkanie zespołem, przypomnij mi o nim pół godziny wcześniej. |
| small | 4.59 | 2.54 | 2.97 | 0.520 | 14% | Dzisiaj o 15.00 mam spotkanie z zespołem. Przypomnij mi o nim pół godziny wcześniej. |
| medium | 13.11 | 6.91 | 8.30 | 1.459 | 7% | Dzisiaj o 15 mam spotkanie z zespołem. Przypomnij mi o nim pół godziny wcześniej. |

Rozmiar modeli na dysku (`models/whisper/`): tiny 75 MB, base 142 MB, small 464 MB, medium 1.5 GB,
large-v3 2.9 GB.

## Wake word (openWakeWord, „hey jarvis”) — zużycie CPU w spoczynku

| Czas nasłuchu [s] | Czas CPU [s] | Jeden wątek CPU | Cały procesor |
|---:|---:|---:|---:|
| 60.0 | 3.31 | 5.5% | 0.46% |

- Skrypt: `uv run python scripts/voice_benchmark.py --wake-seconds 60 --wake-engine openwakeword`, ten sam sprzęt co wyżej.
- Detektor (`jarvis.voice.wake.WakeWordDetector`) dostaje ciszę w tempie mikrofonu, ramka co
  80 ms. Mierzony jest czas CPU całego procesu, bez wczytania modelu. Model liczy każdą ramkę tak
  samo, niezależnie od tego, czy ktoś mówi.
- Pomiar nie obejmuje samego przechwytywania dźwięku z mikrofonu (PortAudio).
- Wniosek: nasłuch może działać stale. Analiza jest lokalna, bez połączeń sieciowych.

## Budzenie imieniem (Whisper `base`, „Jarvis”) — zużycie CPU

| Dźwięk | Czas nasłuchu [s] | Czas CPU [s] | Jeden wątek CPU | Cały procesor |
|---|---:|---:|---:|---:|
| cisza | 60.0 | 0.92 | 1.5% | 0.13% |
| ciągła mowa | 60.0 | 108.00 | 180.0% | 15.00% |

- Skrypt: `uv run python scripts/voice_benchmark.py --wake-seconds 60`, ten sam sprzęt, model na
  `cpu` (float32). Mowa to zdania z tabeli TTS odtwarzane w kółko, bez imienia.
- W ciszy działa tylko VAD. Model `base` włącza się dopiero, gdy ktoś mówi: sprawdza 3 s mowy,
  a przy dłuższej wypowiedzi kolejne fragmenty co 2 s (1 s wspólna, żeby nie zgubić imienia).
- Przy ciągłej mowie (np. włączony telewizor) nasłuch zajmuje średnio niecałe dwa wątki i nadąża za
  mikrofonem. Jeśli to za dużo, wybierz `JARVIS_WAKE_ENGINE=openwakeword`.

## Rekomendacja

Puste `JARVIS_STT_MODEL` (domyślnie) wybiera model do urządzenia:

- **GPU: `medium`.** Najlepszy model, który stabilnie mieści się w celu ok. 1,5 s dla krótkiego
  polecenia: 0,8–1,3 s mimo włączonej gry (raz 3,6 s, przy największym obciążeniu).
- `large-v3` nie dał na tym nagraniu lepszego tekstu niż `medium`, a zmieścił się w celu tylko raz
  (1,3 s). Warto go sprawdzić (`JARVIS_STT_MODEL=large-v3`), gdy karta jest wolna, a `medium` myli słowa.
- **CPU: `small`.** Krótkie polecenie zajmuje ok. 2,5 s, a sens zostaje. Tego modelu używa też `auto`
  po przejściu z GPU na CPU.
- `base` jest na CPU 3 razy szybszy (ok. 0,8 s), ale przekręca więcej słów. `tiny` jest za słaby dla
  polskiego, a `medium` na CPU (ok. 7 s) za wolny do rozmowy.
- Model podany jawnie w `JARVIS_STT_MODEL` obowiązuje na obu urządzeniach.
- **TTS: bez zmian.** Piper na CPU nie jest wąskim gardłem: synteza zajmuje ok. 3% długości
  wypowiedzi. Podział długich odpowiedzi na zdania (9.2) skróci czas do pierwszego dźwięku do
  ułamka sekundy.
