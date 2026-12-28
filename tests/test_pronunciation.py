"""Testy słownika wymowy: podmiana całych słów i wczytywanie pliku."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from jarvis.voice.pronunciation import PRONUNCIATION_FILE, Pronunciation, load_pronunciation

LEXICON = Pronunciation(
    {
        "GitHub": "githab",
        "Claude": "klod",
        "Claude Code": "klod kołd",
        "email": "imejl",
        "OK": "okej",
        "C#": "si szarp",
        "klod": "ŹLE",
    }
)


def write(private_dir: Path, text: str, encoding: str = "utf-8") -> Pronunciation:
    (private_dir / PRONUNCIATION_FILE).write_text(text, encoding=encoding)
    return load_pronunciation(private_dir)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Mam GitHub i Claude", "Mam githab i klod"),
        # wielkość liter
        ("github GITHUB GitHub", "githab githab githab"),
        # interpunkcja obok słowa
        ("(GitHub), „Claude”! GitHub: email?", "(githab), „klod”! githab: imejl?"),
        ("GitHub.", "githab."),
        ("claude/github-email", "klod/githab-imejl"),
        # tylko całe słowa
        ("GitHuba emailem mygithub github_x OKO", "GitHuba emailem mygithub github_x OKO"),
        ("emailą Żok", "emailą Żok"),
        # frazy: wygrywa najdłuższa, dowolny odstęp
        ("Claude  Code i Claude", "klod kołd i klod"),
        # znaki specjalne w słowie
        ("Piszę w C#.", "Piszę w si szarp."),
        # „ok.” jako „około” zostaje, „okej” jest podmieniane
        ("Mam ok. 5 zadań i ok. połowy.", "Mam ok. 5 zadań i ok. połowy."),
        ("Ok. 5 zadań.", "Ok. 5 zadań."),
        ("OK. Zaczynam.", "okej. Zaczynam."),
        ("OK. 5 zadań.", "okej. 5 zadań."),
        ("Wszystko ok.", "Wszystko okej."),
        ("Jest ok, działa.", "Jest okej, działa."),
        ("", ""),
    ],
)
def test_apply(text: str, expected: str) -> None:
    assert LEXICON.apply(text) == expected


def test_empty_dictionary_changes_nothing() -> None:
    assert Pronunciation({}).apply("GitHub i Claude") == "GitHub i Claude"


def test_missing_file_means_no_replacements(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert load_pronunciation(tmp_path / "brak").apply("GitHub") == "GitHub"
    assert caplog.records == []


def test_load_file_with_comments(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    lexicon = write(
        tmp_path,
        "# Email = źle\n\n  GitHub=githab  # serwis\nC# = si szarp\nJarvis = dżarwis\n",
    )
    assert lexicon.apply("GitHub, C#, Jarvis, email") == "githab, si szarp, dżarwis, email"
    assert caplog.records == []


def test_load_file_with_bom(tmp_path: Path) -> None:
    assert write(tmp_path, "GitHub = githab", "utf-8-sig").apply("GitHub") == "githab"


def test_invalid_lines_are_skipped_with_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        lexicon = write(tmp_path, "Claude\n= nic\nOK =\nGitHub = githab\n")
    assert lexicon.apply("Claude OK GitHub") == "Claude OK githab"
    assert [record.getMessage().split("linię ")[1][0] for record in caplog.records] == list("123")


def test_unreadable_file_warns_and_changes_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        lexicon = write(tmp_path, "Żółw = żułf", "cp1250")
    assert lexicon.apply("Żółw") == "Żółw"
    assert "Nie można wczytać słownika wymowy" in caplog.text
