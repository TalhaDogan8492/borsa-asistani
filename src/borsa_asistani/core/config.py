"""Uygulama ayarları.

Ayarlar şu sırayla okunur (öncekiler sonrakileri ezer):
1. Ortam değişkenleri (`BORSA_` önekiyle, ör. `BORSA_LOG_LEVEL=DEBUG`)
2. Çalışma klasöründeki `.env` dosyası
3. Aşağıdaki varsayılan değerler

Gizli bilgiler (`SecretStr`) loglara ve ekrana yazdırıldığında `**********` görünür.
"""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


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
        default=Decimal("100000"), gt=0, description="Sanal cüzdan başlangıç bakiyesi (TL)"
    )
    bist_universe: str = Field(
        default="XU100", description="Takip edilen hisseleri belirleyen endeks"
    )
    benchmark: str = Field(default="XU100", description="Kıyaslama endeksi")
    commission_rate: float = Field(
        default=0.0015, ge=0, lt=0.1, description="Alış ve satışta ayrı ayrı komisyon (BSMV dahil)"
    )
    slippage: float = Field(
        default=0.001, ge=0, lt=0.1, description="Açılış fiyatına göre aleyhte kayma oranı"
    )
    request_interval: float = Field(
        default=0.5, ge=0, description="Veri kaynağına iki istek arasındaki en kısa süre (sn)"
    )
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"


@lru_cache
def get_settings() -> Settings:
    """Ayarları bir kez okur, sonraki çağrılarda aynı nesneyi döndürür."""
    return Settings()
