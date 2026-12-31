"""Testy skryptu `scripts/download_models.py` (bez sieci, pobieranie zamockowane)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from jarvis.config import DEFAULT_TTS_VOICE

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "download_models.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("download_models", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


dm = _load_script()


class FakeFetch:
    """Zapisuje treść zależną od URL i zapamiętuje wywołania."""

    def __init__(self, content: bytes = b"model") -> None:
        self.calls: list[str] = []
        self.content = content

    def __call__(self, url: str, dest: Path) -> None:
        self.calls.append(url)
        dest.write_bytes(self.content + url.encode())


def _expected_urls() -> list[str]:
    return [dm.piper_url(name) for name in dm.PIPER_FILES]


def test_first_run_downloads_polish_piper_voices(tmp_path: Path) -> None:
    fetch = FakeFetch()

    downloaded = dm.download_models(tmp_path, fetch=fetch)

    assert fetch.calls == _expected_urls()
    target = tmp_path / "piper"
    assert downloaded == [target / name for name in dm.PIPER_FILES]
    for name in dm.PIPER_FILES:
        assert (target / name).read_bytes() == b"model" + dm.piper_url(name).encode()
    assert set(dm.PIPER_FILES) == {
        f"pl_PL-{speaker}-medium{ext}"
        for speaker in ("mc_speech", "gosia", "darkman")
        for ext in (".onnx", ".onnx.json")
    }


def test_piper_url_matches_repository_layout() -> None:
    assert dm.piper_url("pl_PL-mc_speech-medium.onnx.json") == (
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/"
        "pl/pl_PL/mc_speech/medium/pl_PL-mc_speech-medium.onnx.json"
    )


def test_default_voice_is_downloaded() -> None:
    assert DEFAULT_TTS_VOICE in dm.PIPER_VOICES


def test_second_run_downloads_nothing(tmp_path: Path) -> None:
    dm.download_models(tmp_path, fetch=FakeFetch())
    before = {p: p.read_bytes() for p in (tmp_path / "piper").iterdir()}
    fetch = FakeFetch(content=b"other")

    downloaded = dm.download_models(tmp_path, fetch=fetch)

    assert downloaded == []
    assert fetch.calls == []
    assert {p: p.read_bytes() for p in (tmp_path / "piper").iterdir()} == before


def test_only_missing_file_is_downloaded(tmp_path: Path) -> None:
    dm.download_models(tmp_path, fetch=FakeFetch())
    missing = tmp_path / "piper" / dm.PIPER_FILES[1]
    missing.unlink()
    fetch = FakeFetch()

    downloaded = dm.download_models(tmp_path, fetch=fetch)

    assert downloaded == [missing]
    assert fetch.calls == [dm.piper_url(dm.PIPER_FILES[1])]


def test_empty_file_is_downloaded_again(tmp_path: Path) -> None:
    target = tmp_path / "piper"
    target.mkdir()
    empty = target / dm.PIPER_FILES[0]
    empty.write_bytes(b"")
    fetch = FakeFetch()

    dm.download_models(tmp_path, fetch=fetch)

    assert fetch.calls == _expected_urls()
    assert empty.stat().st_size > 0


def test_failed_fetch_leaves_no_file_and_next_run_retries(tmp_path: Path) -> None:
    def broken(url: str, dest: Path) -> None:
        dest.write_bytes(b"polowa")
        raise OSError("przerwane połączenie")

    with pytest.raises(OSError, match="przerwane"):
        dm.download_models(tmp_path, fetch=broken)

    assert list((tmp_path / "piper").iterdir()) == []

    fetch = FakeFetch()
    dm.download_models(tmp_path, fetch=fetch)
    assert fetch.calls == _expected_urls()


def test_empty_download_is_rejected(tmp_path: Path) -> None:
    def empty(url: str, dest: Path) -> None:
        dest.write_bytes(b"")

    with pytest.raises(OSError, match="pusty"):
        dm.download_models(tmp_path, fetch=empty)

    assert list((tmp_path / "piper").iterdir()) == []


def test_main_reports_downloads_and_idempotent_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fetch = FakeFetch()
    monkeypatch.setattr(dm, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(dm, "fetch_url", fetch)

    assert dm.main() == 0
    assert capsys.readouterr().out.count("Pobrano:") == 6

    assert dm.main() == 0
    assert "Modele są już pobrane" in capsys.readouterr().out
    assert len(fetch.calls) == 6


def test_main_reports_error_in_polish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def offline(url: str, dest: Path) -> None:
        raise OSError("brak sieci")

    monkeypatch.setattr(dm, "MODELS_DIR", tmp_path)
    monkeypatch.setattr(dm, "fetch_url", offline)

    assert dm.main() == 1
    assert "Nie udało się pobrać modeli: brak sieci" in capsys.readouterr().err


def test_fetch_url_writes_response_to_file(tmp_path: Path) -> None:
    source = tmp_path / "source.bin"
    source.write_bytes(b"dane modelu")
    dest = tmp_path / "dest.bin"

    dm.fetch_url(source.as_uri(), dest)

    assert dest.read_bytes() == b"dane modelu"


def test_models_dir_is_gitignored() -> None:
    gitignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text(encoding="utf-8")
    assert "models/" in gitignore.splitlines()
    assert dm.MODELS_DIR == Path(__file__).resolve().parents[1] / "models"
