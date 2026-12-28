"""Wspólna konfiguracja testów."""

from __future__ import annotations

from pathlib import Path

import pytest

from jarvis import guard

pytest_plugins = ["pytester"]


@pytest.fixture(autouse=True)
def private_dir(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Pusty katalog prywatny, żeby testy nie czytały słownika wymowy właściciela."""
    path = tmp_path_factory.mktemp("private")
    monkeypatch.setenv("JARVIS_PRIVATE_DIR", str(path))
    return path


@pytest.fixture(autouse=True)
def claude_settings(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Nieistniejący plik ustawień Claude Code, żeby testy nie czytały katalogu domowego."""
    path = tmp_path_factory.mktemp("claude") / "settings.json"
    monkeypatch.setattr(guard, "claude_settings_file", lambda: path)
    return path
