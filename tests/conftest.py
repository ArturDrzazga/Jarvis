"""Wspólna konfiguracja testów."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest_plugins = ["pytester"]


@pytest.fixture(autouse=True)
def private_dir(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Pusty katalog prywatny, żeby testy nie czytały słownika wymowy właściciela."""
    path = tmp_path_factory.mktemp("private")
    monkeypatch.setenv("JARVIS_PRIVATE_DIR", str(path))
    return path
