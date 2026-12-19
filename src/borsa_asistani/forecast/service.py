"""Tahmin modellerinin eğitimi, saklanması ve günlük kullanımı.

Modeller `<veri>/modeller/<PİYASA>/<süre>/` altında, deneme sonuçları
`<veri>/modeller/<PİYASA>/degerlendirme.json` dosyasında tutulur. Eğitim her seferinde
önce yıl yıl denemeyi yapar (başarı ölçütü), sonra son modeli bütün veriyle eğitir ve
olasılık/aralık ayarını denemenin görülmemiş dönem tahminlerinden çıkarır.
"""

import json
import shutil
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

from borsa_asistani.core.config import Settings
from borsa_asistani.core.logger import get_logger
from borsa_asistani.core.markets import Market
from borsa_asistani.forecast.calibration import fit_calibration
from borsa_asistani.forecast.features import (
    HORIZON_TITLES,
    HORIZONS,
    PREDICT_LOOKBACK_DAYS,
    build_features,
    horizon_days,
    load_panel,
)
from borsa_asistani.forecast.model import HorizonModel, fit
from borsa_asistani.forecast.records import record, score
from borsa_asistani.forecast.validation import (
    TEST_START,
    TRAIN_STRIDE,
    Evaluation,
    evaluate,
    raw_predictions,
    run_trend,
    strategy_config,
)
from borsa_asistani.storage.bars import BarStore

log = get_logger(__name__)

MODEL_FOLDER = "modeller"
EVALUATION_FILE = "degerlendirme.json"
#: Model bundan eskiyse yeniden eğitilir (gün)
RETRAIN_DAYS = 28

Progress = Callable[[str], None]


def _quiet(_: str) -> None:
    pass


def model_dir(data_dir: Path, market: Market) -> Path:
    return Path(data_dir) / MODEL_FOLDER / market.value


@dataclass
class MarketModels:
    market: Market
    models: dict[str, HorizonModel] = field(default_factory=dict)
    evaluations: dict[str, Evaluation] = field(default_factory=dict)
    trained_at: datetime | None = None

    def approved(self, horizon: str) -> bool:
        """Süre için başarı ölçütünü geçmiş bir model var mı?"""
        evaluation = self.evaluations.get(horizon)
        return horizon in self.models and evaluation is not None and evaluation.passed


def load_models(data_dir: Path, market: Market) -> MarketModels:
    """Kayıtlı modeller ve deneme sonuçları (yoksa boş)."""
    folder = model_dir(data_dir, market)
    info_file = folder / EVALUATION_FILE
    if not info_file.exists():
        return MarketModels(market)
    info = json.loads(info_file.read_text(encoding="utf-8"))
    evaluations = {h: Evaluation.from_dict(e) for h, e in info.get("horizons", {}).items()}
    models = {}
    for horizon in evaluations:
        if (folder / horizon / "bilgi.json").exists():
            models[horizon] = HorizonModel.load(folder / horizon)
    return MarketModels(
        market=market,
        models=models,
        evaluations=evaluations,
        trained_at=datetime.fromisoformat(info["trained_at"]),
    )


def trained_at(data_dir: Path, market: Market) -> datetime | None:
    info_file = model_dir(data_dir, market) / EVALUATION_FILE
    if not info_file.exists():
        return None
    return datetime.fromisoformat(json.loads(info_file.read_text(encoding="utf-8"))["trained_at"])


def needs_training(
    data_dir: Path, market: Market, now: datetime | None = None, max_age: int = RETRAIN_DAYS
) -> bool:
    """Model yok mu ya da `max_age` günden eski mi?"""
    stamp = trained_at(data_dir, market)
    now = now or datetime.now(UTC)
    return stamp is None or now - stamp > timedelta(days=max_age)


def train_market(
    store: BarStore,
    settings: Settings,
    market: Market,
    horizons: Iterable[str] | None = None,
    threads: int = 0,
    progress: Progress = _quiet,
    start: date = TEST_START,
    rounds: int | None = None,
) -> MarketModels:
    """Yıl yıl dener, son modelleri eğitir ve kaydeder (eski modellerin yerine geçer).

    `horizons` verilirse yalnızca o süreler yeniden eğitilir; diğerleri olduğu gibi kalır.
    """
    chosen = list(horizons) if horizons is not None else list(HORIZONS)
    for horizon in chosen:
        horizon_days(horizon)  # geçerli mi?
    extra = {"rounds": rounds} if rounds is not None else {}
    cfg = settings.market_config(market)
    bench = store.read(Market.INDEX, cfg.benchmark)
    panel = load_panel(store, settings.data_dir, market, cfg.benchmark)
    progress(f"{len(panel.symbols)} hisse, {panel.dates[0].date()} – {panel.dates[-1].date()}")
    features = build_features(panel)
    config = strategy_config(cfg.initial_cash, cfg.commission_rate, cfg.slippage, market, start)
    progress("Kıyas: trend stratejisi deneniyor...")
    trend = run_trend(panel, config, bench)

    folder = model_dir(settings.data_dir, market)
    staging = folder.with_name(f"{folder.name}.yeni")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    previous = load_models(settings.data_dir, market)
    evaluations = dict(previous.evaluations)
    for horizon in previous.models:
        if horizon not in chosen:
            shutil.copytree(folder / horizon, staging / horizon)

    for horizon in chosen:
        title = HORIZON_TITLES[horizon]
        progress(f"{title}: yıl yıl deneme (2020'den bugüne)...")
        evaluation, predictions = evaluate(
            panel,
            features,
            horizon,
            config,
            bench,
            trend,
            threads=threads,
            progress=progress,
            **extra,
        )
        days = horizon_days(horizon)
        rows = features.rows(np.arange(0, len(features.dates) - days, TRAIN_STRIDE), days)
        model = fit(rows, horizon, features.columns, threads=threads, **extra)
        model.calibration = fit_calibration(raw_predictions(predictions))
        model.save(staging / horizon)
        evaluations[horizon] = evaluation
        verdict = "GEÇTİ" if evaluation.passed else "geçmedi"
        model_sharpe = f"{evaluation.model.sharpe:.2f}".replace(".", ",")
        trend_sharpe = f"{evaluation.trend.sharpe:.2f}".replace(".", ",")
        progress(f"{title}: ölçüt {verdict} (Sharpe {model_sharpe}, trend {trend_sharpe})")

    stamp = datetime.now(UTC)
    info = {
        "market": market.value,
        "trained_at": stamp.isoformat(),
        "horizons": {h: e.to_dict() for h, e in evaluations.items()},
    }
    (staging / EVALUATION_FILE).write_text(
        json.dumps(info, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    old = folder.with_name(f"{folder.name}.eski")
    shutil.rmtree(old, ignore_errors=True)
    if folder.exists():
        folder.rename(old)
    staging.rename(folder)
    shutil.rmtree(old, ignore_errors=True)
    return load_models(settings.data_dir, market)


def prediction_position(valid: np.ndarray, recent: int = 10, share: float = 0.5) -> int:
    """Tahmin günü: son günlerdeki en kalabalık günün en az yarısı kadar hissenin verisi
    olan en son gün. Bir kısım hissenin verisi daha yeni olsa da (ör. güncelleme yarıda
    kesildi) tahmin, hisselerin çoğunun görüldüğü güne yapılır."""
    counts = valid.sum(axis=1)
    if len(counts) == 0:
        raise ValueError("Tahmin için veri yok")
    enough = np.flatnonzero(counts >= share * counts[-recent:].max())
    return int(enough[-1])


def predict_latest(
    store: BarStore, settings: Settings, market: Market, models: MarketModels
) -> pd.DataFrame:
    """Son işlem günü için her hissenin her süredeki tahmini.

    Sütunlar: `date`, `symbol`, `horizon`, `olasilik`, `alt`, `orta`, `ust`.
    """
    columns = ["date", "symbol", "horizon", "olasilik", "alt", "orta", "ust"]
    cfg = settings.market_config(market)
    bench = store.read(Market.INDEX, cfg.benchmark)
    if bench.empty or not models.models:
        return pd.DataFrame(columns=columns)
    start = bench["date"].iloc[-1].date() - timedelta(days=PREDICT_LOOKBACK_DAYS)
    panel = load_panel(store, settings.data_dir, market, cfg.benchmark, start=start)
    features = build_features(panel)
    rows = features.rows([prediction_position(features.valid)])
    if rows.empty:
        return pd.DataFrame(columns=columns)
    out = []
    for horizon, model in models.models.items():
        predicted = model.predict(rows)
        predicted.insert(0, "horizon", horizon)
        predicted.insert(0, "symbol", rows["symbol"].to_numpy())
        predicted.insert(0, "date", rows["date"].to_numpy())
        out.append(predicted)
    return pd.concat(out, ignore_index=True)[columns]


@dataclass(frozen=True, slots=True)
class DailyForecast:
    market: Market
    scored: int
    recorded: int
    day: date | None
    approved: list[str]


def daily_forecast(
    store: BarStore, settings: Settings, db: Session, market: Market
) -> DailyForecast:
    """Süresi dolan tahminleri puanlar, son gün için tahmin yapıp kaydeder."""
    cfg = settings.market_config(market)
    scored = score(db, store, market, cfg.benchmark)
    models = load_models(settings.data_dir, market)
    if not models.models:
        return DailyForecast(market, scored, 0, None, [])
    predictions = predict_latest(store, settings, market, models)
    approved = {h: models.approved(h) for h in models.models}
    until = {h: m.trained_until for h, m in models.models.items()}
    recorded = record(db, market, predictions, approved, until)
    day = pd.Timestamp(predictions["date"].max()).date() if not predictions.empty else None
    return DailyForecast(market, scored, recorded, day, [h for h, ok in approved.items() if ok])
