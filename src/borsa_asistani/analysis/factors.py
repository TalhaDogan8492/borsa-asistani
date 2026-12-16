"""Etken analizi: bir hissenin hareketinin ne kadarı piyasadan, sektörden, kurdan... geldi?

Yöntem (çok etkenli doğrusal model, kayan pencere):

1. Hissenin ve etkenlerin günlük logaritmik getirileri hissenin işlem günlerine
   hizalanır. Etken o gün işlem görmediyse (tatil, saat farkı) son değeri kullanılır.
   Faiz gibi düzey serilerinde getiri yerine günlük fark (puan) alınır.
2. Son `ESTIMATION_DAYS` işlem gününde en küçük kareler regresyonu:

       hisse = α + β_piyasa·piyasa + β_sektör·(sektör − piyasa) + β_kur·kur + ... + ε

   Sektör, aynı sektördeki diğer hisselerin eşit ağırlıklı ortalamasıdır; piyasadan
   arındırılarak girer (yoksa piyasa ile sektör etkiyi bölüşür, ikisi de anlamsızlaşır).
3. Pencerede (ör. son 21 işlem günü) her etkenin katkısı = β × etkenin penceredeki
   toplam getirisi. Geriye kalan (α dahil) "şirkete özel" kısımdır.

Logaritmik getiriler toplanabilir olduğundan katkıların toplamı hissenin
penceredeki getirisine tam eşittir. Ekranda yüzde değişim gösterilir; katkılar bu
değişime orantılı olarak ölçeklenir.

Sınırlar: β'lar geçmiş bir yılın ortalamasıdır, ilişki zamanla değişir. Saat farkı
(ör. BIST kapandıktan sonra oluşan petrol fiyatı) aynı gün etkisini zayıflatır;
etki ertesi güne kayarsa "şirkete özel" kısma düşer. Bu analiz geçmişi açıklar,
geleceği tahmin etmez.
"""

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

#: Pencere kısaltmaları → işlem günü
WINDOWS: dict[str, int] = {"1g": 1, "1h": 5, "1a": 21, "3a": 63}
WINDOW_TITLES: dict[str, str] = {
    "1g": "son gün",
    "1h": "son 1 hafta",
    "1a": "son 1 ay",
    "3a": "son 3 ay",
}
#: Hassasiyetlerin tahmin edildiği gün sayısı (~1 yıl)
ESTIMATION_DAYS = 250
#: Modelin kurulması için gereken en az gün
MIN_OBSERVATIONS = 120
#: Sektör etkeni için gereken en az diğer hisse
MIN_PEERS = 2
#: Bir etken serisinin kullanılması için tahmin dönemindeki en düşük doluluk oranı
MIN_COVERAGE = 0.9

MARKET = "piyasa"
SECTOR = "sektor"
SPECIFIC = "ozel"


@dataclass(frozen=True, slots=True)
class FactorInput:
    """Modele girecek bir etken: kapanış serisi ve dönüşüm türü."""

    key: str
    title: str
    #: Tarih dizinli kapanış (veya düzey) serisi
    close: pd.Series
    #: "return": logaritmik getiri; "change": düzey farkı
    kind: str = "return"


@dataclass(frozen=True, slots=True)
class Exposure:
    key: str
    title: str
    #: Hassasiyet: etken %1 (faizde 1 puan) değişince hissenin beklenen % değişimi / 100
    beta: float
    t_stat: float

    @property
    def significant(self) -> bool:
        """İstatistiksel olarak anlamlı mı (|t| ≥ 2, ~%95 güven)?"""
        return abs(self.t_stat) >= 2


@dataclass(frozen=True, slots=True)
class FactorModel:
    alpha: float
    exposures: list[Exposure]
    r_squared: float
    #: Günlük artık oynaklık (log getiri)
    residual_vol: float
    observations: int
    start: date
    end: date
    #: Günlük artıklar (olağandışı getiriler), tarih dizinli
    residuals: pd.Series = field(repr=False)

    def beta(self, key: str) -> float | None:
        return next((e.beta for e in self.exposures if e.key == key), None)


@dataclass(frozen=True, slots=True)
class Contribution:
    key: str
    title: str
    #: Yüzde değişime katkı (0.012 = +%1,2)
    value: float


@dataclass(frozen=True, slots=True)
class Attribution:
    window: str
    start: date
    end: date
    days: int
    #: Hissenin penceredeki yüzde değişimi
    total: float
    #: Etken katkıları (piyasa, sektör, kur...) ve en sonda şirkete özel kısım
    parts: list[Contribution]

    @property
    def specific(self) -> float:
        return next(p.value for p in self.parts if p.key == SPECIFIC)

    @property
    def explained(self) -> float:
        return self.total - self.specific


def _transform(series: pd.Series, kind: str, days: pd.DatetimeIndex) -> pd.Series:
    """Seriyi hisse günlerine hizalar (son bilinen değer) ve günlük değişime çevirir."""
    clean = series[~series.index.duplicated(keep="last")].sort_index().dropna()
    aligned = clean.reindex(clean.index.union(days)).ffill().reindex(days)
    if kind == "change":
        return aligned.diff()
    return np.log(aligned.where(aligned > 0)).diff()


def sector_close(peers: dict[str, pd.Series], days: pd.DatetimeIndex) -> pd.Series | None:
    """Sektördeki diğer hisselerin eşit ağırlıklı getirisinden kümülatif seri.

    Her gün o gün verisi olan hisselerin ortalaması alınır; en az `MIN_PEERS` hisse
    gerekir. Dönen seri bir endeks düzeyidir (100'den başlar).
    """
    if len(peers) < MIN_PEERS:
        return None
    returns = pd.DataFrame(
        {s: np.log(c.reindex(days)).diff() for s, c in peers.items() if not c.empty}
    )
    counts = returns.notna().sum(axis=1)
    mean = returns.mean(axis=1).where(counts >= MIN_PEERS)
    if mean.notna().sum() == 0:
        return None
    return 100 * np.exp(mean.fillna(0).cumsum()).where(counts >= MIN_PEERS)


def build_returns(
    stock: pd.Series,
    market: FactorInput,
    factors: list[FactorInput],
    sector: pd.Series | None = None,
) -> pd.DataFrame:
    """Hisse ("hisse") ve etken getirileri tablosu (hisse günleri dizinli).

    Sektör verilirse piyasadan arındırılmış olarak `SECTOR` sütununa girer.
    """
    days = pd.DatetimeIndex(stock.index)
    frame = pd.DataFrame(index=days)
    frame["hisse"] = np.log(stock.where(stock > 0)).diff()
    frame[MARKET] = _transform(market.close, market.kind, days)
    if sector is not None:
        frame[SECTOR] = _transform(sector, "return", days) - frame[MARKET]
    for factor in factors:
        frame[factor.key] = _transform(factor.close, factor.kind, days)
    return frame.iloc[1:]


def fit(
    returns: pd.DataFrame,
    titles: dict[str, str],
    end: date | None = None,
    days: int = ESTIMATION_DAYS,
) -> FactorModel | None:
    """`end` gününe kadarki son `days` günde modeli kurar; veri yetersizse None.

    Yeterince dolu olmayan (ör. yeni eklenmiş) etkenler modelden çıkarılır.
    """
    data = returns if end is None else returns[returns.index <= pd.Timestamp(end)]
    data = data.iloc[-days:]
    data = data[data["hisse"].notna()]
    columns = [c for c in data.columns if c != "hisse" and data[c].notna().mean() >= MIN_COVERAGE]
    data = data[["hisse", *columns]].dropna()
    if len(data) < MIN_OBSERVATIONS or not columns:
        return None

    y = data["hisse"].to_numpy()
    x = np.column_stack([np.ones(len(data)), data[columns].to_numpy()])
    coef, *_ = np.linalg.lstsq(x, y, rcond=None)
    residuals = y - x @ coef
    dof = len(y) - x.shape[1]
    sigma2 = float(residuals @ residuals) / dof
    try:
        cov = sigma2 * np.linalg.inv(x.T @ x)
        se = np.sqrt(np.clip(np.diag(cov), 0, None))
    except np.linalg.LinAlgError:
        se = np.full(x.shape[1], np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        t_stats = np.where(se > 0, coef / se, 0.0)
    total = float(((y - y.mean()) ** 2).sum())
    r_squared = 1 - float(residuals @ residuals) / total if total > 0 else 0.0

    return FactorModel(
        alpha=float(coef[0]),
        exposures=[
            Exposure(c, titles.get(c, c), float(b), float(t))
            for c, b, t in zip(columns, coef[1:], t_stats[1:], strict=True)
        ],
        r_squared=max(0.0, r_squared),
        residual_vol=float(np.sqrt(sigma2)),
        observations=len(data),
        start=data.index[0].date(),
        end=data.index[-1].date(),
        residuals=pd.Series(residuals, index=data.index),
    )


def attribute(returns: pd.DataFrame, model: FactorModel, window: str) -> Attribution | None:
    """Son `window` (bkz. `WINDOWS`) içindeki hareketi etkenlere ayırır."""
    days = WINDOWS[window]
    data = returns[returns.index <= pd.Timestamp(model.end)].iloc[-days:]
    if len(data) < days or data["hisse"].isna().any():
        return None
    log_total = float(data["hisse"].sum())
    total = float(np.expm1(log_total))
    # log katkılarını yüzde değişime orantılı çevir (toplam tam tutsun)
    scale = total / log_total if abs(log_total) > 1e-12 else 1.0

    parts = []
    explained = 0.0
    for exposure in model.exposures:
        moved = float(data[exposure.key].fillna(0).sum())
        value = exposure.beta * moved
        explained += value
        parts.append(Contribution(exposure.key, exposure.title, value * scale))
    parts.append(Contribution(SPECIFIC, "Şirkete özel", (log_total - explained) * scale))
    return Attribution(
        window=window,
        start=data.index[0].date(),
        end=data.index[-1].date(),
        days=days,
        total=total,
        parts=parts,
    )
