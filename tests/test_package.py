"""Testy szkieletu pakietu i konfiguracji pytest."""

import tomllib
from pathlib import Path

import pytest

import jarvis

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_package_imports() -> None:
    assert isinstance(jarvis.__version__, str)
    assert jarvis.__version__


def _pytest_ini_from_pyproject() -> str:
    """Build a pytest.ini equivalent of [tool.pytest.ini_options] (addopts and markers)."""
    options = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"]["pytest"]["ini_options"]
    addopts = " ".join(f'"{arg}"' if " " in arg else arg for arg in options["addopts"])
    markers = "\n".join(f"    {marker}" for marker in options["markers"])
    return f"[pytest]\naddopts = {addopts}\nmarkers =\n{markers}\n"


def test_live_and_slow_markers_skipped_by_default(pytester: pytest.Pytester) -> None:
    pytester.makefile(".ini", pytest=_pytest_ini_from_pyproject())
    pytester.makepyfile(
        """
        import pytest

        def test_regular():
            pass

        @pytest.mark.live
        def test_live():
            raise AssertionError("live should not run by default")

        @pytest.mark.slow
        def test_slow():
            raise AssertionError("slow should not run by default")
        """
    )
    result = pytester.runpytest()
    result.assert_outcomes(passed=1, deselected=2)


def test_live_marker_can_be_selected_explicitly(pytester: pytest.Pytester) -> None:
    pytester.makefile(".ini", pytest=_pytest_ini_from_pyproject())
    pytester.makepyfile(
        """
        import pytest

        def test_regular():
            pass

        @pytest.mark.live
        def test_live():
            pass
        """
    )
    result = pytester.runpytest("-m", "live")
    result.assert_outcomes(passed=1, deselected=1)
