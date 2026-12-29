"""Testy odczytu gotowych raportów: lista, treść i brak wyjścia poza `30 Raporty/`."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jarvis.api import TOKEN_HEADER, build_app
from jarvis.config import load_settings
from jarvis.report_archive import ReportArchive, ReportNotFoundError

AUTH = {TOKEN_HEADER: "token"}
OUTSIDE = "Notatka spoza raportów"


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """Vault z raportami i notatkami, których endpoint nie może pokazać."""
    vault = tmp_path / "vault"
    files = {
        "30 Raporty/Dzienne/2026-12-28.md": "# Raport dzienny 2026-12-28\n\n<b>Żółw</b>\n",
        "30 Raporty/Dzienne/2026-12-29.md": "# Raport dzienny 2026-12-29\n",
        "30 Raporty/Dzienne/notatka.md": OUTSIDE,
        "30 Raporty/Dzienne/.2026-12-29.md.tmp": OUTSIDE,
        "30 Raporty/Miesięczne/2026-11.md": "---\ndni: [01-abc]\n---\n\n# Raport miesięczny\n",
        "30 Raporty/2026-12-27.md": OUTSIDE,
        "10 Profil/2026-12-26.md": OUTSIDE,
        "2026-12-25.md": OUTSIDE,
    }
    for name, text in files.items():
        path = vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return vault


@pytest.fixture
def client(vault: Path, tmp_path: Path) -> TestClient:
    env = {
        "JARVIS_LOCAL_TOKEN": "token",
        "JARVIS_VAULT_DIR": str(vault),
        "JARVIS_LOG_DIR": str(tmp_path / "logs"),
    }
    return TestClient(build_app(load_settings(env, env_file=None)))


def _link_dir(link: Path, target: Path) -> None:
    """Dowiązanie do folderu; w Windows złącze, bo nie wymaga uprawnień."""
    if sys.platform == "win32":
        command = ["cmd", "/c", "mklink", "/J", str(link), str(target)]
        subprocess.run(command, check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def test_list_has_only_reports_from_newest(client: TestClient) -> None:
    assert client.get("/reports", headers=AUTH).json() == {
        "daily": ["2026-12-29", "2026-12-28"],
        "monthly": ["2026-11"],
    }


def test_missing_folder_gives_empty_list(tmp_path: Path) -> None:
    assert ReportArchive(tmp_path / "brak").list() == {"daily": [], "monthly": []}
    assert not (tmp_path / "brak").exists()


def test_daily_report_is_returned_as_text(client: TestClient) -> None:
    response = client.get("/reports/daily/2026-12-28", headers=AUTH)
    assert response.json() == {"text": "# Raport dzienny 2026-12-28\n\n<b>Żółw</b>"}


def test_monthly_report_has_no_frontmatter(client: TestClient) -> None:
    response = client.get("/reports/monthly/2026-11", headers=AUTH)
    assert response.json() == {"text": "# Raport miesięczny"}


@pytest.mark.parametrize(
    "path",
    [
        "daily/2026-12-01",
        "daily/2026-11",
        "daily/notatka",
        "daily/2026-12-29.md",
        "daily/..%2F2026-12-27",
        "daily/..%5C2026-12-27",
        "daily/..%5C..%5C2026-12-25",
        "daily/..%5C..%5C10%20Profil%5C2026-12-26",
        "daily/%2E%2E/2026-12-27",
        "daily/C:%5CWindows%5Cwin.ini",
        "daily/2026-12-29%00",
        "daily/2026-12-29%0A",
        "%2E%2E/2026-12-25",
        "Dzienne/2026-12-29",
        "inne/2026-12-29",
    ],
)
def test_other_paths_are_404(client: TestClient, path: str) -> None:
    response = client.get(f"/reports/{path}", headers=AUTH)
    assert response.status_code == 404
    assert OUTSIDE not in response.text


@pytest.mark.parametrize(
    ("kind", "name"),
    [
        ("daily", "../2026-12-27"),
        ("daily", "..\\2026-12-27"),
        ("daily", "../../10 Profil/2026-12-26"),
        ("daily", "2026-12-29\n"),
        ("daily", "٢٠٢٦-١٢-٢٩"),
        ("..", "2026-12-25"),
    ],
)
def test_archive_itself_rejects_paths(vault: Path, kind: str, name: str) -> None:
    """Bez HTTP, które część takich adresów normalizuje wcześniej."""
    with pytest.raises(ReportNotFoundError):
        ReportArchive(vault).read(kind, name)


def test_absolute_path_is_rejected(vault: Path) -> None:
    with pytest.raises(ReportNotFoundError):
        ReportArchive(vault).read("daily", str(vault / "2026-12-25"))


def test_link_outside_reports_is_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "poza"
    outside.mkdir()
    (outside / "2026-12-29.md").write_text(OUTSIDE, encoding="utf-8")
    reports = tmp_path / "vault" / "30 Raporty"
    reports.mkdir(parents=True)
    _link_dir(reports / "Dzienne", outside)
    archive = ReportArchive(tmp_path / "vault")
    assert archive.list()["daily"] == []
    with pytest.raises(ReportNotFoundError):
        archive.read("daily", "2026-12-29")


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE", "POST"])
def test_report_address_is_read_only(client: TestClient, vault: Path, method: str) -> None:
    path = vault / "30 Raporty/Dzienne/2026-12-29.md"
    before = path.read_bytes()
    response = client.request(method, "/reports/daily/2026-12-29", json={}, headers=AUTH)
    assert response.status_code == 405
    assert path.read_bytes() == before
