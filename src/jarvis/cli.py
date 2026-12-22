"""Wiersz poleceń `jarvis`."""

from __future__ import annotations

import typer

app = typer.Typer(help="Jarvis — lokalny asystent.", no_args_is_help=True)


@app.callback()
def main() -> None:
    """Jarvis — lokalny asystent."""


@app.command()
def serve() -> None:
    """Uruchom usługę Jarvisa na 127.0.0.1."""
    from jarvis.api import serve as run_service  # import tu: CLI nie ładuje silnika

    run_service()
