"""Komut satırı arayüzü: `uv run borsa --help`."""

from typing import Annotated

import typer

from borsa_asistani import __version__
from borsa_asistani.core import clock
from borsa_asistani.core.config import get_settings
from borsa_asistani.core.logger import configure_logging
from borsa_asistani.data.base import DataSourceError
from borsa_asistani.data.bist import BistSource
from borsa_asistani.data.models import Market
from borsa_asistani.data.quality import Severity, check_bars
from borsa_asistani.data.updater import UpdateResult, UpdateStatus, update_many
from borsa_asistani.storage.bars import BarStore

app = typer.Typer(
    help="BIST üzerinde sanal cüzdanla çalışan kişisel borsa asistanı.",
    no_args_is_help=True,
    add_completion=False,
)
data_app = typer.Typer(help="Fiyat verisini indir, güncelle ve denetle.", no_args_is_help=True)
app.add_typer(data_app, name="data")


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
    day = current.date()
    if clock.is_session_open(current):
        state = "AÇIK"
    elif name := clock.holiday_name(day):
        state = f"KAPALI (tatil: {name})"
    else:
        state = "KAPALI"
    typer.echo(f"İstanbul saati : {current:%Y-%m-%d %H:%M:%S}")
    typer.echo(f"Seans          : {state}")
    typer.echo(f"Kapanış        : {clock.session_close(day):%H:%M}")
    typer.echo(f"Son kesin gün  : {clock.last_completed_session(current)}")


@app.command()
def config() -> None:
    """Geçerli ayarları göster (gizli bilgiler maskelenir)."""
    settings = get_settings()
    for name, value in settings.model_dump().items():
        typer.echo(f"{name:<20}: {'(boş)' if value is None else value}")


# --- borsa data ---------------------------------------------------------------


def _store() -> BarStore:
    return BarStore(get_settings().data_dir)


def _source() -> BistSource:
    settings = get_settings()
    return BistSource(universe=settings.bist_universe, min_interval=settings.request_interval)


def _print_result(result: UpdateResult) -> None:
    if result.status is UpdateStatus.FAILED:
        typer.echo(f"  {result.symbol:<8} HATA: {result.error}", err=True)
    else:
        extra = f"+{result.added}" if result.added else ""
        typer.echo(
            f"  {result.symbol:<8} {result.status:<18} {extra:>6}  "
            f"toplam {result.total:>5}  son {result.last}"
        )


@data_app.command("update")
def data_update(
    symbols: Annotated[
        list[str] | None,
        typer.Argument(help="Hisse kodları (ör. THYAO ASELS). Boşsa endeksin tamamı."),
    ] = None,
    full: Annotated[
        bool, typer.Option("--full", help="Kayıtlı veriyi yok sayıp tüm geçmişi indir.")
    ] = False,
) -> None:
    """Fiyatları indir; kayıtlı hisselerde kaldığı yerden devam et."""
    source = _source()
    if symbols:
        targets = sorted({symbol.upper() for symbol in symbols})
    else:
        try:
            targets = [instrument.symbol for instrument in source.list_instruments()]
        except DataSourceError as exc:
            typer.echo(f"Hisse listesi alınamadı: {exc}", err=True)
            raise typer.Exit(1) from exc

    typer.echo(f"{len(targets)} hisse güncelleniyor (kaynak: {source.name})...")
    results = update_many(source, _store(), targets, full=full, on_result=_print_result)

    failed = [r.symbol for r in results if r.status is UpdateStatus.FAILED]
    added = sum(r.added for r in results if r.status is not UpdateStatus.FAILED)
    typer.echo(f"Bitti: {len(results) - len(failed)} başarılı, {len(failed)} hatalı, +{added} gün.")
    if failed:
        typer.echo(f"Hatalı: {' '.join(failed)}", err=True)
        if len(failed) == len(results):
            raise typer.Exit(1)


@data_app.command("status")
def data_status() -> None:
    """Depoda hangi hisselerin hangi tarihler arasında verisi var?"""
    store = _store()
    series = store.summary(Market.BIST)
    if not series:
        typer.echo(f"Depo boş ({store.root}). Önce: borsa data update")
        return

    expected = clock.last_completed_session()
    stale = [s for s in series if s.last < expected]
    typer.echo(f"Depo: {store.root}")
    typer.echo(f"{'HİSSE':<8} {'İLK':<10} {'SON':<10} {'GÜN':>6}")
    for s in series:
        mark = "  (güncel değil)" if s.last < expected else ""
        typer.echo(f"{s.symbol:<8} {s.first} {s.last} {s.rows:>6}{mark}")
    typer.echo(
        f"Toplam {len(series)} hisse, {sum(s.rows for s in series)} gün. "
        f"Beklenen son gün: {expected}. Güncel olmayan: {len(stale)}."
    )


@data_app.command("show")
def data_show(
    symbol: Annotated[str, typer.Argument(help="Hisse kodu, ör. THYAO")],
    days: Annotated[int, typer.Option("--days", "-n", min=1, help="Kaç gün gösterilsin")] = 10,
) -> None:
    """Bir hissenin son günlerini göster."""
    bars = _store().read(Market.BIST, symbol.upper())
    if bars.empty:
        typer.echo(f"{symbol.upper()} için kayıt yok. Önce: borsa data update {symbol.upper()}")
        raise typer.Exit(1)
    table = bars.tail(days).copy()
    table["date"] = table["date"].dt.date
    typer.echo(table.to_string(index=False))


@data_app.command("check")
def data_check(
    symbols: Annotated[
        list[str] | None, typer.Argument(help="Hisse kodları. Boşsa depodaki tüm hisseler.")
    ] = None,
) -> None:
    """Kayıtlı verinin kalitesini denetle (eksik gün, sıçrama, güncellik...)."""
    store = _store()
    targets = sorted({s.upper() for s in symbols}) if symbols else store.symbols(Market.BIST)
    if not targets:
        typer.echo("Denetlenecek veri yok. Önce: borsa data update")
        return

    expected = clock.last_completed_session()
    errors = warnings = 0
    for symbol in targets:
        issues = check_bars(store.read(Market.BIST, symbol), expected_last=expected)
        for issue in issues:
            sample = ", ".join(str(day) for day in issue.dates[:3])
            more = f" (+{len(issue.dates) - 3})" if len(issue.dates) > 3 else ""
            suffix = f": {sample}{more}" if sample else ""
            typer.echo(f"  {symbol:<8} [{issue.severity}] {issue.message}{suffix}")
            if issue.severity is Severity.ERROR:
                errors += 1
            else:
                warnings += 1
    typer.echo(f"{len(targets)} hisse denetlendi: {errors} hata, {warnings} uyarı.")
    if errors:
        raise typer.Exit(1)
