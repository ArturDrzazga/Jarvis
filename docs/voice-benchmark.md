# Pomiar wydajności głosu (TTS, STT i wake word)

Czas syntezy mowy (Piper) i rozpoznawania mowy (faster-whisper) dla kilku rozmiarów modelu Whisper.
Wyniki służą do wyboru `JARVIS_STT_MODEL` i `JARVIS_STT_DEVICE`.

## Jak zmierzono

- Skrypt: `uv run python scripts/voice_benchmark.py --repeats 3` (opcje: `--models`, `--device`).
  Mierzy prawdziwe moduły `jarvis.voice.tts.Tts` i `jarvis.voice.stt.Stt`.
- Sprzęt: Intel Core i5-10400F (6 rdzeni, 12 wątków), 32 GB RAM, Windows 11, Python 3.13.
- STT na `cpu`, `compute_type` domyślny, czyli float32 (modele float16 ctranslate2 konwertuje
  przy wczytaniu). `cuda` nie działa: karta RTX 2060 jest, ale brak bibliotek CUDA
  (`cublas64_12.dll`), więc GPU nie zmierzono.
- „Pierwsze wywołanie” obejmuje wczytanie modelu z dysku (modele były już pobrane). Pozostałe czasy
  to mediana z 3 powtórzeń po rozgrzaniu.
- Nagranie do STT generuje Piper z tekstu wzorcowego (5,6 s audio).
- RTF (real-time factor) = czas przetwarzania / długość audio. Mniej znaczy szybciej, a wartość
  poniżej 1 oznacza szybciej niż w czasie rzeczywistym.
- WER = błędne słowa / słowa wzorca (bez interpunkcji i wielkości liter). Na jednym zdaniu to
  wskaźnik orientacyjny. Liczba „15” zamiast „piętnastej” liczy się jako błąd, choć sens jest
  zachowany, a wynik tiny/base/small różnił się między przebiegami o jedno słowo.

## TTS (Piper, `pl_PL-darkman-medium`)

Pierwsze wywołanie (z wczytaniem głosu): 0.76 s

| Tekst | Znaki | Audio [s] | Synteza [s] | RTF |
|---|---:|---:|---:|---:|
| krótki | 23 | 2.09 | 0.07 | 0.033 |
| średni | 89 | 5.56 | 0.19 | 0.034 |
| długi | 239 | 16.01 | 0.55 | 0.034 |

Plan przewiduje tylko jeden polski głos (7.1), więc TTS ma jeden rozmiar modelu. Synteza jest
około 30 razy szybsza od czasu rzeczywistego.

## STT (faster-whisper, `cpu`)

Wzorzec: „Dzisiaj o piętnastej mam spotkanie z zespołem, przypomnij mi o nim pół godziny wcześniej.”

| Model | Pierwsze wywołanie [s] | Rozpoznanie [s] | RTF | WER | Rozpoznany tekst |
|---|---:|---:|---:|---:|---|
| tiny | 1.41 | 0.56 | 0.100 | 43% | Dzisiaj opiętnastej mas podkanie zespołą, przypomnij mi o nim pół godziny wcześniej. |
| base | 1.65 | 1.02 | 0.181 | 14% | Dzisiaj o piętnastej mam spotkanie zespołon, przypomnij mi o nim pół godziny wcześniej. |
| small | 4.59 | 3.15 | 0.562 | 21% | Dzisiaj o 15 ma spotkanie zespołem. Przypomnij mi o nim pół godziny wcześniej. |
| medium | 12.90 | 9.48 | 1.691 | 7% | Dzisiaj o 15 mam spotkanie z zespołem. Przypomnij mi o nim pół godziny wcześniej. |

Rozmiar modeli na dysku (`models/whisper/`): tiny 75 MB, base 142 MB, small 464 MB, medium 1.5 GB.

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

- **STT: `JARVIS_STT_MODEL=small`, `JARVIS_STT_DEVICE=cpu`** (obecne wartości domyślne). Polecenie
  trwające ok. 5 s jest rozpoznane w ok. 3 s, a wszystkie słowa treści są poprawne. Błędy dotyczą
  drobnych słów („ma” zamiast „mam”, brak „z”) i liczby zapisanej cyframi, a sens zostaje.
- `base` jest 3 razy szybszy (ok. 1 s), ale przekręca słowa treści („zespołon”, w pierwszym
  przebiegu „podkanie”). Wybierz go tylko wtedy, gdy opóźnienie `small` okaże się za duże w trybie
  głosowym (9.x).
- `tiny` jest za słaby dla polskiego. `medium` rozpoznaje najlepiej, ale na CPU działa wolniej od
  czasu rzeczywistego (ok. 9,5 s na 5,6 s mowy), więc nie nadaje się do rozmowy.
- `medium` na GPU (`JARVIS_STT_DEVICE=cuda`) może być dobrym wyborem, ale wymaga zainstalowania
  darmowych bibliotek CUDA 12 (cuBLAS, cuDNN 9). Nie zmierzono tego, bo plan tego nie wymaga.
- **TTS: bez zmian.** Piper na CPU nie jest wąskim gardłem: synteza zajmuje ok. 3% długości
  wypowiedzi. Podział długich odpowiedzi na zdania (9.2) skróci czas do pierwszego dźwięku do
  ułamka sekundy.
