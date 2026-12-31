"""Testy skryptu `scripts/voice_benchmark.py` (atrapy, sztuczny zegar) i dokumentu wyników."""

from __future__ import annotations

import importlib.util
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from jarvis.voice.tts import Audio

REPO_DIR = Path(__file__).resolve().parents[1]
SCRIPT = REPO_DIR / "scripts" / "voice_benchmark.py"
DOC = REPO_DIR / "docs" / "voice-benchmark.md"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("jarvis_voice_benchmark_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


vb = _load_script()


class StepClock:
    """Zegar zwracający kolejne wartości z listy."""

    def __init__(self, values: list[float]) -> None:
        self._values: Iterator[float] = iter(values)

    def __call__(self) -> float:
        return next(self._values)


class FakeTts:
    """Audio 16 kHz: 0,1 s na znak tekstu."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def synthesize(self, text: str) -> Audio:
        self.texts.append(text)
        return Audio(b"\x00\x00" * 1600 * len(text), 16000)


class FakeStt:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls = 0

    def transcribe(self, audio: Audio) -> str:
        self.calls += 1
        return self.text


# --- WER ---


def test_wer_identical_ignores_case_and_punctuation() -> None:
    assert vb.word_error_rate("Utwórz zadanie testowe.", "utwórz, zadanie testowe") == 0.0


def test_wer_counts_substitution_insertion_deletion() -> None:
    ref = "jeden dwa trzy cztery"
    assert vb.word_error_rate(ref, "jeden dwa trzy pięć") == 0.25
    assert vb.word_error_rate(ref, "jeden dwa trzy cztery pięć") == 0.25
    assert vb.word_error_rate(ref, "jeden trzy cztery") == 0.25
    assert vb.word_error_rate(ref, "") == 1.0


def test_wer_empty_reference() -> None:
    assert vb.word_error_rate("", "") == 0.0
    assert vb.word_error_rate("", "coś") == 1.0


# --- mediana czasu ---


def test_median_time_returns_last_result_and_median() -> None:
    results = iter(["a", "b", "c"])
    clock = StepClock([0.0, 1.0, 10.0, 13.0, 20.0, 22.0])  # czasy 1, 3, 2
    result, seconds = vb.median_time(lambda: next(results), 3, clock)
    assert (result, seconds) == ("c", 2.0)


# --- TTS ---


def test_bench_tts_measures_first_call_and_each_text() -> None:
    tts = FakeTts()
    texts = {"a": "abcd", "b": "abcdefgh"}
    clock = StepClock([0.0, 5.0] + [0.0, 0.2, 0.0, 0.2] + [0.0, 0.4, 0.0, 0.4])
    first_s, results = vb.bench_tts(tts, texts, 2, clock)

    assert first_s == 5.0
    assert tts.texts == ["Test.", "abcd", "abcd", "abcdefgh", "abcdefgh"]
    assert [(r.label, r.chars) for r in results] == [("a", 4), ("b", 8)]
    assert [r.audio_s for r in results] == pytest.approx([0.4, 0.8])
    assert [r.synth_s for r in results] == pytest.approx([0.2, 0.4])
    assert [r.rtf for r in results] == pytest.approx([0.5, 0.5])


# --- STT ---


def test_bench_stt_per_model_first_call_median_and_wer() -> None:
    created: list[tuple[str, str]] = []
    stts = {"tiny": FakeStt("utwórz zadanie"), "small": FakeStt("Utwórz zadanie testowe.")}

    def make_stt(model: str, device: str) -> FakeStt:
        created.append((model, device))
        return stts[model]

    short = Audio(b"\x00\x00" * 16000, 16000)  # 1 s
    audio = Audio(b"\x00\x00" * 32000, 16000)  # 2 s
    clock = StepClock([0.0, 3.0, 0.0, 0.5, 0.0, 1.0] + [0.0, 8.0, 0.0, 1.5, 0.0, 2.0])
    results = vb.bench_stt(
        make_stt, ["tiny", "small"], "cpu", short, audio, "utwórz zadanie testowe", 1, clock
    )

    assert created == [("tiny", "cpu"), ("small", "cpu")]
    assert [s.calls for s in stts.values()] == [3, 3]  # pierwsze wywołanie + dwa nagrania
    tiny, small = results
    assert (tiny.model, tiny.first_s, tiny.transcribe_s, tiny.audio_s) == ("tiny", 3.0, 1.0, 2.0)
    assert (tiny.short_s, small.short_s) == (0.5, 1.5)
    assert tiny.wer == pytest.approx(1 / 3)
    assert tiny.rtf == pytest.approx(0.5)
    assert (small.text, small.wer, small.rtf) == ("Utwórz zadanie testowe.", 0.0, 1.0)


# --- wake word ---


def test_bench_wake_feeds_silence_at_microphone_pace() -> None:
    now = [100.0]
    slept: list[float] = []
    fed: list[bytes] = []

    class FakeDetector:
        def feed(self, pcm: bytes) -> bool:
            fed.append(pcm)
            now[0] += 0.01  # analiza trwa 10 ms
            return False

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    result = vb.bench_wake(FakeDetector(), 0.4, 4, lambda: now[0], StepClock([1.0, 1.041]), sleep)

    assert fed == [bytes(2560)] * 5  # 5 ramek po 80 ms, int16
    assert slept == pytest.approx([0.08, 0.07, 0.07, 0.07, 0.07])
    assert result.wall_s == pytest.approx(0.41)
    assert result.core_share == pytest.approx(0.1)
    assert result.total_share == pytest.approx(0.025)


def test_bench_wake_repeats_given_sound() -> None:
    fed: list[bytes] = []
    detector = SimpleNamespace(feed=lambda pcm: bool(fed.append(pcm)))
    first, second = b"\x01" * 2560, b"\x02" * 2560
    clock = StepClock([1.0, 1.0])
    sound = first + second + b"\x03" * 100  # niepełna ramka na końcu jest pomijana
    vb.bench_wake(detector, 0.24, 4, lambda: 0.0, clock, lambda s: None, sound)
    assert fed == [first, second, first]


# --- tabele ---


def test_render_wake_table() -> None:
    table = vb.render_wake_table(vb.WakeResult(wall_s=60.0, cpu_s=1.5, cores=10))
    assert "| 60.0 | 1.50 | 2.5% | 0.25% |" in table


def test_render_tts_table() -> None:
    table = vb.render_tts_table(1.234, [vb.TtsResult("krótki", 23, 1.5, 0.3)])
    assert "Pierwsze wywołanie (z wczytaniem głosu): 1.23 s" in table
    assert "| Tekst | Znaki | Audio [s] | Synteza [s] | RTF |" in table
    assert "| krótki | 23 | 1.50 | 0.30 | 0.200 |" in table


def test_render_stt_table_escapes_pipe() -> None:
    table = vb.render_stt_table([vb.SttResult("small", 4.0, 0.75, 1.25, 5.0, "a | b", 0.5)])
    assert table.splitlines()[0].startswith("| Model | Pierwsze wywołanie [s] |")
    assert "| small | 4.00 | 0.75 | 1.25 | 0.250 | 50% | a / b |" in table


# --- dokument z wynikami ---


def _doc() -> str:
    return DOC.read_text(encoding="utf-8")


def test_doc_has_tts_results_table() -> None:
    doc = _doc()
    assert "| Tekst | Znaki | Audio [s] | Synteza [s] | RTF |" in doc
    for label in vb.TTS_TEXTS:
        assert re.search(rf"^\| {label} \| \d+ \|", doc, re.MULTILINE), label


def test_doc_has_stt_row_for_each_default_model() -> None:
    doc = _doc()
    assert "| Model | Pierwsze wywołanie [s] | Krótkie polecenie [s] | Zdanie [s] |" in doc
    for model in vb.DEFAULT_MODELS:
        assert re.search(rf"^\| {model} \| [\d.]+ \| [\d.]+ \|", doc, re.MULTILINE), model


def test_doc_has_gpu_and_cpu_rows_for_planned_models() -> None:
    gpu, cpu = _doc().split("## STT na GPU")[1].split("## STT na CPU")
    for section, models in ((gpu, ("small", "medium", "large-v3")), (cpu, ("small", "base"))):
        for model in models:
            assert re.search(rf"^\| {model} \| ([\d.]+ \| ){{4}}\d+% \|", section, re.MULTILINE)


def test_doc_has_idle_cpu_of_wake_word() -> None:
    doc = _doc()
    assert "| Czas nasłuchu [s] | Czas CPU [s] | Jeden wątek CPU | Cały procesor |" in doc
    assert re.search(r"^\| [\d.]+ \| [\d.]+ \| [\d.]+% \| [\d.]+% \|", doc, re.MULTILINE)


def test_doc_has_cpu_of_whisper_wake_in_silence_and_speech() -> None:
    for label in ("cisza", "ciągła mowa"):
        assert re.search(rf"^\| {label} \| [\d.]+ \| [\d.]+ \| [\d.]+% \|", _doc(), re.MULTILINE)


def test_doc_has_recommendation() -> None:
    doc = _doc()
    assert re.search(r"^## Rekomendacja", doc, re.MULTILINE)
    assert "JARVIS_STT_MODEL" in doc
