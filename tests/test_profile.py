"""Testy odczytu profilu z vaulta."""

from pathlib import Path

import pytest

from jarvis.profile import PROMPT_LIMIT_BYTES, READ_LIMIT_CHARS, ProfileReader


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "10 Profil"
    path.mkdir()
    return path


def write(folder: Path, name: str, text: str) -> None:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_missing_folder_is_empty_and_not_created(tmp_path: Path) -> None:
    reader = ProfileReader(tmp_path)
    assert (reader.read(), reader.prompt_preferences()) == ("", "")
    assert list(tmp_path.iterdir()) == []


def test_missing_preferences_still_reads_other_notes(tmp_path: Path, folder: Path) -> None:
    write(folder, "O mnie.md", "Lubię góry.")
    reader = ProfileReader(tmp_path)
    assert reader.prompt_preferences() == ""
    assert reader.read() == "### O mnie.md\n\nLubię góry."


def test_preferences_come_first(tmp_path: Path, folder: Path) -> None:
    write(folder, "Adres.md", "A")
    write(folder, "Praca/Projekty.md", "B")
    write(folder, "Preferencje.md", "\ufeffC\n")
    assert ProfileReader(tmp_path).read() == (
        "### Preferencje.md\n\nC\n\n### Adres.md\n\nA\n\n### Praca/Projekty.md\n\nB"
    )


def test_skips_hidden_empty_and_other_files(tmp_path: Path, folder: Path) -> None:
    write(folder, ".trash/Stare.md", "ukryte")
    write(folder, "Pusta.md", " \n")
    write(folder, "zdjecie.txt", "nie notatka")
    assert ProfileReader(tmp_path).read() == ""


def test_read_limit_cuts_and_names_missing_notes(tmp_path: Path, folder: Path) -> None:
    write(folder, "Preferencje.md", "p" * 6)
    write(folder, "A.md", "a" * 6)
    write(folder, "B.md", "b" * 6)
    text = ProfileReader(tmp_path).read(limit=10)
    assert "p" * 6 in text
    assert "### A.md\n\naaaa\n\n[" in text
    assert "bbb" not in text
    assert text.endswith("Ucięte lub pominięte notatki: A.md, B.md]")


def test_read_at_limit_is_complete(tmp_path: Path, folder: Path) -> None:
    write(folder, "A.md", "a" * 10)
    assert ProfileReader(tmp_path).read(limit=10) == "### A.md\n\n" + "a" * 10


def test_default_read_limit(tmp_path: Path, folder: Path) -> None:
    write(folder, "A.md", "ą" * (READ_LIMIT_CHARS + 5))
    assert ProfileReader(tmp_path).read().count("ą") == READ_LIMIT_CHARS


@pytest.mark.parametrize(
    ("text", "included"),
    [
        ("x" * (PROMPT_LIMIT_BYTES - 1), True),
        ("x" * PROMPT_LIMIT_BYTES, False),
        ("ż" * (PROMPT_LIMIT_BYTES // 2), False),  # limit w bajtach, nie w znakach
    ],
)
def test_prompt_preferences_limit(tmp_path: Path, folder: Path, text: str, included: bool) -> None:
    write(folder, "Preferencje.md", text)
    assert ProfileReader(tmp_path).prompt_preferences() == (text if included else "")


def test_unreadable_note_is_skipped(
    tmp_path: Path, folder: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    write(folder, "Preferencje.md", "tajne")

    def fail(*args: object, **kwargs: object) -> str:
        raise PermissionError("zajęty")

    monkeypatch.setattr(Path, "read_text", fail)
    reader = ProfileReader(tmp_path)
    assert (reader.read(), reader.prompt_preferences()) == ("", "")
    assert "Preferencje.md" in caplog.text


@pytest.mark.parametrize("encoding", ["utf-16", "utf-8"])
def test_preferences_never_contain_nul(tmp_path: Path, folder: Path, encoding: str) -> None:
    (folder / "Preferencje.md").write_bytes("Lubię\x00 góry.\r\nI morze.".encode(encoding))
    reader = ProfileReader(tmp_path)
    assert reader.prompt_preferences() == "Lubię góry.\nI morze."
    assert reader.read() == "### Preferencje.md\n\nLubię góry.\nI morze."
