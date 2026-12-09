"""Komut satırı arayüzü: `uv run borsa --help`."""

from typing import Annotated

import typer

from borsa_asistani import __version__
from borsa_asistani.core import clock
from borsa_asistani.core.config import get_settings
from borsa_asistani.core.logger import configure_logging

app = typer.Typer(
    help="BIST üzerinde sanal cüzdanla çalışan kişisel borsa asistanı.",
    no_args_is_help=True,
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"borsa-asistani {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version", "-V", help="Sürümü göster.", callback=_version_callback, is_eager=True
        ),
    ] = False,
) -> None:
    configure_logging(get_settings().log_level)


@app.command()
def status() -> None:
    """BIST saatini ve seans durumunu göster."""
    current = clock.now()
    state = "AÇIK" if clock.is_session_open(current) else "KAPALI"
    typer.echo(f"İstanbul saati : {current:%Y-%m-%d %H:%M:%S}")
    typer.echo(f"Seans          : {state}")


@app.command()
def config() -> None:
    """Geçerli ayarları göster (gizli bilgiler maskelenir)."""
    settings = get_settings()
    for name, value in settings.model_dump().items():
        typer.echo(f"{name:<20}: {'(boş)' if value is None else value}")
