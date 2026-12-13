"""Komut satırı arayüzü: `uv run borsa --help`."""

import asyncio
import logging
from collections import Counter
from datetime import datetime, time
from pathlib import Path
from typing import Annotated

import typer

from borsa_asistani import version_text
from borsa_asistani.backtest.engine import BacktestConfig, run_backtest
from borsa_asistani.backtest.metrics import summarize
from borsa_asistani.backtest.report import num, pct, write_report
from borsa_asistani.core import clock
from borsa_asistani.core.config import get_settings
from borsa_asistani.core.logger import configure_logging
from borsa_asistani.core.markets import parse_market, spec
from borsa_asistani.data.base import DataSource, DataSourceError
from borsa_asistani.data.bist import BistSource
from borsa_asistani.data.models import Market
from borsa_asistani.data.quality import Severity, check_bars
from borsa_asistani.data.updater import UpdateResult, UpdateStatus, update_many, update_symbol
from borsa_asistani.portfolio.db import db_path, open_db
from borsa_asistani.portfolio.manager import (
    PortfolioError,
    SessionReport,
    create_portfolio,
    equity_of,
    get_portfolio,
    list_portfolios,
    run_portfolio,
)
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import (
    load_instruments,
    load_sectors,
    merge_instruments,
    save_instruments,
)
from borsa_asistani.strategies import STRATEGIES, get_strategy
from borsa_asistani.trading.risk import RiskConfig

app = typer.Typer(
    help="BIST üzerinde sanal cüzdanla çalışan kişisel borsa asistanı.",
    no_args_is_help=True,
    add_completion=False,
)
#: Backtest ve sanal portföy için ortak varsayılan risk ayarları. 2014-2026 BIST 100
#: denemesinde ATR stop'u trend stratejisinin getirisini her ayarda düşürdü (çıkışı zaten
#: strateji yapıyor), sektör sınırı 3 ise iyileştirdi; bu yüzden stop isteğe bağlı.
DEFAULT_STOP_ATR = None
DEFAULT_SECTOR_LIMIT = 3

data_app = typer.Typer(help="Fiyat verisini indir, güncelle ve denetle.", no_args_is_help=True)
app.add_typer(data_app, name="data")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"borsa-asistani {version_text()}")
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


def _parse_market_option(value: str | Market) -> Market:
    try:
        return value if isinstance(value, Market) else parse_market(value)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


MarketOption = Annotated[
    str,
    typer.Option("--market", "-m", help="Piyasa: BIST veya ABD", callback=_parse_market_option),
]


def _source(market: Market = Market.BIST, *, benchmark: bool = False) -> DataSource:
    """Piyasanın veri kaynağı; `benchmark=True` ise kıyaslama serisi için (ENDEKS klasörü)."""
    settings = get_settings()
    config = settings.market_config(market)
    stored_as = Market.INDEX if benchmark else market
    if market is Market.US:
        from borsa_asistani.data.us import UsSource

        return UsSource(
            universe=config.universe, min_interval=settings.request_interval, market=stored_as
        )
    return BistSource(
        universe=config.universe, min_interval=settings.request_interval, market=stored_as
    )


def _update_benchmark(market: Market, store: BarStore, full: bool = False) -> UpdateResult:
    name = get_settings().market_config(market).benchmark
    return update_symbol(_source(market, benchmark=True), store, name, full=full)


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
    market: MarketOption = "BIST",
) -> None:
    """Fiyatları indir; kayıtlı hisselerde kaldığı yerden devam et."""
    source = _source(market)
    if symbols:
        targets = sorted({symbol.upper() for symbol in symbols})
    else:
        try:
            instruments = source.list_instruments()
        except DataSourceError as exc:
            typer.echo(f"Hisse listesi alınamadı: {exc}", err=True)
            raise typer.Exit(1) from exc
        targets = [instrument.symbol for instrument in instruments]
        merge_instruments(get_settings().data_dir, instruments, market)

    title = spec(market).title
    typer.echo(f"{title}: {len(targets)} hisse güncelleniyor (kaynak: {source.name})...")
    results = update_many(source, _store(), targets, full=full, on_result=_print_result)

    failed = [r.symbol for r in results if r.status is UpdateStatus.FAILED]
    added = sum(r.added for r in results if r.status is not UpdateStatus.FAILED)
    typer.echo(f"Bitti: {len(results) - len(failed)} başarılı, {len(failed)} hatalı, +{added} gün.")

    if get_settings().market_config(market).benchmark:
        typer.echo("Kıyaslama:")
        _print_result(_update_benchmark(market, _store(), full=full))

    if failed:
        typer.echo(f"Hatalı: {' '.join(failed)}", err=True)
        if len(failed) == len(results):
            raise typer.Exit(1)


@data_app.command("status")
def data_status(market: MarketOption = "BIST") -> None:
    """Depoda hangi hisselerin hangi tarihler arasında verisi var?"""
    store = _store()
    series = store.summary(market)
    if not series:
        typer.echo(f"{market} deposu boş ({store.root}). Önce: borsa data update -m {market}")
        return

    expected = spec(market).calendar.last_completed_session()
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
    market: MarketOption = "BIST",
) -> None:
    """Bir hissenin son günlerini göster."""
    bars = _store().read(market, symbol.upper())
    if bars.empty:
        typer.echo(
            f"{symbol.upper()} için {market} kaydı yok. "
            f"Önce: borsa data update -m {market} {symbol.upper()}"
        )
        raise typer.Exit(1)
    table = bars.tail(days).copy()
    table["date"] = table["date"].dt.date
    typer.echo(table.to_string(index=False))


@data_app.command("check")
def data_check(
    symbols: Annotated[
        list[str] | None, typer.Argument(help="Hisse kodları. Boşsa depodaki tüm hisseler.")
    ] = None,
    market: MarketOption = "BIST",
) -> None:
    """Kayıtlı verinin kalitesini denetle (eksik gün, sıçrama, güncellik...)."""
    store = _store()
    targets = sorted({s.upper() for s in symbols}) if symbols else store.symbols(market)
    if not targets:
        typer.echo(f"Denetlenecek veri yok. Önce: borsa data update -m {market}")
        return

    calendar = spec(market).calendar
    expected = calendar.last_completed_session()
    errors = warnings = 0
    for symbol in targets:
        issues = check_bars(store.read(market, symbol), expected_last=expected, calendar=calendar)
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
        float | None,
        typer.Option(help="Stop-loss: alış fiyatının bu kadar ATR altı (ör. 3); varsayılan yok"),
    ] = DEFAULT_STOP_ATR,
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
                stop_atr=stop_atr,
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
def data_sectors(market: MarketOption = "BIST") -> None:
    """Depodaki hisselerin sektör bilgisini indir (sektör sınırı kuralı için)."""
    store = _store()
    symbols = store.symbols(market)
    if not symbols:
        typer.echo(f"{market} deposu boş. Önce: borsa data update -m {market}")
        raise typer.Exit(1)
    source = _source(market)
    instruments = load_instruments(get_settings().data_dir, market)
    pace = "hisse başına birkaç saniye" if market is Market.BIST else "hisse listesinden"
    typer.echo(f"{len(symbols)} hissenin sektörü alınıyor ({pace})...")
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
    path = save_instruments(get_settings().data_dir, instruments, market)
    counts = Counter(info.get("sector") or "(bilinmiyor)" for info in instruments.values())
    for sector, count in counts.most_common():
        typer.echo(f"  {count:>3}  {sector}")
    typer.echo(f"Kaydedildi: {path}" + (f" · hatalı: {' '.join(failed)}" if failed else ""))


# --- borsa portfolio --------------------------------------------------------------

portfolio_app = typer.Typer(help="Sanal cüzdanları (paper trading) yönet.", no_args_is_help=True)
app.add_typer(portfolio_app, name="portfolio")


def _db():
    return open_db(db_path(get_settings().data_dir))()


def _require(db, name: str):
    portfolio = get_portfolio(db, name)
    if portfolio is None:
        typer.echo(f"'{name}' adında portföy yok. Mevcutlar: borsa portfolio list", err=True)
        raise typer.Exit(1)
    return portfolio


@portfolio_app.command("create")
def portfolio_create(
    name: Annotated[str, typer.Argument(help="Portföy adı, ör. trend")],
    strategy: Annotated[str, typer.Option(help="Strateji (bkz. borsa strategies)")],
    cash: Annotated[float | None, typer.Option(help="Başlangıç nakdi (TL)")] = None,
    max_positions: Annotated[int, typer.Option(min=1, help="En fazla pozisyon")] = 10,
    stop_atr: Annotated[
        float | None,
        typer.Option(help="Stop-loss: alış fiyatının bu kadar ATR altı (ör. 3); varsayılan yok"),
    ] = DEFAULT_STOP_ATR,
    sector_limit: Annotated[
        int | None, typer.Option(help="Sektör başına en fazla hisse (sektör verisi gerekir)")
    ] = DEFAULT_SECTOR_LIMIT,
) -> None:
    """Yeni bir sanal portföy oluştur."""
    settings = get_settings()
    try:
        risk = RiskConfig(
            max_positions=max_positions,
            stop_atr=stop_atr,
            max_per_sector=sector_limit,
        )
        with _db() as db:
            portfolio = create_portfolio(
                db,
                name=name,
                strategy=strategy.lower(),
                initial_cash=cash if cash is not None else float(settings.initial_cash),
                risk=risk,
                commission_rate=settings.commission_rate,
                slippage=settings.slippage,
            )
    except (ValueError, PortfolioError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    typer.echo(
        f"'{portfolio.name}' oluşturuldu: {portfolio.strategy}, {num(portfolio.initial_cash)} TL. "
        "İlk emirler için: borsa run"
    )


@portfolio_app.command("list")
def portfolio_list() -> None:
    """Tüm portföylerin özeti."""
    with _db() as db:
        portfolios = list_portfolios(db)
        if not portfolios:
            typer.echo("Henüz portföy yok. Oluşturmak için: borsa portfolio create")
            return
        typer.echo(f"{'AD':<14}{'STRATEJİ':<10}{'DEĞER (TL)':>14}{'GETİRİ':>10}  POZ  SON GÜN")
        for p in portfolios:
            equity = equity_of(p)
            change = pct(equity / p.initial_cash - 1)
            typer.echo(
                f"{p.name:<14}{p.strategy:<10}{num(equity):>14}{change:>10}  "
                f"{len(p.positions):>3}  {p.last_session or '-'}"
            )


@portfolio_app.command("show")
def portfolio_show(name: Annotated[str, typer.Argument(help="Portföy adı")]) -> None:
    """Pozisyonlar, bekleyen emirler ve son işlemler."""
    with _db() as db:
        p = _require(db, name)
        equity = equity_of(p)
        typer.echo(f"{p.name} · {p.strategy} · son işlenen gün: {p.last_session or '-'}")
        typer.echo(
            f"Değer {num(equity)} TL ({pct(equity / p.initial_cash - 1)}) · "
            f"nakit {num(p.cash)} TL · risk: {p.risk}"
        )
        typer.echo("\nPozisyonlar:")
        if not p.positions:
            typer.echo("  (yok)")
        for pos in p.positions:
            change = pos.mark_price / pos.entry_price - 1
            stop = f"{pos.stop_price:.2f}" if pos.stop_price else "-"
            typer.echo(
                f"  {pos.symbol:<8} {pos.shares:>7} lot  alış {pos.entry_price:>9.2f} "
                f"({pos.entry_date})  son {pos.mark_price:>9.2f}  {pct(change):>8}  stop {stop}"
            )
        typer.echo("\nBekleyen emirler (sonraki açılışta):")
        if not p.pending_orders:
            typer.echo("  (yok)")
        for order in p.pending_orders:
            budget = f" ~{num(order.budget)} TL" if order.budget else ""
            typer.echo(f"  {order.side:<6} {order.symbol:<8}{budget}")
        typer.echo("\nSon işlemler:")
        if not p.trades:
            typer.echo("  (yok)")
        for t in p.trades[-10:]:
            typer.echo(
                f"  {t.symbol:<8} {t.entry_date} → {t.exit_date}  {num(t.pnl):>10} TL "
                f"{pct(t.return_pct):>8}  ({t.reason})"
            )


@portfolio_app.command("delete")
def portfolio_delete(
    name: Annotated[str, typer.Argument(help="Portföy adı")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Onay sorma")] = False,
) -> None:
    """Portföyü ve tüm geçmişini sil."""
    with _db() as db:
        portfolio = _require(db, name)
        if not yes:
            typer.confirm(f"'{name}' ve tüm geçmişi silinsin mi?", abort=True)
        db.delete(portfolio)
        db.commit()
    typer.echo(f"'{name}' silindi.")


# --- borsa run / scheduler ----------------------------------------------------------


def _print_session(report: SessionReport) -> None:
    typer.echo(f"  [{report.portfolio}] {report.session} · değer {num(report.equity)} TL")
    for order in report.filled:
        typer.echo(f"      {order.side} {order.symbol} {order.shares} lot @ {order.fill_price:.2f}")
    for trade in report.closed:
        typer.echo(
            f"      kapandı {trade.symbol}: {num(trade.pnl)} TL "
            f"({pct(trade.return_pct)}, {trade.reason})"
        )
    for event in report.events:
        if event.kind != "stop":
            typer.echo(f"      ! {event.message}")
    if report.planned:
        plans = ", ".join(f"{o.side} {o.symbol}" for o in report.planned)
        typer.echo(f"      yarın: {plans}")


def run_cycle(update: bool = True, only: str | None = None) -> list[SessionReport]:
    """Veriyi güncelle ve portföyleri son kesinleşmiş güne kadar işle."""
    settings = get_settings()
    store = _store()
    if update:
        source = _source()
        try:
            targets = [i.symbol for i in source.list_instruments()]
        except DataSourceError as exc:
            typer.echo(f"Hisse listesi alınamadı, kayıtlı hisseler güncelleniyor: {exc}", err=True)
            targets = store.symbols(Market.BIST)
        typer.echo(f"Veri güncelleniyor ({len(targets)} hisse)...")
        results = update_many(source, store, targets)
        failed = [r.symbol for r in results if r.status is UpdateStatus.FAILED]
        _update_benchmark(Market.BIST, store)
        if failed:
            typer.echo(f"Güncellenemeyen: {' '.join(failed)}", err=True)
            log = logging.getLogger("borsa_asistani.cli")
            if len(failed) == len(results):
                # sunucuda en olası arıza: kaynak erişilemiyor (Telegram'a uyarı gider)
                log.error("Veri güncellenemedi: %d hissenin hiçbiri indirilemedi", len(results))
            else:
                log.warning("%d hisse güncellenemedi: %s", len(failed), " ".join(failed))

    until = clock.last_completed_session()
    reports: list[SessionReport] = []
    with _db() as db:
        portfolios = [p for p in list_portfolios(db) if only is None or p.name == only]
        if not portfolios:
            typer.echo("İşlenecek portföy yok. Oluşturmak için: borsa portfolio create")
            return reports
        sectors = load_sectors(settings.data_dir)
        for portfolio in portfolios:
            try:
                done = run_portfolio(db, portfolio, store, until, sectors)
            except PortfolioError as exc:
                typer.echo(f"  [{portfolio.name}] {exc}", err=True)
                continue
            if not done:
                typer.echo(f"  [{portfolio.name}] güncel (son gün {portfolio.last_session})")
            for report in done:
                _print_session(report)
            reports.extend(done)
    return reports


def _telegram(required: bool) -> tuple[str, int] | None:
    """Telegram bilgileri. Ayarlanmamışsa `required` ise hata verir, değilse None döner."""
    from borsa_asistani.notify.telegram import TelegramConfigError, credentials

    try:
        creds = credentials(get_settings())
    except TelegramConfigError as exc:
        typer.echo(f"Telegram: {exc}", err=True)
        if required:
            raise typer.Exit(2) from exc
        return None
    if creds is None and required:
        typer.echo(
            "Telegram ayarlı değil: .env dosyasına BORSA_TELEGRAM_BOT_TOKEN ve "
            "BORSA_TELEGRAM_CHAT_ID yazın (bkz. README).",
            err=True,
        )
        raise typer.Exit(2)
    return creds


def notify_reports(reports: list[SessionReport]) -> None:
    """Telegram ayarlıysa günlük raporu ve bekleyen uyarıları gönder (hata döngüyü bozmaz)."""
    from telegram.error import TelegramError

    from borsa_asistani.notify.telegram import deliver, run_with_sender

    creds = _telegram(required=False)
    if creds is None:
        return
    token, chat_id = creds
    try:
        with _db() as db:
            sent = run_with_sender(token, chat_id, lambda sender: deliver(sender, db, reports))
    except TelegramError as exc:
        logging.getLogger("borsa_asistani").warning("Telegram'a gönderilemedi: %s", exc)
        typer.echo(f"Telegram'a gönderilemedi: {exc}", err=True)
        return
    if sent:
        typer.echo(f"Telegram'a {sent} mesaj gönderildi.")


def _alert(text: str) -> None:
    """Telegram ayarlıysa hata uyarısı gönder (gönderilemezse yalnızca logla)."""
    from telegram.error import TelegramError

    from borsa_asistani.notify.messages import error_alert
    from borsa_asistani.notify.telegram import run_with_sender

    creds = _telegram(required=False)
    if creds is None:
        return
    token, chat_id = creds
    try:
        run_with_sender(token, chat_id, lambda sender: sender.send(error_alert(text)))
    except TelegramError as exc:
        logging.getLogger("borsa_asistani").warning("Uyarı gönderilemedi: %s", exc)


def daily_backup() -> None:
    """Yedek al; ayar açıksa ve Telegram ayarlıysa yedeği Telegram'a da gönder."""
    from borsa_asistani.notify.telegram import backup_and_send, run_with_sender

    settings = get_settings()
    creds = _telegram(required=False) if settings.backup_telegram else None
    if creds is None:
        path = asyncio.run(backup_and_send(settings, None))
    else:
        token, chat_id = creds
        path = run_with_sender(token, chat_id, lambda sender: backup_and_send(settings, sender))
    if path is None:
        typer.echo("Yedek alınamadı (ayrıntı loglarda).", err=True)
        _alert("Günlük yedek alınamadı; ayrıntı loglarda.")
    else:
        typer.echo(f"Yedek alındı: {path}")


def _parse_time(text: str) -> time:
    try:
        hour, minute = (int(part) for part in text.split(":"))
        return time(hour, minute)
    except ValueError as exc:
        typer.echo("Saat SS:DD biçiminde olmalı, ör. 18:45", err=True)
        raise typer.Exit(2) from exc


@app.command()
def run(
    no_update: Annotated[
        bool, typer.Option("--no-update", help="Veriyi güncellemeden yalnızca portföyleri işle")
    ] = False,
    portfolio: Annotated[str | None, typer.Option(help="Yalnızca bu portföy")] = None,
    no_notify: Annotated[
        bool, typer.Option("--no-notify", help="Telegram ayarlı olsa da rapor gönderme")
    ] = False,
) -> None:
    """Günlük döngü: veri güncelle, emirleri gerçekleştir, stopları denetle, yeni emir planla."""
    reports = run_cycle(update=not no_update, only=portfolio)
    if not no_notify:
        notify_reports(reports)


@app.command()
def scheduler(
    at: Annotated[
        str, typer.Option(help="Her işlem günü çalışma saati (İstanbul, SS:DD)")
    ] = "18:45",
) -> None:
    """Günlük döngüyü her işlem günü belirtilen saatte kendiliğinden çalıştır (Ctrl+C ile durur)."""
    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    from borsa_asistani.ops.health import BEAT_INTERVAL, beat

    moment = _parse_time(at)
    data_dir = get_settings().data_dir

    def job() -> None:
        if not clock.is_trading_day(clock.today()):
            typer.echo(f"{clock.today()}: borsa kapalı, atlandı.")
            return
        try:
            notify_reports(run_cycle())
            daily_backup()
        except Exception as exc:  # zamanlayıcı tek bir hatada durmasın
            logging.getLogger("borsa_asistani").exception("Günlük döngü başarısız")
            _alert(f"Günlük döngü başarısız: {type(exc).__name__}: {exc}")

    sched = BlockingScheduler(timezone=clock.BIST_TZ)
    sched.add_job(
        job,
        CronTrigger(
            day_of_week="mon-fri", hour=moment.hour, minute=moment.minute, timezone=clock.BIST_TZ
        ),
    )
    beat(data_dir)
    sched.add_job(beat, "interval", seconds=BEAT_INTERVAL.total_seconds(), args=[data_dir])
    typer.echo(f"Zamanlayıcı başladı: hafta içi her gün {at} (İstanbul). Durdurmak için Ctrl+C.")
    try:
        sched.start()
    except (KeyboardInterrupt, SystemExit):
        typer.echo("Zamanlayıcı durdu.")


# --- borsa bot / notify -------------------------------------------------------------

notify_app = typer.Typer(help="Telegram bildirimleri.", no_args_is_help=True)
app.add_typer(notify_app, name="notify")


@notify_app.command("test")
def notify_test() -> None:
    """Telegram'a deneme mesajı gönder (ayarları sınamak için)."""
    from telegram.error import TelegramError

    from borsa_asistani.notify.telegram import run_with_sender

    token, chat_id = _telegram(required=True)
    text = (
        "✅ <b>Borsa Asistanı</b> bağlantı testi başarılı.\n"
        f"{clock.now():%d.%m.%Y %H:%M} (İstanbul) · komutlar için /yardim"
    )
    try:
        run_with_sender(token, chat_id, lambda sender: sender.send(text))
    except TelegramError as exc:
        typer.echo(f"Gönderilemedi: {exc}", err=True)
        raise typer.Exit(1) from exc
    typer.echo("Deneme mesajı gönderildi.")


@app.command()
def bot(
    at: Annotated[
        str, typer.Option(help="Günlük döngü ve rapor saati (İstanbul, SS:DD)")
    ] = "18:45",
    no_schedule: Annotated[
        bool, typer.Option("--no-schedule", help="Yalnızca komutları dinle, günlük döngüyü kurma")
    ] = False,
) -> None:
    """Telegram botunu başlat: komutları dinler ve her işlem günü raporu gönderir (Ctrl+C)."""
    from borsa_asistani.notify.telegram import BotServices, build_application

    token, chat_id = _telegram(required=True)
    moment = None if no_schedule else _parse_time(at)
    services = BotServices(open_db=_db, store=_store(), settings=get_settings(), cycle=run_cycle)
    application = build_application(token, chat_id, services, at=moment)
    schedule = "günlük döngü kapalı" if moment is None else f"günlük döngü hafta içi {at}"
    typer.echo(f"Bot başladı ({schedule}). Durdurmak için Ctrl+C.")
    application.run_polling(drop_pending_updates=True)
    typer.echo("Bot durdu.")


# --- borsa web ------------------------------------------------------------------------

web_app = typer.Typer(
    help="Web panelini başlat (alt komut verilmezse) veya parolasını ayarla.",
    invoke_without_command=True,
)
app.add_typer(web_app, name="web")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


@web_app.callback()
def web(
    ctx: typer.Context,
    host: Annotated[str | None, typer.Option(help="Dinlenecek adres (varsayılan ayardan)")] = None,
    port: Annotated[int | None, typer.Option(help="Port (varsayılan ayardan, 8000)")] = None,
    no_auth: Annotated[
        bool, typer.Option("--no-auth", help="Parola sorma (yalnızca 127.0.0.1 üzerinde)")
    ] = False,
) -> None:
    """Web panelini başlat: http://127.0.0.1:8000 (Ctrl+C ile durur)."""
    if ctx.invoked_subcommand is not None:
        return
    import uvicorn

    from borsa_asistani.web.app import create_app

    settings = get_settings()
    host = host or settings.web_host
    port = port or settings.web_port
    if no_auth and host not in LOOPBACK:
        typer.echo("--no-auth yalnızca 127.0.0.1 üzerinde kullanılabilir.", err=True)
        raise typer.Exit(2)
    try:
        application = create_app(settings, auth=not no_auth)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    shown = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    typer.echo(f"Web paneli: http://{shown}:{port}  (durdurmak için Ctrl+C)")
    # Caddy gibi bir vekilin arkasında gerçek istemci adresi X-Forwarded-For'dan okunur
    # (giriş deneme sınırı adres başınadır); yalnızca güvenilen vekillerden kabul edilir.
    uvicorn.run(
        application,
        host=host,
        port=port,
        log_level="warning",
        proxy_headers=True,
        forwarded_allow_ips=settings.web_trusted_proxies,
    )


@web_app.command("password")
def web_password() -> None:
    """Parola özeti ve oturum anahtarı üret (.env dosyasına yazılacak satırlar)."""
    import secrets

    from borsa_asistani.web.auth import hash_password

    password = typer.prompt("Yeni parola", hide_input=True, confirmation_prompt="Tekrar")
    try:
        encoded = hash_password(password)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    typer.echo("\n.env dosyasına şu satırları ekleyin (varsa eskilerini değiştirin):\n")
    typer.echo(f"BORSA_WEB_PASSWORD_HASH={encoded}")
    typer.echo(f"BORSA_WEB_SECRET_KEY={secrets.token_urlsafe(32)}")


# --- borsa backup ---------------------------------------------------------------------

backup_app = typer.Typer(
    help="Portföy veritabanını ve sektör listesini yedekle (alt komut verilmezse yedek alır).",
    invoke_without_command=True,
)
app.add_typer(backup_app, name="backup")


@backup_app.callback()
def backup(
    ctx: typer.Context,
    keep: Annotated[
        int | None, typer.Option(min=1, help="Saklanacak yedek sayısı (varsayılan ayardan, 14)")
    ] = None,
) -> None:
    """Yedek al: <veri>/yedekler/borsa-TARİH.zip (en eskiler silinir)."""
    if ctx.invoked_subcommand is not None:
        return
    from borsa_asistani.ops.backup import BackupError, create_backup

    settings = get_settings()
    try:
        path = create_backup(settings.data_dir, keep or settings.backup_keep)
    except BackupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Yedek alındı: {path} ({path.stat().st_size / 1024:.0f} KB)")


@backup_app.command("list")
def backup_list() -> None:
    """Yedekleri listele (en yenisi başta)."""
    from borsa_asistani.ops.backup import backup_dir, list_backups

    data_dir = get_settings().data_dir
    backups = list_backups(data_dir)
    if not backups:
        typer.echo(f"Yedek yok ({backup_dir(data_dir)}).")
        return
    for path in backups:
        typer.echo(f"  {path.name}  {path.stat().st_size / 1024:>8.0f} KB")


@backup_app.command("restore")
def backup_restore(
    archive: Annotated[Path, typer.Argument(help="Yedek dosyası (ör. yedekler/borsa-...zip)")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Onay sorma")] = False,
) -> None:
    """Yedeği geri yükle. Bot ve web paneli kapalıyken çalıştırın."""
    from borsa_asistani.ops.backup import BackupError, backup_dir, restore_backup

    data_dir = get_settings().data_dir
    if not archive.exists() and (backup_dir(data_dir) / archive.name).exists():
        archive = backup_dir(data_dir) / archive.name
    if not archive.exists():
        typer.echo(f"Dosya bulunamadı: {archive}", err=True)
        raise typer.Exit(2)
    if not yes:
        typer.confirm(
            f"{data_dir} içindeki portföyler {archive.name} ile değiştirilecek "
            "(önce mevcut durumun yedeği alınır). Devam edilsin mi?",
            abort=True,
        )
    try:
        restored = restore_backup(archive, data_dir)
    except BackupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Geri yüklendi: {', '.join(restored)}")
