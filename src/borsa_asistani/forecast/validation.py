"""Yıl yıl ileri yürüyen deneme (walk-forward), isabet ölçüleri ve başarı ölçütü.

Deneme, gerçek kullanımı taklit eder: her test yılı için model yalnızca o yıldan
önce **sonucu kesinleşmiş** satırlarla eğitilir. Bir satırın hedefi `H` gün sonraki
kapanışa bağlı olduğundan, test başlangıcından önceki son `H` günün satırları
eğitime alınmaz (sızıntı boşluğu). Sonra o yılın her günü için tahmin üretilir.

Başarı ölçütü (ROADMAP.md, "Faz 9 başarı ölçütü"; sonuçlar görülmeden yazıldı):
modelin seçtiği hisseleri her `H` günde bir yenileyen strateji, 2020'den bu yana
maliyetler sonrası trend stratejisinden **yüksek Sharpe** ve **daha kötü olmayan en
büyük düşüş** göstermeli. Geçmeyen piyasa/süre için model kullanılmaz.
"""

import math
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from borsa_asistani.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from borsa_asistani.backtest.metrics import SeriesStats, series_stats
from borsa_asistani.forecast.calibration import fit_calibration
from borsa_asistani.forecast.features import FeatureSet, Panel, eligibility, horizon_days
from borsa_asistani.forecast.model import ROUNDS, fit
from borsa_asistani.strategies.base import Strategy
from borsa_asistani.strategies.trend import TrendFollowing
from borsa_asistani.trading.risk import RiskConfig

#: Test döneminin başı (ölçütte yazılı)
TEST_START = date(2020, 1, 1)
#: Eğitimde her kaçıncı günün satırı alınır (komşu günler neredeyse aynı bilgiyi taşır)
TRAIN_STRIDE = 5
#: Modelin stratejisi: en çok kaç hisse, aynı sektörden en fazla kaç, en düşük olasılık
TOP_N = 10
SECTOR_LIMIT = 3
MIN_PROBABILITY = 0.5

Progress = Callable[[str], None]


def _quiet(_: str) -> None:
    pass


def select(
    probabilities: pd.Series,
    sectors: Mapping[str, str],
    top_n: int = TOP_N,
    sector_limit: int = SECTOR_LIMIT,
    minimum: float = MIN_PROBABILITY,
) -> list[str]:
    """Olasılığı en yüksek, eşiği geçen, sektör sınırına uyan en çok `top_n` hisse."""
    chosen: list[str] = []
    count: Counter[str] = Counter()
    ordered = (
        probabilities[probabilities > minimum]
        .sort_index()
        .sort_values(ascending=False, kind="stable")
    )
    for symbol in ordered.index:
        sector = sectors.get(symbol)
        if sector is not None and count[sector] >= sector_limit:
            continue
        chosen.append(symbol)
        count[sector] += 1 if sector is not None else 0
        if len(chosen) >= top_n:
            break
    return chosen


def rebalance_days(dates: pd.Series | pd.DatetimeIndex, step: int) -> list[pd.Timestamp]:
    """Tahmin günlerinden her `step` günde bir olanlar (ilk günden başlayarak)."""
    unique = pd.DatetimeIndex(sorted(set(pd.DatetimeIndex(dates))))
    return list(unique[::step])


class ModelSelection(Strategy):
    """Önceden üretilmiş tahminlerle her `step` günde bir en iyi hisseleri tutan strateji.

    Yalnızca backtest içindir: seçim, hisseleri birbirine göre sıraladığı için
    `universe_signals` ile yapılır.
    """

    name = "model"
    title = "Tahmin modeli"
    description = "Endeksi geçme olasılığı en yüksek hisseleri tutar; süre dolunca yeniler."

    def __init__(self, picks: Mapping[pd.Timestamp, Mapping[str, float]], horizon: str):
        self.horizon = horizon
        self._picks = dict(sorted(picks.items()))

    def signals(self, bars: pd.DataFrame) -> pd.DataFrame:
        raise TypeError("Tahmin modeli hisseleri birlikte değerlendirir: universe_signals")

    def universe_signals(self, universe: Mapping[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
        days = pd.DatetimeIndex(list(self._picks))
        out = {}
        for symbol, bars in universe.items():
            held = pd.Series([symbol in self._picks[d] for d in days], index=days, dtype="float64")
            score = pd.Series(
                [self._picks[d].get(symbol, np.nan) for d in days], index=days, dtype="float64"
            )
            dates = pd.DatetimeIndex(bars["date"])
            frame = pd.DataFrame(
                {
                    "date": dates,
                    "hold": _carry(held, dates).fillna(0.0).astype(bool).to_numpy(),
                    "score": _carry(score, dates).to_numpy(),
                }
            )
            out[symbol] = frame
        return out


def _carry(series: pd.Series, dates: pd.DatetimeIndex) -> pd.Series:
    """Yenileme günündeki değeri bir sonraki yenilemeye kadar taşır."""
    if series.empty:
        return pd.Series(np.nan, index=dates)
    return series.reindex(series.index.union(dates)).ffill().reindex(dates)


@dataclass(frozen=True, slots=True)
class Accuracy:
    """Tahminlerin isabeti (yalnızca sonucu bilinen satırlar)."""

    count: int
    #: Sıralama gücü: rastgele seçilen bir kazanan hissenin olasılığı bir kaybedeninkinden
    #: yüksek mi? 0,5 = yazı-tura, 1 = kusursuz
    auc: float
    #: Olasılık %50'nin üstündeyken hissenin gerçekten endeksi geçme oranı
    hit_rate: float
    #: Bütün satırlarda endeksi geçenlerin oranı (kıyas)
    base_rate: float
    #: Her gün olasılık ile gerçekleşen fazla getiri arasındaki sıra korelasyonunun ortalaması
    ic: float
    #: Ortalama karesel hata (olasılık ile 0/1 sonuç); 0,25 = hep %50 demek
    brier: float
    #: Getirinin %10–%90 aralığında kalma oranı (hedef ~%80)
    coverage: float
    #: Modelin seçtiği hisselerin (yenileme günlerinde) endeksi geçme oranı ve
    #: ortalama fazla getirisi; tüm hisselerin ortalama fazla getirisiyle karşılaştırılır
    picks: int = 0
    pick_hit_rate: float = math.nan
    pick_excess: float = math.nan
    all_excess: float = math.nan


def auc_score(score: np.ndarray, positive: np.ndarray) -> float:
    n_pos = int(positive.sum())
    n_neg = len(positive) - n_pos
    if n_pos == 0 or n_neg == 0:
        return math.nan
    ranks = pd.Series(score).rank().to_numpy()
    return float((ranks[positive].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))


def _daily_ic(frame: pd.DataFrame) -> float:
    values = []
    for _, day in frame.groupby("date"):
        if len(day) >= 5 and day["olasilik"].nunique() > 1 and day["fazla"].nunique() > 1:
            values.append(day["olasilik"].rank().corr(day["fazla"].rank()))
    return float(np.nanmean(values)) if values else math.nan


def accuracy(
    predictions: pd.DataFrame,
    picks: Mapping[pd.Timestamp, Mapping[str, float]] | None = None,
) -> Accuracy:
    """Tahmin tablosunun (`olasilik`, `alt`, `ust`, `getiri`, `fazla`) isabeti."""
    known = predictions.dropna(subset=["fazla", "getiri"])
    if known.empty:
        return Accuracy(0, math.nan, math.nan, math.nan, math.nan, math.nan, math.nan)
    prob = known["olasilik"].to_numpy()
    won = (known["fazla"] > 0).to_numpy()
    confident = prob > MIN_PROBABILITY
    realized = np.expm1(known["getiri"].to_numpy())
    result = Accuracy(
        count=len(known),
        auc=auc_score(prob, won),
        hit_rate=float(won[confident].mean()) if confident.any() else math.nan,
        base_rate=float(won.mean()),
        ic=_daily_ic(known),
        brier=float(np.mean((prob - won) ** 2)),
        coverage=float(np.mean((realized >= known["alt"]) & (realized <= known["ust"]))),
        all_excess=float(np.expm1(known["fazla"]).mean()),
    )
    if not picks:
        return result
    indexed = known.set_index(["date", "symbol"])["fazla"]
    chosen = [
        indexed.get((day, symbol))
        for day, symbols in picks.items()
        for symbol in symbols
        if (day, symbol) in indexed.index
    ]
    chosen = np.array([v for v in chosen if v is not None and not math.isnan(v)])
    if len(chosen) == 0:
        return result
    return Accuracy(
        **{
            **asdict(result),
            "picks": len(chosen),
            "pick_hit_rate": float((chosen > 0).mean()),
            "pick_excess": float(np.expm1(chosen).mean()),
        }
    )


def walk_forward(
    features: FeatureSet,
    horizon: str,
    start: date = TEST_START,
    stride: int = TRAIN_STRIDE,
    threads: int = 0,
    rounds: int = ROUNDS,
    progress: Progress = _quiet,
) -> pd.DataFrame:
    """Test döneminin her günü için, o güne kadar sonucu bilinen veriyle eğitilmiş
    modelin tahminleri (`date`, `symbol`, `olasilik`, `alt`, `orta`, `ust`, `getiri`,
    `fazla`, `hedef_gun`)."""
    days = horizon_days(horizon)
    dates = features.dates
    first = int(dates.searchsorted(pd.Timestamp(start)))
    if first >= len(dates):
        raise ValueError("Test dönemi için veri yok")
    folds: list[tuple[pd.Timestamp, pd.DataFrame]] = []
    for year in sorted(set(dates[first:].year)):
        lo = max(first, int(dates.searchsorted(pd.Timestamp(year, 1, 1))))
        hi = int(dates.searchsorted(pd.Timestamp(year + 1, 1, 1)))
        # Hedefi test başlangıcından önce kesinleşen satırlar: konum + gün < lo
        train = features.rows(np.arange(0, max(lo - days, 0), stride), days)
        train = train.dropna(subset=["getiri", "fazla"])
        if len(train) < 1000:
            progress(f"{year}: eğitim için yeterli satır yok, atlandı")
            continue
        model = fit(train, horizon, features.columns, threads=threads, rounds=rounds)
        test = features.rows(np.arange(lo, hi), days)
        if test.empty:
            continue
        predicted = model.predict(test, calibrated=False)
        folds.append(
            (
                dates[lo],
                pd.concat(
                    [test[["date", "symbol", "getiri", "fazla", "hedef_gun"]], predicted], axis=1
                ),
            )
        )
        progress(
            f"{year}: {len(train):,} satırla eğitildi (son hedef günü {model.trained_until}), "
            f"{len(test):,} tahmin"
        )
    if not folds:
        raise ValueError("Deneme yapılamadı: eğitim için yeterli geçmiş yok")
    return _calibrate_folds(folds)


RAW_COLUMNS = {f"ham_{c}": c for c in ("olasilik", "alt", "orta", "ust")}


def raw_predictions(predictions: pd.DataFrame) -> pd.DataFrame:
    """Ayarlanmamış (ham) tahmin sütunlarıyla tablo; ayarın yeniden hesaplanması için."""
    return predictions.drop(columns=list(RAW_COLUMNS.values())).rename(columns=RAW_COLUMNS)


def _calibrate_folds(folds: list[tuple[pd.Timestamp, pd.DataFrame]]) -> pd.DataFrame:
    """Her yılın tahminlerini, yalnızca o yıldan önce sonucu kesinleşmiş önceki yılların
    tahminleriyle ayarlar (ilk yıl ayarsız kalır). Ham değerler `ham_*` sütunlarındadır."""
    out = []
    history = pd.concat([frame for _, frame in folds], ignore_index=True)
    for start, frame in folds:
        earlier = history[history["hedef_gun"] < start]
        calibrated = fit_calibration(earlier).apply(frame)
        for raw, column in RAW_COLUMNS.items():
            calibrated[raw] = frame[column]
        out.append(calibrated)
    return pd.concat(out, ignore_index=True)


def make_picks(
    predictions: pd.DataFrame, horizon: str, sectors: Mapping[str, str]
) -> dict[pd.Timestamp, dict[str, float]]:
    """Her `H` günde bir seçilen hisseler ve olasılıkları."""
    days = rebalance_days(predictions["date"], horizon_days(horizon))
    by_day = {d: g.set_index("symbol")["olasilik"] for d, g in predictions.groupby("date")}
    picks = {}
    for day in days:
        probabilities = by_day[day]
        picks[day] = {s: float(probabilities[s]) for s in select(probabilities, sectors)}
    return picks


def strategy_config(
    initial_cash: float, commission: float, slippage: float, market, start: date = TEST_START
) -> BacktestConfig:
    """Ölçütteki ortak kurallar: 10 pozisyon, eşit ağırlık, sektör sınırı 3, stop yok."""
    return BacktestConfig(
        initial_cash=initial_cash,
        commission_rate=commission,
        slippage=slippage,
        start=start,
        risk=RiskConfig(max_positions=TOP_N, stop_atr=None, max_per_sector=SECTOR_LIMIT),
        market=market,
    )


def run_strategy(
    strategy: Strategy, panel: Panel, config: BacktestConfig, benchmark: pd.DataFrame
) -> BacktestResult:
    return run_backtest(
        strategy,
        panel.bars,
        config,
        benchmark=benchmark,
        benchmark_name="endeks",
        sectors=panel.sectors,
        entry_dates=panel.entry_dates,
        eligible=eligibility(panel),
    )


def run_trend(panel: Panel, config: BacktestConfig, benchmark: pd.DataFrame) -> BacktestResult:
    return run_strategy(TrendFollowing(), panel, config, benchmark)


@dataclass
class Evaluation:
    horizon: str
    start: str
    end: str
    model: SeriesStats
    trend: SeriesStats
    benchmark: SeriesStats | None
    accuracy: Accuracy
    passed: bool
    folds: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "horizon": self.horizon,
            "start": self.start,
            "end": self.end,
            "model": asdict(self.model),
            "trend": asdict(self.trend),
            "benchmark": asdict(self.benchmark) if self.benchmark else None,
            "accuracy": asdict(self.accuracy),
            "passed": self.passed,
            "folds": self.folds,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Evaluation":
        return cls(
            horizon=data["horizon"],
            start=data["start"],
            end=data["end"],
            model=SeriesStats(**data["model"]),
            trend=SeriesStats(**data["trend"]),
            benchmark=SeriesStats(**data["benchmark"]) if data.get("benchmark") else None,
            accuracy=Accuracy(**data["accuracy"]),
            passed=data["passed"],
            folds=data.get("folds", 0),
            notes=list(data.get("notes", [])),
        )


def passes(model: SeriesStats, trend: SeriesStats) -> bool:
    """Ölçüt: Sharpe trendinkinden yüksek VE en büyük düşüş trendinkinden kötü değil."""
    return model.sharpe > trend.sharpe and model.max_drawdown >= trend.max_drawdown


def evaluate(
    panel: Panel,
    features: FeatureSet,
    horizon: str,
    config: BacktestConfig,
    benchmark: pd.DataFrame,
    trend: BacktestResult,
    threads: int = 0,
    rounds: int = ROUNDS,
    progress: Progress = _quiet,
) -> tuple[Evaluation, pd.DataFrame]:
    """Bir sürenin deneme sonucu ve test dönemi tahminleri."""
    predictions = walk_forward(
        features,
        horizon,
        start=config.start or TEST_START,
        threads=threads,
        rounds=rounds,
        progress=progress,
    )
    picks = make_picks(predictions, horizon, panel.sectors)
    result = run_strategy(ModelSelection(picks, horizon), panel, config, benchmark)
    model_stats = series_stats(result.equity)
    trend_stats = series_stats(trend.equity)
    folds = predictions["date"].dt.year.nunique()
    evaluation = Evaluation(
        horizon=horizon,
        start=str(result.equity.index[0].date()),
        end=str(result.equity.index[-1].date()),
        model=model_stats,
        trend=trend_stats,
        benchmark=series_stats(result.benchmark) if result.benchmark is not None else None,
        accuracy=accuracy(predictions, picks),
        passed=passes(model_stats, trend_stats),
        folds=folds,
    )
    return evaluation, predictions
