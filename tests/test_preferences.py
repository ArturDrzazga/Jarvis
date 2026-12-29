"""Testy preferencji Jarvisa zmienianych przez rozmowę."""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest

from jarvis.decisions import DecisionLog
from jarvis.preferences import (
    LIMIT_BYTES,
    PREFERENCE_LIMIT_CHARS,
    JarvisPreferences,
    PreferenceChange,
)
from jarvis.secret_filter import SecretFilter

TEMPLATE = "---\ndate: x\n---\n\n## Polecenie\n\n## Decyzja\n\n## Uzasadnienie\n"
MANUAL = "# Moje\n\nMów na ty.\n* Bez emoji.\n\n## Głos\n- Podawaj godziny słownie.\n"


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    path = tmp_path / "90 Szablony" / "decyzja.md"
    path.parent.mkdir()
    path.write_text(TEMPLATE, encoding="utf-8")
    return tmp_path


def preferences(vault: Path) -> JarvisPreferences:
    secrets = SecretFilter(["Sezam7"])
    decisions = DecisionLog(vault, secrets, clock=lambda: datetime(2026, 12, 29, 10, 30))
    return JarvisPreferences(vault, decisions, secrets)


def write(vault: Path, content: str) -> Path:
    path = vault / "50 Agenci" / "Jarvis" / "preferencje.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def decisions(vault: Path) -> list[Path]:
    folder = vault / "40 Decyzje"
    return sorted(folder.iterdir()) if folder.exists() else []


def test_missing_file_gives_empty_prompt_and_is_not_created(vault: Path) -> None:
    prefs = preferences(vault)
    assert prefs.prompt_text() == ""
    assert not prefs.path.parent.exists()


def test_first_preference_creates_file_and_decision(vault: Path) -> None:
    prefs = preferences(vault)
    change = PreferenceChange("Mów krócej.", "- Odpowiadaj\nkrótko.", reason="Słucham w aucie.")
    assert prefs.update(change) == "Dodano preferencję: „Odpowiadaj krótko.”."
    assert prefs.path.read_bytes().decode() == "# Preferencje Jarvisa\n\n- Odpowiadaj krótko.\n"
    assert prefs.prompt_text() == "# Preferencje Jarvisa\n\n- Odpowiadaj krótko."
    [note] = decisions(vault)
    assert note.name == "2026-12-29 Preferencja Jarvisa Odpowiadaj krótko.md"
    text = note.read_text(encoding="utf-8")
    assert "> Mów krócej.\n" in text
    assert "## Decyzja\n\nDodano preferencję: „Odpowiadaj krótko.”.\n" in text
    assert "## Uzasadnienie\n\nSłucham w aucie.\n" in text


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (PreferenceChange("r", "Żartuj."), MANUAL + "- Żartuj.\n"),
        (PreferenceChange("r", "Z emoji.", "Bez emoji."), MANUAL.replace("Bez", "Z")),
        (PreferenceChange("r", "Na pan.", "Mów na ty."), MANUAL.replace("Mów na ty", "Na pan")),
        (PreferenceChange("r", replaces="- Bez emoji."), MANUAL.replace("* Bez emoji.\n", "")),
    ],
)
def test_update_keeps_other_lines(vault: Path, change: PreferenceChange, expected: str) -> None:
    path = write(vault, MANUAL)
    preferences(vault).update(change)
    assert path.read_text(encoding="utf-8") == expected
    assert len(decisions(vault)) == 1


@pytest.mark.parametrize(("new", "expected"), [("B", "- B\n- C\n"), ("", "- C\n")])
def test_duplicates_are_changed_together(vault: Path, new: str, expected: str) -> None:
    path = write(vault, "- A\n- C\n- A")
    preferences(vault).update(PreferenceChange("r", new, "A"))
    assert path.read_text(encoding="utf-8") == expected


@pytest.mark.parametrize(
    "change",
    [
        PreferenceChange("r"),
        PreferenceChange("", "Żartuj."),
        PreferenceChange("r", "Bez emoji."),
        PreferenceChange("r", "Żartuj.", "Nie ma takiej."),
        PreferenceChange("r", "Żartuj.", "# Moje"),
        PreferenceChange("r", "x" * (PREFERENCE_LIMIT_CHARS + 1)),
        PreferenceChange("r", "Witaj mnie słowem Sezam7"),
        PreferenceChange("r", "Hasło: abcdefghijklmn"),
        PreferenceChange("Hasło: abc12345", "Żartuj."),
    ],
)
def test_invalid_change_saves_nothing(vault: Path, change: PreferenceChange) -> None:
    path = write(vault, MANUAL)
    with pytest.raises(ValueError):
        preferences(vault).update(change)
    assert path.read_text(encoding="utf-8") == MANUAL
    assert decisions(vault) == []


def test_limit_counts_bytes(vault: Path) -> None:
    room = LIMIT_BYTES - 1 - len(b"\n- A")
    prefs = preferences(vault)
    write(vault, "x" * (room + 1))
    with pytest.raises(ValueError, match="2 KB"):
        prefs.update(PreferenceChange("r", "A"))
    write(vault, "x" * room)
    prefs.update(PreferenceChange("r", "A"))
    assert len(prefs.prompt_text().encode()) == LIMIT_BYTES - 1
    write(vault, "ż" * (LIMIT_BYTES // 2))
    assert prefs.prompt_text() == ""


def test_no_change_without_decision(vault: Path) -> None:
    path = write(vault, MANUAL)
    (vault / "90 Szablony" / "decyzja.md").unlink()
    with pytest.raises(FileNotFoundError):
        preferences(vault).update(PreferenceChange("r", "Żartuj."))
    assert path.read_text(encoding="utf-8") == MANUAL


def test_failed_write_removes_only_its_decision(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(vault, MANUAL)
    prefs = preferences(vault)
    prefs.update(PreferenceChange("r", "Żartuj."))
    content, notes = path.read_bytes(), decisions(vault)

    def fail(*args: object) -> None:
        raise PermissionError("zajęty")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(PermissionError):
        prefs.update(PreferenceChange("r", replaces="Żartuj."))
    assert path.read_bytes() == content
    assert decisions(vault) == notes


def test_unreadable_file_is_never_overwritten(vault: Path) -> None:
    path = write(vault, "")
    path.write_bytes(b"- \xb3adnie\n")
    with pytest.raises(ValueError, match="UTF-8"):
        preferences(vault).update(PreferenceChange("r", "Żartuj."))
    assert path.read_bytes() == b"- \xb3adnie\n"
    assert decisions(vault) == []


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-8"])
def test_prompt_never_contains_nul(vault: Path, encoding: str) -> None:
    path = write(vault, "")
    path.write_bytes("- Mów\x00 krótko.\r\n- Bez emoji.".encode(encoding))
    prompt = preferences(vault).prompt_text()
    assert "\x00" not in prompt
    assert "- Bez emoji." in prompt


@pytest.mark.parametrize("text", ["Mów\x00krótko", "Mów\x1bkrótko", "Mów krótko \ud83d"])
def test_update_refuses_unsafe_characters(vault: Path, text: str) -> None:
    path = write(vault, MANUAL)
    for change in (PreferenceChange("Mów krócej.", text), PreferenceChange(text, "Mów krótko.")):
        with pytest.raises(ValueError, match="niedozwolone znaki"):
            preferences(vault).update(change)
    assert path.read_text(encoding="utf-8") == MANUAL
    assert decisions(vault) == []


def test_concurrent_updates_are_all_kept(vault: Path) -> None:
    prefs = preferences(vault)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda n: prefs.update(PreferenceChange("Tak.", f"Zasada {n}")), range(20)))
    lines = prefs.prompt_text().splitlines()
    assert sorted(lines[2:]) == sorted(f"- Zasada {n}" for n in range(20))
    assert len(decisions(vault)) == 20
