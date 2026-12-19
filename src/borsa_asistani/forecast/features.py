"""Tahmin modellerinin girdileri (özellikler) ve hedefleri.

Her satır bir (gün, hisse) çiftidir ve yalnızca o günün kapanışına kadar bilinen
bilgiyi kullanır. Özellikler dört gruptur:

1. **Hissenin kendi geçmişi:** 1 hafta–1 yıllık getiriler, 12-1 momentum, oynaklık,
   RSI, hareketli ortalamalara uzaklık, ATR, hacim oranı, işlem hacmi, 52 haftalık
   zirve/dibe uzaklık, MACD.
2. **Göreli durum:** endekse ve sektörüne göre getiri.
3. **Hassasiyetler (Faz 8):** son ~1 yılda piyasaya ve etkenlere (kur, petrol, altın,
   faiz) göre beta, hisseye özgü oynaklık; etkenin son ayki hareketi × beta
   ("etkenden gelen itki").
4. **Piyasa rejimi ve takvim (gün düzeyi, tüm hisselerde aynı):** endeksin getirisi,
   oynaklığı, zirveden düşüşü, 200 günlük ortalamaya uzaklığı; 200 günlük ortalamanın
   üstündeki hisse oranı; hisseler arası getiri dağılımı; etkenlerin hareketi; ABD'de
   10 yıllık faiz düzeyi; çeyrek içindeki konum (bilanço dönemleri).

Hisse düzeyindeki özellikler o günkü hisseler arasında sıraya da çevrilir
(0–1 arası yüzdelik): modelin "bu hisse bugün diğerlerine göre nerede" sorusunu
piyasanın genel düzeyinden bağımsız öğrenmesi için.

Hedefler (`labels`): `H` işlem günü sonraki kapanışa kadar hissenin logaritmik
getirisi ve aynı dönemde endeksin getirisini aşan kısım.

**Hayatta kalma yanlılığına karşı (`eligibility`):** Hisse listesi bugünün endeksidir.
Geçmişte küçük olup sonradan büyüyerek endekse giren hisseler listede olduğu için,
model "o gün küçük/az işlem gören hisse" özelliğinden geleceği dolaylı olarak öğrenir
(ilk denemede BIST'te tam olarak bu oldu: en önemli özellik işlem hacmi sırasıydı ve
seçimler hacimce alt üçte birdendi). Bu yüzden bir hisse yalnızca
- endekse giriş günü biliniyorsa (ABD) o günden sonra,
- bilinmiyorsa (BIST) o gün son 3 aylık işlem hacmine göre listenin üst yarısındayken
satır üretir ve backtest'te yalnızca o günlerde alınabilir. İkincisi yaklaşıktır:
endeksten çıkarılmış hisseler listede hiç yoktur (bu yanlılık trend stratejisini de
etkiler).

Bilinen eksikler: Türkiye politika faizi ve enflasyonun geçmiş serisi (makro düzey)
henüz depoda tutulmuyor; BIST'te kur hareketi ve endeks rejimi bunun yerine geçer.
Geçmiş bilanço tarihleri kaynaklarda yalnızca son birkaç yıl için var; yerine
çeyrek içindeki konum ve olağandışı hacim kullanılır.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from borsa_asistani.analysis.indicators import atr, macd, rsi
from borsa_asistani.core.markets import Market
from borsa_asistani.data.factors import FACTORS, factor_keys
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import load_entry_dates, load_sectors

#: Tahmin süreleri → işlem günü
HORIZONS: dict[str, int] = {"1h": 5, "1a": 21, "3a": 63}
HORIZON_TITLES: dict[str, str] = {"1h": "1 hafta", "1a": "1 ay", "3a": "3 ay"}

#: Hassasiyetlerin (beta) hesaplandığı gün sayısı (Faz 8 ile aynı) ve en az gözlem
BETA_DAYS = 250
BETA_MIN = 120
#: Hissenin satır üretmesi için gereken en az geçmiş (işlem günü)
MIN_HISTORY = 126
#: İşlem görmeyen günlerde fiyatın en çok kaç gün taşınacağı
FILL_LIMIT = 5
#: Ham değeriyle de (sıraya çevrilmeden) giren hisse özellikleri: getiri aralığı tahmini
#: için ölçek gerekir (oynak hissenin aralığı geniştir)
RAW_FEATURES = ("vol_21", "vol_63", "idio_vol", "beta_piyasa", "ret_21", "ret_63")
#: Endekse giriş günü bilinmeyen piyasada hissenin kullanılması için işlem hacmine göre
#: girmesi gereken üst dilim (0,5 = üst yarı) ve hacim ortalamasının gün sayısı
LIQUID_SHARE = 0.5
LIQUID_DAYS = 63
#: Günlük tahmin için okunacak geçmiş (takvim günü): 1 yıllık getiri + 1 yıllık beta
PREDICT_LOOKBACK_DAYS = 800


def horizon_days(key: str) -> int:
    try:
        return HORIZONS[key]
    except KeyError:
        known = ", ".join(HORIZONS)
        raise ValueError(f"Bilinmeyen süre: {key}. Seçenekler: {known}") from None


@dataclass
class Panel:
    """Bir piyasanın tüm hisselerinin gün × hisse tabloları."""

    market: Market
    bars: dict[str, pd.DataFrame]
    dates: pd.DatetimeIndex
    close: pd.DataFrame
    volume: pd.DataFrame
    benchmark: pd.Series
    #: Etken adı → (gün dizinli kapanış/düzey, "return" | "change")
    factors: dict[str, tuple[pd.Series, str]] = field(default_factory=dict)
    sectors: Mapping[str, str] = field(default_factory=dict)
    entry_dates: Mapping[str, date] = field(default_factory=dict)

    @property
    def symbols(self) -> list[str]:
        return list(self.close.columns)


def make_panel(
    market: Market,
    bars: Mapping[str, pd.DataFrame],
    benchmark: pd.DataFrame,
    factors: Mapping[str, pd.DataFrame] | None = None,
    sectors: Mapping[str, str] | None = None,
    entry_dates: Mapping[str, date] | None = None,
) -> Panel:
    frames = {s: b for s, b in sorted(bars.items()) if not b.empty}
    if not frames:
        raise ValueError("Tahmin için hisse verisi yok")
    if benchmark.empty:
        raise ValueError("Tahmin için kıyaslama serisi gerekli")
    dates = pd.DatetimeIndex(sorted(set().union(*(set(b["date"]) for b in frames.values()))))
    close = pd.DataFrame({s: b.set_index("date")["close"] for s, b in frames.items()}).reindex(
        dates
    )
    volume = pd.DataFrame({s: b.set_index("date")["volume"] for s, b in frames.items()}).reindex(
        dates
    )
    series = {}
    for key, frame in (factors or {}).items():
        if not frame.empty:
            kind = FACTORS[key].kind if key in FACTORS else "return"
            series[key] = (frame.set_index("date")["close"], kind)
    return Panel(
        market=market,
        bars=frames,
        dates=dates,
        close=close,
        volume=volume,
        benchmark=_align(benchmark.set_index("date")["close"], dates),
        factors=series,
        sectors=dict(sectors or {}),
        entry_dates=dict(entry_dates or {}),
    )


def load_panel(
    store: BarStore,
    data_dir: Path,
    market: Market,
    benchmark: str,
    start: date | None = None,
) -> Panel:
    """Depodaki hisse, kıyaslama ve etken verisinden panel."""
    bars = {s: store.read(market, s, start=start) for s in store.symbols(market)}
    factors = {k: store.read(Market.FACTOR, k, start=start) for k in factor_keys(market)}
    return make_panel(
        market,
        bars,
        store.read(Market.INDEX, benchmark, start=start),
        factors,
        load_sectors(data_dir, market),
        load_entry_dates(data_dir, market),
    )


def _align(series: pd.Series, dates: pd.DatetimeIndex) -> pd.Series:
    """Seriyi verilen günlere, her gün için o güne kadarki son değerle hizalar."""
    series = series[~series.index.duplicated(keep="last")].sort_index()
    return series.reindex(series.index.union(dates)).ffill().reindex(dates)


def _rolling(frame: pd.DataFrame | pd.Series, window: int, minimum: int):
    return frame.rolling(window, min_periods=minimum)


def rolling_beta(
    y: pd.DataFrame, x: pd.Series, window: int = BETA_DAYS, minimum: int = BETA_MIN
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Her hisse için kayan pencerede `y = a + b·x` eğimi ve kalıntı varyansı.

    Yalnızca hissenin ve `x`'in birlikte gözlendiği günler sayılır.
    """
    both = y.notna() & x.notna().to_numpy()[:, None]
    xs = pd.DataFrame(
        np.where(both, x.to_numpy()[:, None], np.nan), index=y.index, columns=y.columns
    )
    ys = y.where(both)

    def mean(frame: pd.DataFrame) -> pd.DataFrame:
        return _rolling(frame, window, minimum).mean()

    mx, my = mean(xs), mean(ys)
    cov = mean(xs * ys) - mx * my
    var_x = mean(xs * xs) - mx * mx
    var_y = mean(ys * ys) - my * my
    beta = cov / var_x.where(var_x > 1e-12)
    resid = (var_y - beta * cov).clip(lower=0)
    return beta, resid


def eligibility(panel: Panel) -> pd.DataFrame:
    """(gün, hisse): hisse o gün kullanılabilir mi (bkz. modül açıklaması)?"""
    traded = panel.close.notna()
    allowed = traded.copy()
    if panel.entry_dates:
        for symbol, entry in panel.entry_dates.items():
            if symbol in allowed.columns:
                allowed.loc[panel.dates < pd.Timestamp(entry), symbol] = False
        return allowed
    value = (panel.close * panel.volume).where(traded)
    average = _rolling(value, LIQUID_DAYS, LIQUID_DAYS * 2 // 3).mean()
    rank = average.rank(axis=1, ascending=False, pct=True)
    return allowed & (rank <= LIQUID_SHARE)


def _per_stock(panel: Panel, compute) -> pd.DataFrame:
    """Hissenin kendi işlem günleri üzerinde hesaplanan bir göstergeyi panele yayar."""
    columns = {}
    for symbol, bars in panel.bars.items():
        values = compute(bars)
        columns[symbol] = pd.Series(values.to_numpy(), index=bars["date"])
    return pd.DataFrame(columns).reindex(panel.dates)[panel.symbols]


def _ratio(a: pd.Series, b: pd.Series) -> pd.Series:
    return (a / b).replace([np.inf, -np.inf], np.nan)


@dataclass
class FeatureSet:
    """Panelden hesaplanmış özellikler; satırlar `rows` ile üretilir."""

    dates: pd.DatetimeIndex
    symbols: list[str]
    #: Hisse düzeyindeki özellikler: ad → (gün, hisse) dizisi
    stock: dict[str, np.ndarray]
    #: Gün düzeyindeki özellikler (gün × ad)
    common: pd.DataFrame
    #: Satır üretilebilir mi (gün, hisse)
    valid: np.ndarray
    log_close: pd.DataFrame
    log_benchmark: pd.Series

    @property
    def columns(self) -> list[str]:
        return [*self.stock, *self.common.columns]

    def labels(self, horizon: int) -> tuple[np.ndarray, np.ndarray]:
        """`horizon` işlem günü sonraki kapanışa kadar (hisse getirisi, endeksi aşan kısım)."""
        ahead = self.log_close.shift(-horizon) - self.log_close
        bench = self.log_benchmark.shift(-horizon) - self.log_benchmark
        excess = ahead.sub(bench, axis=0)
        return ahead.to_numpy(dtype="float64"), excess.to_numpy(dtype="float64")

    def rows(self, positions: np.ndarray | list[int], horizon: int | None = None) -> pd.DataFrame:
        """Seçilen günlerin (dizin konumu) geçerli satırları.

        `horizon` verilirse hedef sütunları da eklenir: `getiri`, `fazla` (endeksi aşan)
        ve `hedef_gun` (hedefin kesinleştiği gün; sonu görülmemişse NaT).
        """
        positions = np.asarray(positions, dtype=int)
        n = len(self.symbols)
        mask = self.valid[positions].ravel()
        data: dict[str, np.ndarray] = {
            "date": np.repeat(self.dates[positions].to_numpy(), n)[mask],
            "symbol": np.tile(np.array(self.symbols, dtype=object), len(positions))[mask],
        }
        for name, values in self.stock.items():
            data[name] = values[positions].ravel()[mask]
        common = np.repeat(self.common.to_numpy(dtype="float32")[positions], n, axis=0)[mask]
        for i, name in enumerate(self.common.columns):
            data[name] = common[:, i]
        if horizon is not None:
            ahead, excess = self.labels(horizon)
            data["getiri"] = ahead[positions].ravel()[mask]
            data["fazla"] = excess[positions].ravel()[mask]
            target = positions + horizon
            known = target < len(self.dates)
            days = np.full(len(positions), np.datetime64("NaT", "ns"), dtype="datetime64[ns]")
            days[known] = self.dates[target[known]].to_numpy()
            data["hedef_gun"] = np.repeat(days, n)[mask]
        return pd.DataFrame(data)


def build_features(panel: Panel) -> FeatureSet:
    """Panelden tüm özellikleri hesaplar."""
    dates, symbols = panel.dates, panel.symbols
    traded = panel.close.notna()
    filled = panel.close.ffill(limit=FILL_LIMIT)
    log_close = np.log(filled)
    daily = log_close.diff().where(traded)
    bench = panel.benchmark
    log_bench = np.log(bench)
    bench_daily = log_bench.diff()

    valid = traded & (traded.cumsum() >= MIN_HISTORY) & eligibility(panel)
    valid &= bench.notna().to_numpy()[:, None]

    stock: dict[str, pd.DataFrame] = {}
    for n in (5, 21, 63, 126, 252):
        stock[f"ret_{n}"] = log_close - log_close.shift(n)
    stock["mom_12_1"] = log_close.shift(21) - log_close.shift(252)
    stock["vol_21"] = _rolling(daily, 21, 17).std()
    stock["vol_63"] = _rolling(daily, 63, 50).std()
    stock["rsi_14"] = _per_stock(panel, lambda b: rsi(b["close"], 14))
    sma50 = _rolling(filled, 50, 40).mean()
    sma200 = _rolling(filled, 200, 160).mean()
    stock["sma50_uzaklik"] = filled / sma50 - 1
    stock["sma200_uzaklik"] = filled / sma200 - 1
    stock["sma50_200"] = sma50 / sma200 - 1
    stock["atr_oran"] = _per_stock(panel, lambda b: atr(b, 14) / b["close"])
    stock["hacim_oran"] = _per_stock(
        panel, lambda b: _ratio(b["volume"], b["volume"].rolling(20, min_periods=15).mean())
    )
    stock["islem_hacmi"] = _per_stock(
        panel, lambda b: np.log1p((b["close"] * b["volume"]).rolling(21, min_periods=15).mean())
    )
    stock["zirve_uzaklik"] = _per_stock(
        panel, lambda b: b["close"] / b["close"].rolling(252, min_periods=200).max() - 1
    )
    stock["dip_uzaklik"] = _per_stock(
        panel, lambda b: b["close"] / b["close"].rolling(252, min_periods=200).min() - 1
    )
    stock["macd_oran"] = _per_stock(panel, lambda b: macd(b["close"])["hist"] / b["close"])
    for n in (21, 63, 252):
        stock[f"fazla_{n}"] = stock[f"ret_{n}"].sub(log_bench - log_bench.shift(n), axis=0)

    beta, resid = rolling_beta(daily, bench_daily)
    stock["beta_piyasa"] = beta
    stock["idio_vol"] = np.sqrt(resid)

    common: dict[str, pd.Series] = {}
    for key, (series, kind) in panel.factors.items():
        level = _align(series, dates)
        move = np.log(level) if kind == "return" else level
        factor_daily = move.diff()
        factor_beta, _ = rolling_beta(daily, factor_daily)
        stock[f"beta_{key}"] = factor_beta
        for n in (5, 21, 63):
            common[f"{key}_{n}"] = move - move.shift(n)
        stock[f"itki_{key}"] = factor_beta.mul(common[f"{key}_21"], axis=0)
        if kind == "change":
            common[f"{key}_duzey"] = level

    sector_of = pd.Series({s: panel.sectors.get(s) for s in symbols}, dtype=object)
    for n in (21, 63):
        ret = stock[f"ret_{n}"].where(valid)
        relative = pd.DataFrame(np.nan, index=dates, columns=symbols)
        for sector in sector_of.dropna().unique():
            members = list(sector_of[sector_of == sector].index)
            if len(members) >= 2:
                relative[members] = ret[members].sub(ret[members].mean(axis=1), axis=0)
        stock[f"sektor_{n}"] = relative

    common["piyasa_21"] = log_bench - log_bench.shift(21)
    common["piyasa_63"] = log_bench - log_bench.shift(63)
    common["piyasa_vol_21"] = _rolling(bench_daily, 21, 17).std()
    common["piyasa_zirve"] = bench / _rolling(bench, 252, 200).max() - 1
    common["piyasa_sma200"] = bench / _rolling(bench, 200, 160).mean() - 1
    above = (
        (stock["sma200_uzaklik"] > 0)
        .astype("float64")
        .where(valid & stock["sma200_uzaklik"].notna())
    )
    common["genislik_200"] = above.mean(axis=1)
    common["dagilim_21"] = stock["ret_21"].where(valid).std(axis=1)
    quarter = 365.25 / 4
    common["ceyrek_konum"] = pd.Series(((dates.day_of_year - 1) % quarter) / quarter, index=dates)

    # Tablolar sırayla işlenip bırakılır (ABD'de 500 hisse × 15 yıl: bellek tasarrufu)
    ranked: dict[str, np.ndarray] = {}
    raw: dict[str, np.ndarray] = {}
    for name in list(stock):
        frame = stock.pop(name).where(valid)
        ranked[f"sira_{name}"] = frame.rank(axis=1, pct=True).to_numpy(dtype="float32")
        if name in RAW_FEATURES:
            raw[name] = frame.to_numpy(dtype="float32")
        del frame
    features = {**ranked, **{name: raw[name] for name in RAW_FEATURES}}

    return FeatureSet(
        dates=dates,
        symbols=symbols,
        stock=features,
        common=pd.DataFrame(common, index=dates).astype("float64"),
        valid=valid.to_numpy(dtype=bool),
        log_close=log_close,
        log_benchmark=log_bench,
    )
