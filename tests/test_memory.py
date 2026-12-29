"""Testy pamięci Jarvisa: zapis, wyszukiwanie i ograniczenie folderów."""

from datetime import datetime
from pathlib import Path

import pytest

from jarvis.memory import (
    FRAGMENT_CHARS,
    MAX_FRAGMENTS,
    MONTHLY_REPORTS_DIR,
    RECALL_DIRS,
    Memory,
)
from jarvis.report_base import MONTHLY_DIR, REPORTS_DIR
from jarvis.secret_filter import SecretFilter

MEMORY_PATH = "50 Agenci/Jarvis/pamiec.md"


@pytest.fixture
def memory(tmp_path: Path) -> Memory:
    return Memory(tmp_path, clock=lambda: datetime(2026, 12, 29, 10, 30))


def write(vault: Path, name: str, text: str) -> None:
    path = vault / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")


def sources(memory: Memory, query: str) -> list[str]:
    return [fragment.source for fragment in memory.recall(query)]


def test_remember_creates_file_and_appends(memory: Memory, tmp_path: Path) -> None:
    assert memory.remember("Lubię góry.") == "- 2026-12-29: Lubię góry."
    memory.remember("Pierwsza linia\r\n\n# druga")
    assert (tmp_path / MEMORY_PATH).read_bytes().decode("utf-8") == (
        "# Pamięć Jarvisa\n\n- 2026-12-29: Lubię góry.\n- 2026-12-29: Pierwsza linia # druga\n"
    )
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == [tmp_path / MEMORY_PATH]


def test_remember_keeps_manual_edits(memory: Memory, tmp_path: Path) -> None:
    write(tmp_path, MEMORY_PATH, "Mój dopisek\r\nbez końca linii")
    memory.remember("Nowe")
    assert (tmp_path / MEMORY_PATH).read_bytes().decode("utf-8") == (
        "Mój dopisek\r\nbez końca linii\n- 2026-12-29: Nowe\n"
    )


@pytest.mark.parametrize("text", ["Hasło: abc12345", "Zapisz\nTEST_TOKEN=abc123", "Kod to Sezam7"])
def test_remember_refuses_secrets(tmp_path: Path, text: str) -> None:
    memory = Memory(tmp_path, SecretFilter(["Sezam7"]))
    with pytest.raises(ValueError, match="hasło lub klucz"):
        memory.remember(text)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("folder", RECALL_DIRS)
def test_recall_reads_allowed_folders(memory: Memory, tmp_path: Path, folder: str) -> None:
    write(tmp_path, f"{folder}/A.md", "Wyprawa w Tatry")
    write(tmp_path, f"{folder}/pod/B.md", "Wyprawa w Tatry")
    assert sorted(sources(memory, "tatry")) == [f"{folder}/A.md", f"{folder}/pod/B.md"]


@pytest.mark.parametrize(
    "name",
    [
        "Tatry.md",
        "00 Inbox/P-0001.md",
        "20 Zadania/Aktywne/T-0001.md",
        "30 Raporty/Dzienne/2026-12-29.md",
        "50 Agenci/Friday/raport.md",
        "50 Agenci/Jarvis2/x.md",
        "90 Szablony/decyzja.md",
        "40 Decyzje/.trash/stara.md",
        "40 Decyzje/plik.txt",
    ],
)
def test_recall_ignores_other_files(memory: Memory, tmp_path: Path, name: str) -> None:
    write(tmp_path, name, "Wyprawa w Tatry")
    assert memory.recall("tatry") == []


def test_monthly_folder_matches_reports() -> None:
    assert f"{REPORTS_DIR}/{MONTHLY_DIR}" == MONTHLY_REPORTS_DIR


def test_recall_does_not_create_folders(memory: Memory, tmp_path: Path) -> None:
    assert memory.recall("tatry") == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("query", ["kawa", "KAWĘ", "kawy", "zolta", "Żółtą filiżankę"])
def test_recall_ignores_case_accents_and_endings(
    memory: Memory, tmp_path: Path, query: str
) -> None:
    write(tmp_path, "10 Profil/O mnie.md", "Piję kawę z żółtej filiżanki.")
    assert sources(memory, query) == ["10 Profil/O mnie.md"]


def test_recall_ranks_better_match_first(memory: Memory, tmp_path: Path) -> None:
    write(tmp_path, "50 Agenci/Jarvis/a.md", "Backup robię na dysku.")
    write(tmp_path, "40 Decyzje/b.md", "Backup bazy danych co noc.")
    write(tmp_path, "10 Profil/c.md", "Nic na ten temat.")
    assert sources(memory, "backup bazy") == ["40 Decyzje/b.md", "50 Agenci/Jarvis/a.md"]


def test_recall_finds_file_name(memory: Memory, tmp_path: Path) -> None:
    write(tmp_path, "40 Decyzje/2026-12-29 Telegram.md", "Wybieramy bota.")
    assert sources(memory, "telegram") == ["40 Decyzje/2026-12-29 Telegram.md"]


def test_recall_returns_few_short_fragments_newest_first(memory: Memory, tmp_path: Path) -> None:
    lines = [f"- wpis {number:03d} o rowerze {'x' * 200}" for number in range(100)]
    write(tmp_path, MEMORY_PATH, "\n".join([*lines, "rower " * 500]))
    fragments = memory.recall("rower")
    assert len(fragments) == MAX_FRAGMENTS
    assert all(len(fragment.text) <= FRAGMENT_CHARS for fragment in fragments)
    write(tmp_path, MEMORY_PATH, "\n".join(lines))
    assert "wpis 099" in memory.recall("rower")[0].text


@pytest.mark.parametrize("query", ["", " ?! "])
def test_recall_requires_words(memory: Memory, query: str) -> None:
    with pytest.raises(ValueError, match="słowa"):
        memory.recall(query)


def test_recall_accepts_only_short_words(memory: Memory, tmp_path: Path) -> None:
    write(tmp_path, "40 Decyzje/a.md", "Bez AI.")
    assert sources(memory, "AI") == ["40 Decyzje/a.md"]
