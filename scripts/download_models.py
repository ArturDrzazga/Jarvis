"""Pobiera polskie głosy Piper do katalogu `models/` (idempotentnie).

Uruchomienie: `uv run python scripts/download_models.py`.
Pliki już pobrane (niepuste) są pomijane, więc skrypt można uruchamiać wielokrotnie.
"""

from __future__ import annotations

import os
import shutil
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[1]
MODELS_DIR = REPO_DIR / "models"

PIPER_VOICES = ("pl_PL-mc_speech-medium", "pl_PL-gosia-medium", "pl_PL-darkman-medium")
PIPER_BASE_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main"
PIPER_FILES = tuple(f"{voice}{ext}" for voice in PIPER_VOICES for ext in (".onnx", ".onnx.json"))
FETCH_TIMEOUT_S = 60

Fetch = Callable[[str, Path], None]


def fetch_url(url: str, dest: Path) -> None:
    """Pobiera `url` do pliku `dest` (nadpisuje go)."""
    with urllib.request.urlopen(url, timeout=FETCH_TIMEOUT_S) as response, dest.open("wb") as out:
        shutil.copyfileobj(response, out)


def piper_dir(models_dir: Path) -> Path:
    """Katalog głosów Piper w `models_dir`."""
    return models_dir / "piper"


def piper_url(file_name: str) -> str:
    """Adres pliku głosu, np. `pl_PL-gosia-medium.onnx` → `…/pl/pl_PL/gosia/medium/…`."""
    locale, speaker, quality = file_name.split(".", 1)[0].split("-")
    language = locale.split("_")[0]
    return f"{PIPER_BASE_URL}/{language}/{locale}/{speaker}/{quality}/{file_name}"


def download_models(models_dir: Path = MODELS_DIR, fetch: Fetch = fetch_url) -> list[Path]:
    """Pobiera brakujące pliki głosów Piper i zwraca ścieżki pobranych plików.

    Plik istniejący i niepusty jest pomijany. Pobieranie idzie do pliku `.part`,
    który po sukcesie zastępuje docelowy, więc przerwane pobranie nie zostawia
    uszkodzonego modelu.
    """
    target = piper_dir(models_dir)
    target.mkdir(parents=True, exist_ok=True)
    downloaded: list[Path] = []
    for name in PIPER_FILES:
        dest = target / name
        if _is_present(dest):
            continue
        _download_file(piper_url(name), dest, fetch)
        downloaded.append(dest)
    return downloaded


def _is_present(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _download_file(url: str, dest: Path, fetch: Fetch) -> None:
    part = dest.with_name(dest.name + ".part")
    try:
        fetch(url, part)
        if not _is_present(part):
            raise OSError(f"pobrany plik jest pusty: {url}")
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)


def main() -> int:
    """Punkt wejścia skryptu; zwraca kod wyjścia."""
    try:
        downloaded = download_models(MODELS_DIR, fetch_url)
    except OSError as exc:
        print(f"Nie udało się pobrać modeli: {exc}", file=sys.stderr)
        return 1
    if downloaded:
        for path in downloaded:
            print(f"Pobrano: {path}")
    else:
        print(f"Modele są już pobrane: {piper_dir(MODELS_DIR)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
