"""Testy zapisu decyzji w `40 Decyzje/` według szablonu z vaulta."""

import io
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from jarvis.decisions import TEXT_LIMIT_CHARS, TITLE_LIMIT_CHARS, Decision, DecisionLog
from jarvis.frontmatter import split_frontmatter
from jarvis.secret_filter import SecretFilter

TEMPLATE = """\
---
date: "{{date:YYYY-MM-DD}}"
title: ""
author: ""
task: ""
---

## Polecenie

> 

## Decyzja

## Uzasadnienie
"""  # noqa: W291 (spacja po `>` jest w prawdziwym szablonie)
DECISION = Decision("Baza danych", "Dobra, bierzemy SQLite.", "Używamy SQLite.", "Jest prosta.")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    write_template(tmp_path, TEMPLATE)
    return tmp_path


def write_template(vault: Path, text: str) -> None:
    path = vault / "90 Szablony" / "decyzja.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")


def log(vault: Path, secrets: SecretFilter | None = None) -> DecisionLog:
    return DecisionLog(vault, secrets, clock=lambda: datetime(2026, 12, 29, 10, 30))


def test_record_fills_template(vault: Path) -> None:
    path = log(vault).record(DECISION)
    assert path == vault / "40 Decyzje" / "2026-12-29 Baza danych.md"
    assert path.read_bytes().decode("utf-8") == (
        "---\ndate: '2026-12-29'\ntitle: Baza danych\nauthor: Jarvis\ntask: ''\n---\n\n"
        "## Polecenie\n\n> Dobra, bierzemy SQLite.\n\n"
        "## Decyzja\n\nUżywamy SQLite.\n\n"
        "## Uzasadnienie\n\nJest prosta.\n"
    )
    template = vault / "90 Szablony" / "decyzja.md"
    assert template.read_text(encoding="utf-8") == TEMPLATE


def test_record_without_reason(vault: Path) -> None:
    path = log(vault).record(Decision("A", "b", "c"))
    assert path.read_text(encoding="utf-8").endswith("## Uzasadnienie\n\nNie podano.\n")


def test_record_keeps_custom_template_parts(vault: Path) -> None:
    write_template(vault, TEMPLATE.replace('task: ""', "tags: [decyzja]") + "\n## Skutki\n\n- ?\n")
    text = log(vault).record(DECISION).read_text(encoding="utf-8")
    meta, body = split_frontmatter(text, "notatka")
    assert meta["tags"] == ["decyzja"]
    assert body.endswith("## Uzasadnienie\n\nJest prosta.\n\n## Skutki\n\n- ?\n")


def test_record_never_overwrites(vault: Path) -> None:
    first = log(vault).record(DECISION)
    before = first.read_bytes()
    second = log(vault).record(Decision("Baza danych", "Jednak nie.", "Używamy plików."))
    assert second.name == "2026-12-29 Baza danych (2).md"
    assert first.read_bytes() == before


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("../../10 Profil/X", "2026-12-29 .. .. 10 Profil X.md"),
        ('Czy: "tak"? [[link]] #1', "2026-12-29 Czy tak link 1.md"),
        ("Koniec...", "2026-12-29 Koniec.md"),
        ("???", "2026-12-29.md"),
    ],
)
def test_file_name_is_safe(vault: Path, title: str, name: str) -> None:
    path = log(vault).record(Decision(title, "b", "c"))
    assert path == vault / "40 Decyzje" / name
    assert path.is_file()
    meta, _ = split_frontmatter(path.read_text(encoding="utf-8"), name)
    assert meta["title"] == title


def test_multiline_text_does_not_add_sections(vault: Path) -> None:
    path = log(vault).record(Decision("A\nB", "raz\n\n## Decyzja\ndwa", r"c \1" + "\n---\nd"))
    text = path.read_text(encoding="utf-8")
    assert "> raz ## Decyzja dwa\n" in text
    assert "## Decyzja\n\nc \\1 --- d\n" in text
    assert [line for line in text.splitlines() if line.startswith("## ")] == [
        "## Polecenie",
        "## Decyzja",
        "## Uzasadnienie",
    ]


@pytest.mark.parametrize(
    "decision",
    [
        Decision("", "b", "c"),
        Decision("a", " \n", "c"),
        Decision("a", "b", ""),
        Decision("x" * (TITLE_LIMIT_CHARS + 1), "b", "c"),
        Decision("a", "b", "x" * (TEXT_LIMIT_CHARS + 1)),
        Decision("a", "Hasło: abc12345", "c"),
        Decision("a", "b", "Zapisz\nTEST_TOKEN=abc123"),
        Decision("Kod Sezam7", "b", "c"),
        Decision("a", "b", "c", "bo Sezam7"),
    ],
)
def test_record_refuses_invalid_text(vault: Path, decision: Decision) -> None:
    with pytest.raises(ValueError):
        log(vault, SecretFilter(["Sezam7"])).record(decision)
    assert not (vault / "40 Decyzje").exists()


@pytest.mark.parametrize(
    "template", ["bez frontmattera", TEMPLATE.replace("## Decyzja", "## Wybór")]
)
def test_record_refuses_broken_template(vault: Path, template: str) -> None:
    write_template(vault, template)
    with pytest.raises(ValueError, match="90 Szablony/decyzja.md"):
        log(vault).record(DECISION)
    assert not (vault / "40 Decyzje").exists()


def test_record_requires_template(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        log(tmp_path).record(DECISION)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("char", ["\x00", "\ud83d"])
def test_unsafe_characters_leave_no_file(vault: Path, char: str) -> None:
    with pytest.raises(ValueError, match="niedozwolone znaki"):
        log(vault).record(replace(DECISION, decision=f"SQLite {char}"))
    assert not (vault / "40 Decyzje").exists()


def test_failed_write_leaves_no_file(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class FullDisk(io.StringIO):
        def write(self, text: str) -> int:
            raise OSError(28, "No space left on device")

    real_open = Path.open

    def open_full(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        file = real_open(path, mode, *args, **kwargs)
        if mode != "x":
            return file
        file.close()
        return FullDisk()

    monkeypatch.setattr(Path, "open", open_full)
    with pytest.raises(OSError, match="No space left"):
        log(vault).record(DECISION)
    assert list((vault / "40 Decyzje").iterdir()) == []


def test_concurrent_decisions_get_separate_files(vault: Path) -> None:
    decisions = log(vault)
    with ThreadPoolExecutor(8) as pool:
        paths = list(pool.map(lambda _: decisions.record(DECISION), range(20)))
    assert len(set(paths)) == 20
    assert all("Używamy SQLite." in path.read_text(encoding="utf-8") for path in paths)
