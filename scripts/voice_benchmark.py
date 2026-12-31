"""Pomiar wydajności głosu: czas TTS (Piper) i STT (faster-whisper) dla kilku modeli.

Uruchomienie: `uv run python scripts/voice_benchmark.py [--models tiny base small medium]
[--device cpu] [--compute-type int8] [--repeats 3]`. Wynik (tabele Markdown)
trafia na standardowe wyjście.
Z `--wake-seconds 60` mierzy tylko zużycie CPU przez nasłuch wake word (bez mikrofonu): silnik
`--wake-engine whisper` (domyślny, na ciszy i przy ciągłej mowie) albo `openwakeword` (na ciszy).
Pomiary uruchamiaj po kolei, bez innych programów obciążających kartę lub procesor.
Modele Whisper są pobierane przy pierwszym użyciu, więc miarodajny jest drugi przebieg.
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from jarvis.voice.tts import SAMPLE_WIDTH, Audio

Clock = Callable[[], float]

TTS_TEXTS = {
    "krótki": "Utwórz zadanie testowe.",
    "średni": "Dzisiaj o piętnastej mam spotkanie z zespołem, przypomnij mi o nim pół godziny "
    "wcześniej.",
    "długi": "Sprawdziłem prognozę pogody na jutro. Rano będzie pochmurno i chłodno, około pięciu "
    "stopni, a po południu może padać deszcz. Wieczorem wiatr osłabnie i niebo się przejaśni, "
    "więc jeśli planujesz spacer, najlepiej wybierz się po osiemnastej.",
}
STT_TEXT = TTS_TEXTS["średni"]
SHORT_COMMAND = TTS_TEXTS["krótki"]
DEFAULT_MODELS = ("tiny", "base", "small", "medium")
WAKE_BLOCK_S = 0.08  # ramka openWakeWord
WAKE_SAMPLE_RATE = 16000


class TtsLike(Protocol):
    """To, czego pomiar używa z `jarvis.voice.tts.Tts`."""

    def synthesize(self, text: str) -> Audio: ...


class SttLike(Protocol):
    """To, czego pomiar używa z `jarvis.voice.stt.Stt`."""

    def transcribe(self, audio: Audio) -> str: ...


class WakeLike(Protocol):
    """To, czego pomiar używa z `jarvis.voice.wake.WakeWordDetector`."""

    def feed(self, pcm: bytes) -> bool: ...


SttFactory = Callable[[str, str], SttLike]


@dataclass(frozen=True)
class TtsResult:
    """Wynik syntezy jednego tekstu."""

    label: str
    chars: int
    audio_s: float
    synth_s: float

    @property
    def rtf(self) -> float:
        """Real-time factor: czas syntezy / długość audio (mniej = szybciej)."""
        return self.synth_s / self.audio_s


@dataclass(frozen=True)
class SttResult:
    """Wynik rozpoznawania dla jednego modelu."""

    model: str
    first_s: float
    short_s: float
    transcribe_s: float
    audio_s: float
    text: str
    wer: float

    @property
    def rtf(self) -> float:
        """Real-time factor: czas rozpoznania / długość audio (mniej = szybciej)."""
        return self.transcribe_s / self.audio_s


@dataclass(frozen=True)
class WakeResult:
    """Zużycie CPU przez nasłuch wake word w czasie rzeczywistym."""

    wall_s: float
    cpu_s: float
    cores: int

    @property
    def core_share(self) -> float:
        """Część jednego wątku procesora."""
        return self.cpu_s / self.wall_s

    @property
    def total_share(self) -> float:
        """Część całego procesora (wszystkich wątków)."""
        return self.core_share / self.cores


def median_time[T](fn: Callable[[], T], repeats: int, clock: Clock) -> tuple[T, float]:
    """Wywołaj `fn` `repeats` razy; zwróć ostatni wynik i medianę czasu w sekundach."""
    times: list[float] = []
    result: T | None = None
    for _ in range(repeats):
        start = clock()
        result = fn()
        times.append(clock() - start)
    assert result is not None
    return result, statistics.median(times)


def _words(text: str) -> list[str]:
    """Słowa małymi literami, bez interpunkcji."""
    return re.findall(r"\w+", text.lower())


def word_error_rate(reference: str, hypothesis: str) -> float:
    """WER: odległość edycyjna na słowach / liczba słów wzorca."""
    ref, hyp = _words(reference), _words(hypothesis)
    row = list(range(len(hyp) + 1))
    for i, ref_word in enumerate(ref, 1):
        prev, row[0] = row[0], i
        for j, hyp_word in enumerate(hyp, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ref_word != hyp_word))
    return row[-1] / max(len(ref), 1)


def bench_tts(
    tts: TtsLike, texts: dict[str, str], repeats: int, clock: Clock = time.perf_counter
) -> tuple[float, list[TtsResult]]:
    """Zmierz pierwsze wywołanie (z wczytaniem głosu) i medianę syntezy każdego tekstu."""
    _, first_s = median_time(lambda: tts.synthesize("Test."), 1, clock)
    results = []
    for label, text in texts.items():
        audio, synth_s = median_time(lambda text=text: tts.synthesize(text), repeats, clock)
        results.append(TtsResult(label, len(text), audio.duration_s, synth_s))
    return first_s, results


def bench_stt(
    make_stt: SttFactory,
    models: Sequence[str],
    device: str,
    short_audio: Audio,
    audio: Audio,
    reference: str,
    repeats: int,
    clock: Clock = time.perf_counter,
) -> list[SttResult]:
    """Dla każdego modelu: pierwsze wywołanie (z wczytaniem), mediany rozpoznania i WER.

    `short_audio` to krótkie polecenie (sam czas), `audio` to zdanie wzorcowe `reference`.
    """
    results = []
    for model in models:
        stt = make_stt(model, device)
        _, first_s = median_time(lambda stt=stt: stt.transcribe(audio), 1, clock)
        _, short_s = median_time(lambda stt=stt: stt.transcribe(short_audio), repeats, clock)
        text, transcribe_s = median_time(lambda stt=stt: stt.transcribe(audio), repeats, clock)
        wer = word_error_rate(reference, text)
        results.append(
            SttResult(model, first_s, short_s, transcribe_s, audio.duration_s, text, wer)
        )
    return results


def bench_wake(
    detector: WakeLike,
    seconds: float,
    cores: int,
    clock: Clock = time.perf_counter,
    cpu_clock: Clock = time.process_time,
    sleep: Callable[[float], None] = time.sleep,
    sound: bytes = b"",
) -> WakeResult:
    """Podawaj detektorowi `sound` w kółko (domyślnie ciszę) w tempie mikrofonu; zmierz CPU."""
    size = int(WAKE_BLOCK_S * WAKE_SAMPLE_RATE) * SAMPLE_WIDTH
    blocks = [sound[i : i + size] for i in range(0, len(sound) - size + 1, size)] or [bytes(size)]
    start, cpu_start = clock(), cpu_clock()
    for i in range(1, round(seconds / WAKE_BLOCK_S) + 1):
        sleep(max(0.0, start + i * WAKE_BLOCK_S - clock()))
        detector.feed(blocks[(i - 1) % len(blocks)])
    return WakeResult(clock() - start, cpu_clock() - cpu_start, cores)


def render_wake_table(result: WakeResult) -> str:
    """Tabela Markdown ze zużyciem CPU przez nasłuch."""
    return "\n".join(
        [
            "| Czas nasłuchu [s] | Czas CPU [s] | Jeden wątek CPU | Cały procesor |",
            "|---:|---:|---:|---:|",
            f"| {result.wall_s:.1f} | {result.cpu_s:.2f} | {result.core_share:.1%} "
            f"| {result.total_share:.2%} |",
        ]
    )


def render_tts_table(first_s: float, results: Sequence[TtsResult]) -> str:
    """Tabela Markdown z wynikami TTS."""
    lines = [
        f"Pierwsze wywołanie (z wczytaniem głosu): {first_s:.2f} s",
        "",
        "| Tekst | Znaki | Audio [s] | Synteza [s] | RTF |",
        "|---|---:|---:|---:|---:|",
    ]
    lines += [
        f"| {r.label} | {r.chars} | {r.audio_s:.2f} | {r.synth_s:.2f} | {r.rtf:.3f} |"
        for r in results
    ]
    return "\n".join(lines)


def render_stt_table(results: Sequence[SttResult]) -> str:
    """Tabela Markdown z wynikami STT."""
    lines = [
        "| Model | Pierwsze wywołanie [s] | Krótkie polecenie [s] | Zdanie [s] | RTF | WER "
        "| Rozpoznany tekst |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    lines += [
        f"| {r.model} | {r.first_s:.2f} | {r.short_s:.2f} | {r.transcribe_s:.2f} | {r.rtf:.3f} "
        f"| {r.wer:.0%} | {r.text.replace('|', '/')} |"
        for r in results
    ]
    return "\n".join(lines)


def bench_real_wake(engine: str, seconds: float, device: str) -> str:
    """Zmierz prawdziwy detektor i zwróć sekcje Markdown z wynikami."""
    from jarvis.config import DEFAULT_WAKE_STT_MODEL
    from jarvis.voice.stt import Stt, to_whisper_input
    from jarvis.voice.tts import Tts
    from jarvis.voice.vad import SpeechEndDetector
    from jarvis.voice.wake import WakeWordDetector, WhisperWakeDetector

    cores = os.cpu_count() or 1
    if engine == "openwakeword":
        result = bench_wake(WakeWordDetector(), seconds, cores)
        return f"## Wake word (openWakeWord)\n\n{render_wake_table(result)}"
    samples = to_whisper_input(Tts().synthesize(" ".join(TTS_TEXTS.values())))
    speech = (samples * 32767).astype("int16").tobytes()
    light = Stt(DEFAULT_WAKE_STT_MODEL, device)
    light.load()
    sections = [f"## Wake word (Whisper `{DEFAULT_WAKE_STT_MODEL}`, `{device}`)"]
    for label, sound in (("Cisza", b""), ("Ciągła mowa", speech)):
        detector = WhisperWakeDetector(light.transcribe, light.transcribe, SpeechEndDetector)
        table = render_wake_table(bench_wake(detector, seconds, cores, sound=sound))
        sections.append(f"{label}:\n\n{table}")
    return "\n\n".join(sections)


def make_real_stt(model: str, device: str, compute_type: str | None = None) -> SttLike:
    """Prawdziwy moduł STT Jarvisa dla danego modelu, urządzenia i typu obliczeń."""
    from jarvis.voice.stt import Stt

    return Stt(model, device, compute_type)


def main(argv: Sequence[str] | None = None) -> int:
    """Uruchom pomiar i wypisz tabele Markdown."""
    parser = argparse.ArgumentParser(description="Pomiar czasu TTS i STT.")
    parser.add_argument("--models", nargs="+", default=list(DEFAULT_MODELS))
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--compute-type", help="typ obliczeń STT (domyślnie dobrany do urządzenia)")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--wake-seconds", type=float, help="zmierz tylko nasłuch wake word")
    parser.add_argument("--wake-engine", choices=("whisper", "openwakeword"), default="whisper")
    args = parser.parse_args(argv)

    if args.wake_seconds is not None:
        print(bench_real_wake(args.wake_engine, args.wake_seconds, args.device))
        return 0

    from jarvis.voice.tts import Tts

    tts = Tts()
    first_s, tts_results = bench_tts(tts, TTS_TEXTS, args.repeats)
    stt_results = bench_stt(
        lambda model, device: make_real_stt(model, device, args.compute_type),
        args.models,
        args.device,
        tts.synthesize(SHORT_COMMAND),
        tts.synthesize(STT_TEXT),
        STT_TEXT,
        args.repeats,
    )
    print(f"System: {platform.platform()}, {platform.processor()}, urządzenie STT: {args.device}")
    print(f"Typ obliczeń STT: {args.compute_type or 'domyślny dla urządzenia'}")
    print(f"Powtórzenia: {args.repeats} (mediana)\n")
    print("## TTS (Piper)\n")
    print(render_tts_table(first_s, tts_results))
    print(f"\n## STT (faster-whisper)\n\nWzorzec: „{STT_TEXT}”\n")
    print(render_stt_table(stt_results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
