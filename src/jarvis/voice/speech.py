"""Długie odpowiedzi: podział na zdania i mówienie od pierwszego zdania.

Synteza kolejnego zdania biegnie w tle, gdy odtwarzane jest bieżące, więc głos startuje
po syntezie pierwszego zdania, a nie całej odpowiedzi.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

from jarvis.voice.tts import Audio, NoSpeechError

# Granica zdania: znak końca zdania (opcjonalnie z cudzysłowem/nawiasem) i odstęp, albo nowa linia.
_BOUNDARY = re.compile(r"(?:(?<=[.!?…])|(?<=[.!?…][\"'”»)\]]))\s+|\s*\n\s*")
_LIST_NUMBER = re.compile(r"\d+\.")
# Skróty, po których kropka zwykle nie kończy zdania.
ABBREVIATIONS = frozenset(
    {"np.", "m.in.", "tzn.", "tj.", "tzw.", "ok.", "godz.", "ul.", "dr.", "prof.", "wg.", "ew."}
)


def split_sentences(text: str) -> list[str]:
    """Podziel tekst na niepuste zdania w kolejności; skróty i numery list nie dzielą."""
    sentences: list[str] = []
    for part in _BOUNDARY.split(text.strip()):
        if not part:
            continue
        if sentences and _continues(sentences[-1]):
            sentences[-1] = f"{sentences[-1]} {part}"
        else:
            sentences.append(part)
    return sentences


def _continues(sentence: str) -> bool:
    """Czy po tym fragmencie zdanie trwa dalej (kończy się skrótem lub numerem listy)."""
    last_word = sentence.rsplit(maxsplit=1)[-1]
    return last_word.lower() in ABBREVIATIONS or _LIST_NUMBER.fullmatch(last_word) is not None


def speak_sentences(
    text: str,
    synthesize: Callable[[str], Audio],
    play: Callable[[Audio], None],
) -> None:
    """Wypowiedz tekst zdanie po zdaniu; następne zdanie syntezowane w tle podczas odtwarzania.

    Fragment bez mowy (np. linia `---`) jest pomijany. Inny błąd syntezy lub odtwarzania
    przerywa mówienie (wyjątek przechodzi dalej).
    """
    sentences = split_sentences(text)
    if not sentences:
        return
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        pending: Future[Audio] = executor.submit(synthesize, sentences[0])
        for next_sentence in [*sentences[1:], None]:
            audio = _audio_or_none(pending)
            if next_sentence is not None:
                pending = executor.submit(synthesize, next_sentence)
            if audio is not None:
                play(audio)
    finally:
        executor.shutdown(wait=True, cancel_futures=True)


def _audio_or_none(pending: Future[Audio]) -> Audio | None:
    """Wynik syntezy; `None`, gdy fragment nie ma nic do wypowiedzenia."""
    try:
        return pending.result()
    except NoSpeechError:
        return None
