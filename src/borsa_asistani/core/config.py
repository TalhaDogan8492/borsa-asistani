"""Uygulama ayarları.

Ayarlar şu sırayla okunur (öncekiler sonrakileri ezer):
1. Ortam değişkenleri (`BORSA_` önekiyle, ör. `BORSA_LOG_LEVEL=DEBUG`)
2. Çalışma klasöründeki `.env` dosyası
3. Aşağıdaki varsayılan değerler

Gizli bilgiler (`SecretStr`) loglara ve ekrana yazdırıldığında `**********` görünür.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from borsa_asistani.core.markets import Market

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


def _clock_time(value: str) -> str:
    if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", value.strip()):
        raise ValueError("saat SS:DD biçiminde olmalı, ör. 18:45")
    return value.strip()


ClockTime = Annotated[str, AfterValidator(_clock_time)]


@dataclass(frozen=True, slots=True)
class MarketConfig:
    """Bir piyasanın ayara bağlı değerleri (bkz. `Settings.market_config`)."""

    market: Market
    #: Takip edilen hisseleri belirleyen liste/endeks
    universe: str
    #: Kıyaslama serisi
    benchmark: str
    initial_cash: float
    commission_rate: float
    slippage: float
    #: Günlük döngünün saati, piyasanın yerel saatiyle (SS:DD)
    run_at: str


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="BORSA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    data_dir: Path = Field(
        default_factory=lambda: Path.home() / "borsa_veri",
        description="Veri, log ve veritabanı klasörü",
    )
    log_level: LogLevel = "INFO"
    initial_cash: Decimal = Field(
        default=Decimal("100000"), gt=0, description="BIST sanal cüzdanı başlangıç bakiyesi (TL)"
    )
    bist_universe: str = Field(
        default="XU100", description="Takip edilen hisseleri belirleyen endeks"
    )
    benchmark: str = Field(default="XU100", description="BIST kıyaslama endeksi")
    commission_rate: float = Field(
        default=0.0015, ge=0, lt=0.1, description="Alış ve satışta ayrı ayrı komisyon (BSMV dahil)"
    )
    slippage: float = Field(
        default=0.001, ge=0, lt=0.1, description="Açılış fiyatına göre aleyhte kayma oranı"
    )
    us_universe: Literal["SP500"] = Field(
        default="SP500", description="ABD'de takip edilen hisseler (S&P 500)"
    )
    us_benchmark: str = Field(default="SPY", description="ABD kıyaslama serisi")
    #: 10 pozisyonda hisse başına ~10.000 USD: tam adet alındığı için daha az sermayede
    #: fiyatı 1.000 USD'yi aşan hisseler (S&P 500'de ~13 tane) hiç alınamıyor
    us_initial_cash: Decimal = Field(
        default=Decimal("100000"), gt=0, description="ABD sanal cüzdanı başlangıç bakiyesi (USD)"
    )
    us_commission_rate: float = Field(
        default=0.001, ge=0, lt=0.1, description="ABD'de alış ve satışta ayrı ayrı komisyon"
    )
    us_slippage: float = Field(
        default=0.0005, ge=0, lt=0.1, description="ABD'de açılış fiyatına göre aleyhte kayma"
    )
    run_at: ClockTime = Field(
        default="18:45", description="BIST günlük döngü saati (İstanbul, SS:DD)"
    )
    us_run_at: ClockTime = Field(
        default="17:30", description="ABD günlük döngü saati (New York, SS:DD)"
    )
    request_interval: float = Field(
        default=0.5, ge=0, description="Veri kaynağına iki istek arasındaki en kısa süre (sn)"
    )
    alert_interval: int = Field(
        default=5,
        ge=0,
        le=60,
        description="Gün içi düşüş kontrolü kaç dakikada bir yapılsın (bot); 0: kapalı",
    )
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    web_password_hash: SecretStr | None = Field(
        default=None, description="Web paneli parola özeti (`borsa web password` ile üretilir)"
    )
    web_secret_key: SecretStr | None = Field(
        default=None, description="Oturum çerezini imzalayan anahtar (boşsa her açılışta yenilenir)"
    )
    web_host: str = Field(default="127.0.0.1", description="Web panelinin dinlediği adres")
    web_port: int = Field(default=8000, ge=1, le=65535)
    web_secure_cookie: bool = Field(
        default=False, description="Oturum çerezi yalnızca HTTPS ile gönderilsin (sunucuda: true)"
    )
    web_trusted_proxies: str = Field(
        default="127.0.0.1",
        description="X-Forwarded-For başlığına güvenilen vekil adresleri (Docker'da Caddy: *)",
    )
    backup_keep: int = Field(default=14, ge=1, description="Saklanacak en fazla yedek sayısı")
    backup_telegram: bool = Field(
        default=False, description="Günlük yedek Telegram'a da (sessizce) gönderilsin"
    )
    health_scheduler: bool = Field(
        default=False,
        description="/saglik zamanlayıcının kalp atışını da denetlesin (sunucuda: true)",
    )

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    def market_config(self, market: Market) -> MarketConfig:
        """Piyasanın evren, kıyaslama, maliyet, nakit ve saat ayarları."""
        if market is Market.US:
            return MarketConfig(
                market=market,
                universe=self.us_universe,
                benchmark=self.us_benchmark,
                initial_cash=float(self.us_initial_cash),
                commission_rate=self.us_commission_rate,
                slippage=self.us_slippage,
                run_at=self.us_run_at,
            )
        if market is Market.BIST:
            return MarketConfig(
                market=market,
                universe=self.bist_universe,
                benchmark=self.benchmark,
                initial_cash=float(self.initial_cash),
                commission_rate=self.commission_rate,
                slippage=self.slippage,
                run_at=self.run_at,
            )
        raise ValueError(f"Hisse piyasası değil: {market}")


@lru_cache
def get_settings() -> Settings:
    """Ayarları bir kez okur, sonraki çağrılarda aynı nesneyi döndürür."""
    return Settings()
