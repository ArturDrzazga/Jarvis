"""Długie odpowiedzi: czyszczenie Markdownu, podział na zdania i mówienie od pierwszego zdania.

Synteza kolejnego zdania biegnie w tle, gdy odtwarzane jest bieżące, więc głos startuje
po syntezie pierwszego zdania, a nie całej odpowiedzi.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait

from jarvis.voice.tts import Audio, NoSpeechError

# Granica zdania: znak końca zdania (opcjonalnie z cudzysłowem/nawiasem) i odstęp, albo nowa linia.
_BOUNDARY = re.compile(r"(?:(?<=[.!?…])|(?<=[.!?…][\"'”»)\]]))\s+|\s*\n\s*")
EXPAND_QUESTION = "Rozwinąć?"
STOP_CHECK_S = 0.05  # co tyle sprawdzane jest przerwanie w trakcie czekania na syntezę
_LIST_NUMBER = re.compile(r"\d+\.")
# Skróty, po których kropka zwykle nie kończy zdania.
ABBREVIATIONS = frozenset(
    {"np.", "m.in.", "tzn.", "tj.", "tzw.", "ok.", "godz.", "ul.", "dr.", "prof.", "wg.", "ew."}
)

# Znaczniki całych linii.
_QUOTE = re.compile(r"^\s*(?:>\s?)+")
_FENCE = re.compile(r"^\s*(?:(?:[-*+]|\d+[.)])\s+)?(`{3,}|~{3,})[^`]*$")
_RULE = re.compile(r"^\s*(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,}|={3,})$")
_TABLE_RULE = re.compile(r"^(?=.*\|)[\s|:-]*-[\s|:-]*$")
_TABLE_ROW = re.compile(r"^\s*\|.*\|")
_HEADING = re.compile(r"^\s*#{1,6}\s+(.*?)(?:\s+#+)?\s*$")
_BULLET = re.compile(r"^\s*[-*+•]\s+(?:\[[ xX]\]\s+)?")
# Numer listy: do dwóch cyfr (nie rok) i bez nazwy miesiąca po nim („5. maja” to data).
_NUMBER = re.compile(
    r"^\s*\d{1,2}[.)]\s+(?!(?:stycznia|lutego|marca|kwietnia|maja|czerwca|lipca|sierpnia"
    r"|września|października|listopada|grudnia)\b)",
    re.IGNORECASE,
)

# Znaczniki wewnątrz linii.
_INLINE_FENCE = re.compile(r"`{3,}[^`]*`{3,}")
_IMAGE_OR_LINK = r"\[([^\[\]\n]*)\]\((?:[^()\n]|\([^()\n]*\))*\)"
_IMAGE = re.compile("!" + _IMAGE_OR_LINK)
_LINK = re.compile(_IMAGE_OR_LINK)
_WIKILINK = re.compile(r"!?\[\[([^\[\]\n]+)\]\]")
_AUTOLINK = re.compile(r"<(?:https?://|www\.)[^>\s]+>", re.IGNORECASE)
_URL = re.compile(r"\b(?:https?://|www\.)\S*[^\s.,;:!?…*_~)\]}>\"'”»]", re.IGNORECASE)
_STRONG = re.compile(r"(\*{2,3}|~~)(?=\S)(.+?)(?<=\S)\1")
_EMPHASIS = re.compile(r"(?<![\w*])\*(?=[^\s*])([^*\n]+)(?<=\S)\*(?![\w*])")
_UNDERSCORE = re.compile(r"(?<!\w)(_{1,3})(?=[^\s_])(.+?)(?<=[^\s_])\1(?!\w)")
_STRAY_MARKS = re.compile(r"\*{2,}|~~|\[\[|\]\]")
_STRAY_RULE = re.compile(r"[|:]*-{3,}[|:-]*")


def clean_for_speech(text: str) -> str:
    """Usuń Markdown, którego nie należy czytać na głos; zwykły tekst zostaje bez zmian.

    Bloki kodu i tabele znikają w całości, z linków zostaje tekst, a goły adres to „link”.
    """
    lines = [_clean_inline(line) for line in _strip_blocks(text.splitlines())]
    return "\n".join(line for line in lines if line)


def _strip_blocks(lines: list[str]) -> list[str]:
    """Usuń bloki kodu, tabele i separatory oraz znaczniki z początku linii."""
    kept: list[str] = []
    fence: str | None = None
    in_table = False
    for raw in lines:
        line = _QUOTE.sub("", raw)
        if fence is not None:
            marker = line.strip()
            if len(marker) >= len(fence) and set(marker) == {fence[0]}:
                fence = None
            continue
        if opening := _FENCE.match(line):
            fence = opening[1]
        elif _TABLE_RULE.match(line):
            # Nagłówek tabeli bez skrajnych kresek trafił już do wyniku.
            if not in_table and kept and "|" in kept[-1]:
                kept.pop()
            in_table = True
        elif _TABLE_ROW.match(line) or (in_table and "|" in line):
            in_table = True
        else:
            in_table = False
            if not _RULE.match(line):
                kept.append(line)
    many_numbers = sum(_NUMBER.match(line) is not None for line in kept) > 1
    return [_strip_line_marker(line, many_numbers) for line in kept]


def _strip_line_marker(line: str, many_numbers: bool) -> str:
    """Usuń znacznik listy i nagłówka. Pojedyncze „3. piętro” to nie lista."""
    line = _BULLET.sub("", line)
    if number := _NUMBER.match(line):
        rest = line[number.end() :]
        if many_numbers or not rest[:1].islower():
            line = rest
    return _HEADING.sub(r"\1", line)


def _clean_inline(line: str) -> str:
    """Usuń znaczniki wewnątrz linii; adresy przed kursywą, bo mogą zawierać `_`."""
    line = _INLINE_FENCE.sub(" ", line).replace("`", "")
    line = _WIKILINK.sub(lambda match: _wikilink_name(match[1]), line)
    line = _LINK.sub(r"\1", _IMAGE.sub(r"\1", line))
    line = _URL.sub("link", _AUTOLINK.sub("link", line))
    line = _STRONG.sub(r"\2", line)
    line = _EMPHASIS.sub(r"\1", line)
    line = _UNDERSCORE.sub(r"\2", line)
    line = _STRAY_RULE.sub(" – ", _STRAY_MARKS.sub(" ", line))
    return " ".join(line.split())


def _wikilink_name(target: str) -> str:
    """Nazwa z `[[...]]`: alias, a bez niego nazwa notatki bez folderu i nagłówka."""
    path, _, alias = target.partition("|")
    if alias.strip():
        return alias
    note, _, heading = path.rstrip("\\").partition("#")
    return note.rsplit("/", maxsplit=1)[-1] or heading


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


def plain_words(text: str) -> str:
    """Same słowa małymi literami, bez interpunkcji (do porównywania rozpoznanej mowy)."""
    return " ".join(re.findall(r"\w+", text.lower()))


def split_reply(text: str, max_sentences: int) -> tuple[str, str]:
    """Podziel odpowiedź na część do wypowiedzenia i resztę (pustą, gdy mieści się w limicie).

    Za długa część kończy się pytaniem „Rozwinąć?”, które nie wlicza się do limitu. Gdy ponad
    limit wystaje tylko takie samo pytanie od modelu, nie ma czego rozwijać lokalnie.
    """
    sentences = [part for part in split_sentences(clean_for_speech(text)) if plain_words(part)]
    rest = sentences[max_sentences:]
    if not rest or [plain_words(part) for part in rest] == [plain_words(EXPAND_QUESTION)]:
        return text, ""
    return "\n".join([*sentences[:max_sentences], EXPAND_QUESTION]), "\n".join(rest)


def speak_sentences(
    text: str,
    synthesize: Callable[[str], Audio],
    play: Callable[[Audio], None],
    stopped: Callable[[], bool] = lambda: False,
    on_sentence: Callable[[str], None] = lambda sentence: None,
) -> bool:
    """Wypowiedz tekst zdanie po zdaniu; następne zdanie syntezowane w tle podczas odtwarzania.

    Markdown jest usuwany przed podziałem. Fragment bez mowy (np. `…`) jest pomijany. Inny błąd
    syntezy lub odtwarzania przerywa mówienie (wyjątek przechodzi dalej).

    Gdy `stopped` zwróci `True`, kolejne zdania przepadają, a wynikiem jest `True`; bieżące
    odtwarzanie musi przerwać samo `play`. `on_sentence` jest wołane tuż przed odtworzeniem.
    """
    sentences = split_sentences(clean_for_speech(text))
    if not sentences:
        return False
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        pending: Future[Audio] = executor.submit(synthesize, sentences[0])
        for sentence, next_sentence in zip(sentences, [*sentences[1:], None], strict=True):
            audio = _audio_or_none(pending, stopped)
            if stopped():
                return True
            if next_sentence is not None:
                pending = executor.submit(synthesize, next_sentence)
            if audio is not None:
                on_sentence(sentence)
                play(audio)
        return stopped()
    finally:
        # Po przerwaniu nie czekaj na zdanie, którego i tak nikt nie usłyszy.
        executor.shutdown(wait=not stopped(), cancel_futures=True)


def _audio_or_none(pending: Future[Audio], stopped: Callable[[], bool]) -> Audio | None:
    """Wynik syntezy; `None`, gdy fragment nie ma nic do wypowiedzenia albo mówienie przerwano."""
    while not wait([pending], timeout=STOP_CHECK_S).done:
        if stopped():
            return None
    try:
        return pending.result()
    except NoSpeechError:
        return None
