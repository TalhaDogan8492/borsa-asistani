"""Komut satırı arayüzü: `uv run borsa --help`."""

import asyncio
import logging
from collections import Counter
from collections.abc import Callable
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
from borsa_asistani.core.markets import STOCK_MARKETS, parse_market, spec
from borsa_asistani.data.base import DataSource, DataSourceError
from borsa_asistani.data.bist import BistSource
from borsa_asistani.data.models import Market
from borsa_asistani.data.quality import Severity, check_bars
from borsa_asistani.data.updater import UpdateResult, UpdateStatus, update_many, update_symbol
from borsa_asistani.portfolio.db import db_path, open_db
from borsa_asistani.portfolio.manager import (
    MarketCache,
    PortfolioError,
    SessionReport,
    active_markets,
    create_portfolio,
    equity_of,
    get_portfolio,
    list_portfolios,
    list_recommendations,
    run_portfolio,
)
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import (
    load_entry_dates,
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
    """Piyasaların yerel saatini ve seans durumunu göster."""
    for market in STOCK_MARKETS:
        calendar = spec(market).calendar
        current = calendar.now()
        day = current.date()
        if calendar.is_session_open(current):
            state = "AÇIK"
        elif name := calendar.holiday_name(day):
            state = f"KAPALI (tatil: {name})"
        else:
            state = "KAPALI"
        typer.echo(f"{spec(market).title}")
        typer.echo(f"  Yerel saat     : {current:%Y-%m-%d %H:%M:%S} ({calendar.tz.key})")
        typer.echo(f"  Seans          : {state}")
        typer.echo(
            f"  Seans saatleri : {calendar.session_open:%H:%M}–{calendar.session_close(day):%H:%M}"
        )
        typer.echo(f"  Son kesin gün  : {calendar.last_completed_session(current)}")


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


def _update_factors(market: Market, store: BarStore, full: bool = False) -> list[UpdateResult]:
    """Piyasanın etken serilerini (kur, emtia, faiz) günceller."""
    from borsa_asistani.data.factors import FactorSource, factor_keys

    source = FactorSource(factor_keys(market), min_interval=get_settings().request_interval)
    return update_many(source, store, source.keys, full=full)


def _update_macro(market: Market) -> None:
    from borsa_asistani.data.macro import update_macro

    update_macro(get_settings().data_dir, market)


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

    if not symbols:
        typer.echo("Etkenler (kur, emtia, faiz):")
        for result in _update_factors(market, _store(), full=full):
            _print_result(result)
        _update_macro(market)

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
    for factor in store.summary(Market.FACTOR):
        typer.echo(f"Etken {factor.symbol}: {factor.first} – {factor.last} ({factor.rows} gün)")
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
def neden(
    symbol: Annotated[str, typer.Argument(help="Hisse kodu (ör. THYAO, AAPL)")],
    sure: Annotated[
        str, typer.Option("--sure", "-s", help="Dönem: 1g, 1h (hafta), 1a (ay), 3a")
    ] = "1a",
    market: Annotated[
        str | None,
        typer.Option("--market", "-m", help="Piyasa (verilmezse hissenin bulunduğu piyasa)"),
    ] = None,
) -> None:
    """Hissenin hareketinin ne kadarı piyasadan, sektörden, kurdan, ne kadarı şirkete özel."""
    from borsa_asistani.analysis.explain import explain
    from borsa_asistani.analysis.factors import WINDOWS
    from borsa_asistani.notify.messages import why_text

    window = sure.lower()
    if window not in WINDOWS:
        raise typer.BadParameter(f"Dönem şunlardan biri olmalı: {', '.join(WINDOWS)}")
    store = _store()
    code = symbol.upper()
    markets = [_parse_market_option(market)] if market else list(STOCK_MARKETS)
    found = next((m for m in markets if store.exists(m, code)), None)
    if found is None:
        typer.echo(f"{code} için kayıtlı veri yok. Önce: borsa data update", err=True)
        raise typer.Exit(1)
    settings = get_settings()
    result = explain(store, settings.data_dir, code, found, settings.market_config(found).benchmark)
    if result is None:
        typer.echo(f"{code} için kayıtlı veri yok.", err=True)
        raise typer.Exit(1)
    typer.echo(_plain(why_text(result, window)))


def _plain(text: str) -> str:
    """Telegram HTML'inden düz metin (konsol için)."""
    import html
    import re

    return html.unescape(re.sub(r"<[^>]+>", "", text))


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
    cash: Annotated[
        float | None, typer.Option(help="Başlangıç nakdi (piyasanın para biriminde)")
    ] = None,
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
    market: MarketOption = "BIST",
) -> None:
    """Bir stratejiyi kayıtlı geçmiş veri üzerinde dene ve rapor üret."""
    settings = get_settings()
    defaults = settings.market_config(market)
    try:
        chosen = get_strategy(strategy)
        config = BacktestConfig(
            initial_cash=cash if cash is not None else defaults.initial_cash,
            risk=RiskConfig(
                max_positions=max_positions,
                stop_atr=stop_atr,
                max_per_sector=sector_limit,
            ),
            commission_rate=commission if commission is not None else defaults.commission_rate,
            slippage=slippage if slippage is not None else defaults.slippage,
            start=start.date() if start else None,
            end=end.date() if end else None,
            market=market,
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc

    store = _store()
    targets = sorted({s.upper() for s in symbols}) if symbols else store.symbols(market)
    universe = {s: store.read(market, s) for s in targets}
    missing = [s for s, bars in universe.items() if bars.empty]
    if missing:
        typer.echo(f"Verisi olmayan hisseler atlandı: {' '.join(missing)}", err=True)
    universe = {s: bars for s, bars in universe.items() if not bars.empty}
    if not universe:
        typer.echo(f"Backtest için veri yok. Önce: borsa data update -m {market}", err=True)
        raise typer.Exit(1)

    bench_name = defaults.benchmark
    bench = store.read(Market.INDEX, bench_name)
    if bench.empty:
        typer.echo(f"{bench_name} verisi yok; kıyaslama olmadan devam ediliyor.", err=True)

    typer.echo(f"{chosen.title} ({market}): {len(universe)} hisse üzerinde deneniyor...")
    try:
        result = run_backtest(
            chosen,
            universe,
            config,
            benchmark=bench,
            benchmark_name=bench_name,
            sectors=load_sectors(settings.data_dir, market),
            entry_dates=load_entry_dates(settings.data_dir, market),
        )
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc

    summary = summarize(result)
    s, b, t = summary.strategy, summary.benchmark, summary.trades
    typer.echo(f"Dönem              : {summary.start} – {summary.end}")
    typer.echo(f"Son değer          : {num(result.equity.iloc[-1])} {config.currency}")
    for label, mine, theirs in [
        ("Toplam getiri", s.total_return, b.total_return if b else None),
        ("Yıllık getiri", s.cagr, b.cagr if b else None),
        ("En büyük düşüş", s.max_drawdown, b.max_drawdown if b else None),
    ]:
        versus = f"   ({bench_name}: {pct(theirs)})" if theirs is not None else ""
        typer.echo(f"{label:<19}: {pct(mine)}{versus}")
    typer.echo(f"Sharpe (rf=0)      : {num(s.sharpe, 2)}")
    if result.entry_limited:
        typer.echo(
            f"Not                : {result.entry_limited} hisse endekse girdiği günden önce "
            "alınmadı (bugünkü listeyle ileriye bakmayı önlemek için)"
        )
    typer.echo(
        f"İşlemler           : {t.count} kapandı, {t.open_count} açık, "
        f"kazanma oranı {pct(t.win_rate, 0)}"
    )

    if not no_report:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        name = f"backtest-{str(market).lower()}-{chosen.name}-{stamp}.html"
        path = report or settings.data_dir / "reports" / name
        write_report(result, path, title=f"Backtest: {chosen.title} · {spec(market).title}")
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
    cash: Annotated[
        float | None, typer.Option(help="Başlangıç nakdi (piyasanın para biriminde)")
    ] = None,
    max_positions: Annotated[int, typer.Option(min=1, help="En fazla pozisyon")] = 10,
    stop_atr: Annotated[
        float | None,
        typer.Option(help="Stop-loss: alış fiyatının bu kadar ATR altı (ör. 3); varsayılan yok"),
    ] = DEFAULT_STOP_ATR,
    sector_limit: Annotated[
        int | None, typer.Option(help="Sektör başına en fazla hisse (sektör verisi gerekir)")
    ] = DEFAULT_SECTOR_LIMIT,
    market: MarketOption = "BIST",
) -> None:
    """Yeni bir sanal portföy oluştur (BIST: TL, ABD: USD)."""
    defaults = get_settings().market_config(market)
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
                initial_cash=cash if cash is not None else defaults.initial_cash,
                risk=risk,
                commission_rate=defaults.commission_rate,
                slippage=defaults.slippage,
                market=market,
            )
    except (ValueError, PortfolioError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    typer.echo(
        f"'{portfolio.name}' oluşturuldu: {spec(market).title}, {portfolio.strategy}, "
        f"{num(portfolio.initial_cash)} {portfolio.currency}. İlk emirler için: borsa run"
    )


@portfolio_app.command("list")
def portfolio_list() -> None:
    """Tüm portföylerin özeti."""
    with _db() as db:
        portfolios = list_portfolios(db)
        if tracked := len(list_recommendations(db)):
            typer.echo(f"({tracked} öneri portföyü ayrıca listelenir: borsa onerilerim)")
        if not portfolios:
            typer.echo("Henüz portföy yok. Oluşturmak için: borsa portfolio create")
            return
        typer.echo(
            f"{'AD':<14}{'PİYASA':<8}{'STRATEJİ':<10}{'DEĞER':>18}{'GETİRİ':>10}  POZ  SON GÜN"
        )
        for p in portfolios:
            equity = equity_of(p)
            change = pct(equity / p.initial_cash - 1)
            value = f"{num(equity)} {p.currency}"
            typer.echo(
                f"{p.name:<14}{p.market:<8}{p.strategy:<10}{value:>18}{change:>10}  "
                f"{len(p.positions):>3}  {p.last_session or '-'}"
            )


@portfolio_app.command("show")
def portfolio_show(name: Annotated[str, typer.Argument(help="Portföy adı")]) -> None:
    """Pozisyonlar, bekleyen emirler ve son işlemler."""
    with _db() as db:
        p = _require(db, name)
        equity = equity_of(p)
        cur, unit = p.currency, p.market_spec.unit
        typer.echo(
            f"{p.name} · {p.market_spec.title} · {p.strategy} · "
            f"son işlenen gün: {p.last_session or '-'}"
        )
        typer.echo(
            f"Değer {num(equity)} {cur} ({pct(equity / p.initial_cash - 1)}) · "
            f"nakit {num(p.cash)} {cur} · risk: {p.risk}"
        )
        typer.echo("\nPozisyonlar:")
        if not p.positions:
            typer.echo("  (yok)")
        for pos in p.positions:
            change = pos.mark_price / pos.entry_price - 1
            stop = f"{pos.stop_price:.2f}" if pos.stop_price else "-"
            typer.echo(
                f"  {pos.symbol:<8} {pos.shares:>7} {unit:<4} alış {pos.entry_price:>9.2f} "
                f"({pos.entry_date})  son {pos.mark_price:>9.2f}  {pct(change):>8}  stop {stop}"
            )
        typer.echo("\nBekleyen emirler (sonraki açılışta):")
        if not p.pending_orders:
            typer.echo("  (yok)")
        for order in p.pending_orders:
            budget = f" ~{num(order.budget)} {cur}" if order.budget else ""
            typer.echo(f"  {order.side:<6} {order.symbol:<8}{budget}")
        typer.echo("\nSon işlemler:")
        if not p.trades:
            typer.echo("  (yok)")
        for t in p.trades[-10:]:
            typer.echo(
                f"  {t.symbol:<8} {t.entry_date} → {t.exit_date}  {num(t.pnl):>10} {cur} "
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
    cur = report.currency
    typer.echo(f"  [{report.portfolio}] {report.session} · değer {num(report.equity)} {cur}")
    for order in report.filled:
        typer.echo(
            f"      {order.side} {order.symbol} {order.shares} {report.unit} "
            f"@ {order.fill_price:.2f}"
        )
    for trade in report.closed:
        typer.echo(
            f"      kapandı {trade.symbol}: {num(trade.pnl)} {cur} "
            f"({pct(trade.return_pct)}, {trade.reason})"
        )
    for event in report.events:
        if event.kind != "stop":
            typer.echo(f"      ! {event.message}")
    if report.planned:
        plans = ", ".join(f"{o.side} {o.symbol}" for o in report.planned)
        typer.echo(f"      yarın: {plans}")


def update_market(market: Market, store: BarStore) -> None:
    """Piyasanın hisselerini ve kıyaslamasını günceller (hatalar loglanır, döngü sürer)."""
    source = _source(market)
    title = spec(market).title
    try:
        instruments = source.list_instruments()
        targets = [i.symbol for i in instruments]
        merge_instruments(get_settings().data_dir, instruments, market)
    except DataSourceError as exc:
        typer.echo(
            f"{title}: hisse listesi alınamadı, kayıtlı hisseler güncelleniyor: {exc}", err=True
        )
        targets = store.symbols(market)
    typer.echo(f"{title}: veri güncelleniyor ({len(targets)} hisse)...")
    results = update_many(source, store, targets)
    failed = [r.symbol for r in results if r.status is UpdateStatus.FAILED]
    _update_benchmark(market, store)
    factor_failed = [
        r.symbol for r in _update_factors(market, store) if r.status is UpdateStatus.FAILED
    ]
    if factor_failed:
        logging.getLogger("borsa_asistani.cli").warning(
            "Etken verisi güncellenemedi: %s", " ".join(factor_failed)
        )
    _update_macro(market)
    if failed:
        typer.echo(f"Güncellenemeyen: {' '.join(failed)}", err=True)
        log = logging.getLogger("borsa_asistani.cli")
        if len(failed) == len(results):
            # sunucuda en olası arıza: kaynak erişilemiyor (Telegram'a uyarı gider)
            log.error(
                "%s verisi güncellenemedi: %d hissenin hiçbiri indirilemedi", market, len(results)
            )
        else:
            log.warning("%s: %d hisse güncellenemedi: %s", market, len(failed), " ".join(failed))


def _process_market(market: Market, store: BarStore, only: str | None) -> list[SessionReport]:
    until = spec(market).calendar.last_completed_session()
    reports: list[SessionReport] = []
    with _db() as db:
        portfolios = [
            p
            for p in list_portfolios(db, market, include_recommendations=True)
            if only is None or p.name == only
        ]
        sectors = load_sectors(get_settings().data_dir, market)
        cache = MarketCache()
        for portfolio in portfolios:
            try:
                done = run_portfolio(db, portfolio, store, until, sectors, cache)
            except PortfolioError as exc:
                typer.echo(f"  [{portfolio.name}] {exc}", err=True)
                continue
            if not done:
                typer.echo(f"  [{portfolio.name}] güncel (son gün {portfolio.last_session})")
            for report in done:
                _print_session(report)
            reports.extend(done)
    return reports


def _forecast(market: Market, store: BarStore) -> None:
    """Süresi dolan tahminleri puanla, bugünün tahminlerini kaydet (model varsa)."""
    from borsa_asistani.forecast.service import daily_forecast

    try:
        with _db() as db:
            result = daily_forecast(store, get_settings(), db, market)
    except Exception:
        logging.getLogger("borsa_asistani.cli").exception("%s: günlük tahmin başarısız", market)
        return
    if result.day is None:
        if result.scored:
            typer.echo(f"Tahmin: {result.scored} tahminin süresi doldu ve puanlandı.")
        return
    approved = ", ".join(result.approved) or "yok (yalnızca ölçüm)"
    typer.echo(
        f"Tahmin ({result.day}): {result.recorded} yeni kayıt, {result.scored} puanlandı; "
        f"kullanılan süreler: {approved}"
    )


def _score_alerts(market: Market, store: BarStore) -> None:
    """Gün içi uyarıların sonucunu günlük kapanışlarla yaz (bkz. `watch.accuracy`)."""
    from borsa_asistani.watch.accuracy import score_alerts

    try:
        with _db() as db:
            scored = score_alerts(db, store, market)
    except Exception:
        logging.getLogger("borsa_asistani.cli").exception("%s: uyarılar puanlanamadı", market)
        return
    if scored:
        typer.echo(f"Gün içi uyarılar: {scored} uyarının sonucu yazıldı.")


def run_cycle(
    update: bool = True, only: str | None = None, market: Market | None = None
) -> list[SessionReport]:
    """Veriyi güncelle ve portföyleri kendi piyasalarının son kesinleşmiş gününe kadar işle.

    `market` verilmezse etkin piyasaların hepsi (bkz. `active_markets`); `only`
    verilirse yalnızca o portföy ve onun piyasası.
    """
    store = _store()
    with _db() as db:
        if only is not None:
            portfolio = get_portfolio(db, only)
            markets = [Market(portfolio.market)] if portfolio else []
        else:
            markets = [market] if market is not None else active_markets(store, db)
        has_portfolios = bool(list_portfolios(db, include_recommendations=True))
    if not markets:
        typer.echo(f"'{only}' adında portföy yok. Mevcutlar: borsa portfolio list", err=True)
        return []

    reports: list[SessionReport] = []
    for current in markets:
        if update:
            update_market(current, store)
        reports.extend(_process_market(current, store, only))
        if only is None:
            _forecast(current, store)
            _score_alerts(current, store)
    if not has_portfolios:
        typer.echo("İşlenecek portföy yok. Oluşturmak için: borsa portfolio create")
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


def notify_reports(reports: list[SessionReport], silent: bool = False) -> None:
    """Telegram ayarlıysa günlük raporu ve bekleyen uyarıları gönder (hata döngüyü bozmaz).

    `silent=True`: telefonda bildirim sesi çıkmaz (gece gelen ABD raporu için).
    """
    from telegram.error import TelegramError

    from borsa_asistani.notify.telegram import deliver, run_with_sender

    creds = _telegram(required=False)
    if creds is None:
        return
    token, chat_id = creds
    try:
        with _db() as db:
            sent = run_with_sender(
                token, chat_id, lambda sender: deliver(sender, db, reports, silent=silent)
            )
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
    market: Annotated[
        str | None,
        typer.Option(
            "--market",
            "-m",
            help="Yalnızca bu piyasa (BIST, ABD); boşsa verisi veya portföyü olan hepsi",
            callback=lambda v: None if v is None else _parse_market_option(v),
        ),
    ] = None,
) -> None:
    """Günlük döngü: veri güncelle, emirleri gerçekleştir, stopları denetle, yeni emir planla."""
    reports = run_cycle(update=not no_update, only=portfolio, market=market)
    if not no_notify:
        notify_reports(reports)


def scheduled_job(market: Market) -> Callable[[], None]:
    """Zamanlayıcının bir piyasa için her hafta içi çalıştırdığı iş."""
    info = spec(market)

    def job() -> None:
        today = info.calendar.today()
        if not info.calendar.is_trading_day(today):
            typer.echo(f"{today}: {info.title} kapalı, atlandı.")
            return
        if market is not Market.BIST:
            with _db() as db:
                if market not in active_markets(_store(), db):
                    typer.echo(f"{info.title}: veri veya portföy yok, atlandı.")
                    return
        try:
            notify_reports(run_cycle(market=market), silent=market is not Market.BIST)
            daily_backup()
        except Exception as exc:  # zamanlayıcı tek bir hatada durmasın
            logging.getLogger("borsa_asistani").exception("%s: günlük döngü başarısız", info.title)
            _alert(f"{info.title}: günlük döngü başarısız: {type(exc).__name__}: {exc}")

    return job


@app.command()
def scheduler(
    at: Annotated[
        str | None,
        typer.Option(help="BIST çalışma saati (İstanbul, SS:DD; varsayılan BORSA_RUN_AT)"),
    ] = None,
    us_at: Annotated[
        str | None,
        typer.Option(help="ABD çalışma saati (New York, SS:DD; varsayılan BORSA_US_RUN_AT)"),
    ] = None,
) -> None:
    """Günlük döngüyü her piyasanın işlem günü kendi saatinde çalıştır (Ctrl+C ile durur).

    ABD işi yalnızca ABD verisi veya portföyü varsa bir şey yapar.
    """
    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    from borsa_asistani.notify.telegram import schedule_text
    from borsa_asistani.ops.health import BEAT_INTERVAL, beat

    settings = get_settings()
    moments = {
        Market.BIST: _parse_time(at or settings.run_at),
        Market.US: _parse_time(us_at or settings.us_run_at),
    }
    data_dir = settings.data_dir

    sched = BlockingScheduler(timezone=clock.BIST_TZ)
    for market, moment in moments.items():
        tz = spec(market).calendar.tz
        sched.add_job(
            scheduled_job(market),
            CronTrigger(day_of_week="mon-fri", hour=moment.hour, minute=moment.minute, timezone=tz),
        )
    beat(data_dir)
    sched.add_job(beat, "interval", seconds=BEAT_INTERVAL.total_seconds(), args=[data_dir])
    text = schedule_text(moments[Market.BIST], moments[Market.US])
    typer.echo(f"Zamanlayıcı başladı. {text} Durdurmak için Ctrl+C.")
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
        str | None,
        typer.Option(help="BIST günlük döngü saati (İstanbul, SS:DD; varsayılan BORSA_RUN_AT)"),
    ] = None,
    us_at: Annotated[
        str | None,
        typer.Option(help="ABD günlük döngü saati (New York, SS:DD; varsayılan BORSA_US_RUN_AT)"),
    ] = None,
    no_schedule: Annotated[
        bool, typer.Option("--no-schedule", help="Yalnızca komutları dinle, günlük döngüyü kurma")
    ] = False,
) -> None:
    """Telegram botunu başlat: komutları dinler ve her işlem günü raporu gönderir (Ctrl+C).

    ABD raporu (veri veya portföy varsa) New York saatiyle gelir; Türkiye'de gece
    olduğu için sessiz gönderilir.
    """
    from borsa_asistani.notify.telegram import BotServices, build_application, schedule_text
    from borsa_asistani.watch.monitor import Monitor

    settings = get_settings()
    token, chat_id = _telegram(required=True)
    moment = None if no_schedule else _parse_time(at or settings.run_at)
    us_moment = None if no_schedule else _parse_time(us_at or settings.us_run_at)
    watch_every = 0 if no_schedule else settings.alert_interval
    services = BotServices(
        open_db=_db,
        store=_store(),
        settings=settings,
        cycle=run_cycle,
        train=train_models,
        monitor=Monitor(_db, _store(), settings) if watch_every else None,
    )
    application = build_application(token, chat_id, services, at=moment, us_at=us_moment)
    schedule = schedule_text(moment, us_moment, watch_every)
    typer.echo(f"Bot başladı. {schedule} Durdurmak için Ctrl+C.")
    application.run_polling(drop_pending_updates=True)
    typer.echo("Bot durdu.")


# --- borsa model / tahmin ---------------------------------------------------------------

model_app = typer.Typer(
    help="Süreye göre tahmin modelleri: eğit, durumunu gör.", no_args_is_help=True
)
app.add_typer(model_app, name="model")


def train_models(market: Market, horizons: list[str] | None = None, progress=None):
    """Piyasanın tahmin modellerini dener, eğitir ve kaydeder (bot da bunu kullanır)."""
    from borsa_asistani.forecast.service import train_market

    log = logging.getLogger("borsa_asistani.forecast")
    return train_market(
        _store(), get_settings(), market, horizons=horizons, progress=progress or log.info
    )


def _horizons_option(value: str | None) -> list[str] | None:
    if not value:
        return None
    from borsa_asistani.forecast.features import HORIZONS

    chosen = [v.strip().lower() for v in value.split(",") if v.strip()]
    unknown = [v for v in chosen if v not in HORIZONS]
    if unknown:
        raise typer.BadParameter(f"Süre şunlardan biri olmalı: {', '.join(HORIZONS)}")
    return chosen


@model_app.command("train")
def model_train(
    market: MarketOption = "BIST",
    sure: Annotated[
        str | None,
        typer.Option(
            "--sure", "-s", help="Yalnızca bu süreler, virgülle: 1h,1a,3a (varsayılan hepsi)"
        ),
    ] = None,
) -> None:
    """Yıl yıl dene (2020'den bugüne), başarı ölçütünü uygula, son modelleri eğit.

    BIST 1-2 dakika, ABD (500 hisse) ~10 dakika ve en fazla ~2 GB bellek.
    """
    from borsa_asistani.forecast.records import live_accuracy
    from borsa_asistani.notify.messages import forecast_status_text

    horizons = _horizons_option(sure)
    try:
        models = train_models(market, horizons, progress=typer.echo)
    except ValueError as exc:
        typer.echo(f"Eğitilemedi: {exc}", err=True)
        raise typer.Exit(1) from exc
    with _db() as db:
        typer.echo("")
        typer.echo(_plain(forecast_status_text(market, models, live_accuracy(db, market))))


@model_app.command("status")
def model_status(
    market: Annotated[
        str | None, typer.Option("--market", "-m", help="Piyasa (verilmezse hepsi)")
    ] = None,
) -> None:
    """Deneme sonuçları (ölçütü geçti mi) ve kayıtlı tahminlerin isabeti."""
    from borsa_asistani.forecast.records import live_accuracy
    from borsa_asistani.forecast.service import load_models
    from borsa_asistani.notify.messages import forecast_status_text

    settings = get_settings()
    markets = [_parse_market_option(market)] if market else list(STOCK_MARKETS)
    with _db() as db:
        for current in markets:
            models = load_models(settings.data_dir, current)
            text = forecast_status_text(current, models, live_accuracy(db, current))
            typer.echo(_plain(text) + "\n")


@app.command()
def tahmin(
    symbol: Annotated[str, typer.Argument(help="Hisse kodu (ör. THYAO, AAPL)")],
    market: Annotated[
        str | None,
        typer.Option("--market", "-m", help="Piyasa (verilmezse hissenin bulunduğu piyasa)"),
    ] = None,
    hepsi: Annotated[
        bool,
        typer.Option(
            "--hepsi", help="Ölçütü geçmeyen sürelerin tahminlerini de göster (yalnızca inceleme)"
        ),
    ] = False,
) -> None:
    """Hissenin son tahmini: endeksi geçme olasılığı ve getiri aralığı."""
    from borsa_asistani.forecast.features import HORIZON_TITLES
    from borsa_asistani.forecast.records import latest_for
    from borsa_asistani.forecast.service import load_models
    from borsa_asistani.notify.messages import forecast_text

    store = _store()
    code = symbol.upper()
    markets = [_parse_market_option(market)] if market else list(STOCK_MARKETS)
    found = next((m for m in markets if store.exists(m, code)), None)
    if found is None:
        typer.echo(f"{code} için kayıtlı veri yok. Önce: borsa data update", err=True)
        raise typer.Exit(1)
    models = load_models(get_settings().data_dir, found)
    with _db() as db:
        items = latest_for(db, found, code)
    typer.echo(_plain(forecast_text(code, found, items, models)))
    if hepsi:
        typer.echo("\nTüm süreler (ölçütü geçmeyenler KULLANILMAZ, yalnızca inceleme için):")
        for item in items:
            mark = "kullanılıyor" if models.approved(item.horizon) else "ölçütü geçmedi"
            typer.echo(
                f"  {HORIZON_TITLES[item.horizon]:<8} olasılık {pct(item.probability, 0):>5}  "
                f"aralık {pct(item.low)} … {pct(item.high)} (orta {pct(item.mid)})  [{mark}]"
            )


# --- borsa oner / onerilerim -------------------------------------------------------------


@app.command()
def oner(
    istek: Annotated[list[str], typer.Argument(help="Tutar, para birimi ve süre, ör. 50000 TL 3a")],
) -> None:
    """Tutar ve süreye göre öneri (trend stratejisi + risk kuralları); sanal olarak izlenir."""
    from borsa_asistani.forecast.service import load_models
    from borsa_asistani.notify.messages import advice_text
    from borsa_asistani.recommend.request import USAGE, RequestError, parse_request
    from borsa_asistani.recommend.service import RecommendationError, recommend

    settings = get_settings()
    try:
        request = parse_request(" ".join(istek))
    except RequestError as exc:
        typer.echo(f"{exc}\n{USAGE.replace('/oner', 'borsa oner')}", err=True)
        raise typer.Exit(2) from exc
    with _db() as db:
        try:
            advice = recommend(
                db, _store(), settings, request.market, request.amount, request.horizon
            )
        except RecommendationError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(1) from exc
    typer.echo(_plain(advice_text(advice, load_models(settings.data_dir, request.market))))


@app.command()
def onerilerim() -> None:
    """Önerilerin sonuçları ve isabet oranı."""
    from borsa_asistani.notify.messages import recommendations_text
    from borsa_asistani.recommend.service import hit_rate, outcomes

    with _db() as db:
        items = outcomes(db, _store(), get_settings())
        typer.echo(_plain(recommendations_text(items, hit_rate(items))))


@app.command()
def izle(market: MarketOption = "BIST") -> None:
    """İzlenen hisselerin gün içi durumuna bir kez bak (kaydetmez, bildirim göndermez).

    Sürekli izlemeyi `borsa bot` yapar (bkz. BORSA_ALERT_INTERVAL).
    """
    from borsa_asistani.data.intraday import IntradaySource
    from borsa_asistani.notify.messages import price_alerts_text
    from borsa_asistani.watch.service import check, is_watch_time, watched

    calendar = spec(market).calendar
    now = calendar.now()
    if not is_watch_time(market, now):
        typer.echo(f"{spec(market).title}: seans kapalı.")
        return
    with _db() as db:
        result = check(db, _store(), get_settings(), IntradaySource(), market, now, save=False)
        holdings = watched(db, market, now.date())
    seen = f"{result.data_time:%H:%M}" if result.data_time else "yok"
    typer.echo(f"{spec(market).title}: {result.watched} hisse izleniyor, son fiyat saati {seen}.")
    if result.missing:
        typer.echo("Fiyatı alınamayan: " + ", ".join(result.missing))
    if result.suspicious:
        typer.echo("Fiyatı tutarsız, atlanan: " + ", ".join(result.suspicious))
    if result.problem:
        typer.echo(f"Sorun: {result.problem}", err=True)
    text = price_alerts_text(market, result.alerts, holdings)
    typer.echo(_plain(text) if text else "Yeni uyarı yok.")


@app.command()
def uyarilar() -> None:
    """Gün içi düşüş uyarılarının kaydı ve isabeti."""
    from borsa_asistani.notify.messages import alerts_status_text
    from borsa_asistani.watch.accuracy import accuracy, recent_alerts

    store = _store()
    with _db() as db:
        results = {m: accuracy(db, store, m) for m in active_markets(store, db)}
        typer.echo(_plain(alerts_status_text(None, [], recent_alerts(db), results)))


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
