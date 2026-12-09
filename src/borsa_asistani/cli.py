"""Komut satırı arayüzü: `uv run borsa --help`."""

from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Annotated

import typer

from borsa_asistani import __version__
from borsa_asistani.backtest.engine import BacktestConfig, run_backtest
from borsa_asistani.backtest.metrics import summarize
from borsa_asistani.backtest.report import num, pct, write_report
from borsa_asistani.core import clock
from borsa_asistani.core.config import get_settings
from borsa_asistani.core.logger import configure_logging
from borsa_asistani.data.base import DataSourceError
from borsa_asistani.data.bist import BistSource
from borsa_asistani.data.models import Market
from borsa_asistani.data.quality import Severity, check_bars
from borsa_asistani.data.updater import UpdateResult, UpdateStatus, update_many, update_symbol
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import load_instruments, load_sectors, save_instruments
from borsa_asistani.strategies import STRATEGIES, get_strategy
from borsa_asistani.trading.risk import RiskConfig

app = typer.Typer(
    help="BIST üzerinde sanal cüzdanla çalışan kişisel borsa asistanı.",
    no_args_is_help=True,
    add_completion=False,
)
#: Backtest ve sanal portföy için ortak varsayılan risk ayarları
DEFAULT_STOP_ATR = 3.0
DEFAULT_SECTOR_LIMIT = 3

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


def _source(market: Market = Market.BIST) -> BistSource:
    settings = get_settings()
    return BistSource(
        universe=settings.bist_universe, min_interval=settings.request_interval, market=market
    )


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

    benchmark = get_settings().benchmark
    if benchmark:
        typer.echo("Kıyaslama endeksi:")
        _print_result(update_symbol(_source(Market.INDEX), _store(), benchmark, full=full))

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
    for index in store.summary(Market.INDEX):
        typer.echo(f"Endeks {index.symbol}: {index.first} – {index.last} ({index.rows} gün)")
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


# --- borsa strategies / backtest ----------------------------------------------


@app.command()
def strategies() -> None:
    """Kullanılabilir stratejileri listele."""
    for name, cls in sorted(STRATEGIES.items()):
        typer.echo(f"{name:<8} {cls.title}: {cls.description}")


@app.command()
def backtest(
    strategy: Annotated[str, typer.Argument(help="Strateji adı (bkz. borsa strategies)")],
    symbols: Annotated[
        list[str] | None, typer.Argument(help="Hisse kodları. Boşsa depodaki tüm hisseler.")
    ] = None,
    start: Annotated[
        datetime | None, typer.Option(formats=["%Y-%m-%d"], help="Başlangıç (YYYY-AA-GG)")
    ] = None,
    end: Annotated[
        datetime | None, typer.Option(formats=["%Y-%m-%d"], help="Bitiş (YYYY-AA-GG)")
    ] = None,
    cash: Annotated[float | None, typer.Option(help="Başlangıç nakdi (TL)")] = None,
    max_positions: Annotated[int, typer.Option(min=1, help="Aynı anda en fazla pozisyon")] = 10,
    stop_atr: Annotated[
        float, typer.Option(help="Stop-loss: alış fiyatının bu kadar ATR altı")
    ] = DEFAULT_STOP_ATR,
    no_stop: Annotated[bool, typer.Option("--no-stop", help="Stop-loss kullanma")] = False,
    sector_limit: Annotated[
        int | None, typer.Option(help="Aynı sektörden en fazla hisse (sektör verisi gerekir)")
    ] = DEFAULT_SECTOR_LIMIT,
    commission: Annotated[float | None, typer.Option(help="Komisyon oranı, ör. 0.0015")] = None,
    slippage: Annotated[float | None, typer.Option(help="Kayma oranı, ör. 0.001")] = None,
    report: Annotated[Path | None, typer.Option(help="HTML raporun yolu")] = None,
    no_report: Annotated[bool, typer.Option("--no-report", help="HTML rapor üretme")] = False,
) -> None:
    """Bir stratejiyi kayıtlı geçmiş veri üzerinde dene ve rapor üret."""
    settings = get_settings()
    try:
        chosen = get_strategy(strategy)
        config = BacktestConfig(
            initial_cash=cash if cash is not None else float(settings.initial_cash),
            risk=RiskConfig(
                max_positions=max_positions,
                stop_atr=None if no_stop else stop_atr,
                max_per_sector=sector_limit,
            ),
            commission_rate=commission if commission is not None else settings.commission_rate,
            slippage=slippage if slippage is not None else settings.slippage,
            start=start.date() if start else None,
            end=end.date() if end else None,
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc

    store = _store()
    targets = sorted({s.upper() for s in symbols}) if symbols else store.symbols(Market.BIST)
    universe = {s: store.read(Market.BIST, s) for s in targets}
    missing = [s for s, bars in universe.items() if bars.empty]
    if missing:
        typer.echo(f"Verisi olmayan hisseler atlandı: {' '.join(missing)}", err=True)
    universe = {s: bars for s, bars in universe.items() if not bars.empty}
    if not universe:
        typer.echo("Backtest için veri yok. Önce: borsa data update", err=True)
        raise typer.Exit(1)

    bench = store.read(Market.INDEX, settings.benchmark)
    if bench.empty:
        typer.echo(f"{settings.benchmark} verisi yok; kıyaslama olmadan devam ediliyor.", err=True)

    typer.echo(f"{chosen.title}: {len(universe)} hisse üzerinde deneniyor...")
    try:
        result = run_backtest(
            chosen,
            universe,
            config,
            benchmark=bench,
            benchmark_name=settings.benchmark,
            sectors=load_sectors(settings.data_dir),
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    summary = summarize(result)
    s, b, t = summary.strategy, summary.benchmark, summary.trades
    typer.echo(f"Dönem              : {summary.start} – {summary.end}")
    typer.echo(f"Son değer          : {num(result.equity.iloc[-1])} TL")
    for label, mine, theirs in [
        ("Toplam getiri", s.total_return, b.total_return if b else None),
        ("Yıllık getiri", s.cagr, b.cagr if b else None),
        ("En büyük düşüş", s.max_drawdown, b.max_drawdown if b else None),
    ]:
        versus = f"   ({settings.benchmark}: {pct(theirs)})" if theirs is not None else ""
        typer.echo(f"{label:<19}: {pct(mine)}{versus}")
    typer.echo(f"Sharpe (rf=0)      : {num(s.sharpe, 2)}")
    typer.echo(
        f"İşlemler           : {t.count} kapandı, {t.open_count} açık, "
        f"kazanma oranı {pct(t.win_rate, 0)}"
    )

    if not no_report:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = report or settings.data_dir / "reports" / f"backtest-{chosen.name}-{stamp}.html"
        write_report(result, path, title=f"Backtest: {chosen.title}")
        typer.echo(f"Rapor: {path}")


# --- borsa data sectors ---------------------------------------------------------


@data_app.command("sectors")
def data_sectors() -> None:
    """Depodaki hisselerin sektör bilgisini indir (sektör sınırı kuralı için)."""
    store = _store()
    symbols = store.symbols(Market.BIST)
    if not symbols:
        typer.echo("Depo boş. Önce: borsa data update")
        raise typer.Exit(1)
    source = _source()
    instruments = load_instruments(get_settings().data_dir)
    typer.echo(f"{len(symbols)} hissenin sektörü alınıyor (hisse başına birkaç saniye)...")
    failed = []
    for n, symbol in enumerate(symbols, 1):
        try:
            sector = source.fetch_sector(symbol)
        except DataSourceError as exc:
            failed.append(symbol)
            typer.echo(f"  [{n}/{len(symbols)}] {symbol:<8} HATA: {exc}", err=True)
            continue
        instruments.setdefault(symbol, {})["sector"] = sector or ""
        typer.echo(f"  [{n}/{len(symbols)}] {symbol:<8} {sector or '(bilinmiyor)'}")
    path = save_instruments(get_settings().data_dir, instruments)
    counts = Counter(info.get("sector") or "(bilinmiyor)" for info in instruments.values())
    for sector, count in counts.most_common():
        typer.echo(f"  {count:>3}  {sector}")
    typer.echo(f"Kaydedildi: {path}" + (f" · hatalı: {' '.join(failed)}" if failed else ""))
