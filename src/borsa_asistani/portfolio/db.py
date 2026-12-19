"""Sanal cüzdan veritabanı (SQLite + SQLAlchemy).

Tablolar:
- `portfolios`: her sanal portföy (strateji, risk ayarları, nakit, son işlenen gün)
- `positions`: açık pozisyonlar
- `orders`: emirler (bekleyen, gerçekleşen, iptal edilen)
- `trades`: kapanan alım-satımlar (kâr/zarar)
- `snapshots`: her işlem günü kapanışındaki portföy değeri
- `events`: önemli olaylar (stop, bedelsiz düzeltmesi...) — bildirimler için
- `recommendations`: `/oner` ile verilen öneriler; her biri bir sanal portföye bağlıdır (Faz 10)
- `predictions`: tahmin modellerinin günlük tahminleri ve süresi dolunca sonuçları (Faz 9)
- `price_alerts`: gün içi düşüş uyarıları ve sonradan ne olduğu (Faz 11)

Birden çok portföy aynı anda tutulabilir (ör. her strateji veya piyasa için bir
tane). Her portföy tek bir piyasada işlem yapar; tutarları o piyasanın para
birimindedir (BIST → TL, ABD → USD).

Eski sürümlerin veritabanı açılırken eksik sütunlar eklenir (bkz. `upgrade_schema`).
"""

from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import JSON, Engine, ForeignKey, String, UniqueConstraint, create_engine, inspect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from borsa_asistani.core.markets import Market, MarketSpec, spec


def _now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class OrderSide:
    BUY = "alış"
    SELL = "satış"


class OrderStatus:
    PENDING = "bekliyor"
    FILLED = "gerçekleşti"
    CANCELLED = "iptal"


class Portfolio(Base):
    __tablename__ = "portfolios"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50), unique=True)
    #: Piyasa (`Market` değeri: BIST, ABD)
    market: Mapped[str] = mapped_column(String(10), default=Market.BIST.value)
    strategy: Mapped[str] = mapped_column(String(50))
    strategy_params: Mapped[dict] = mapped_column(JSON, default=dict)
    risk: Mapped[dict] = mapped_column(JSON, default=dict)
    initial_cash: Mapped[float]
    cash: Mapped[float]
    commission_rate: Mapped[float]
    slippage: Mapped[float]
    #: Fiyatlar piyasanın fiyat adımına yuvarlansın mı (canlı fiyatlarla: evet)
    use_ticks: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(default=_now)
    #: İşlenen ilk ve son işlem günü
    first_session: Mapped[date | None]
    last_session: Mapped[date | None]

    positions: Mapped[list["Position"]] = relationship(
        back_populates="portfolio", cascade="all, delete-orphan", order_by="Position.symbol"
    )
    orders: Mapped[list["Order"]] = relationship(
        back_populates="portfolio", cascade="all, delete-orphan", order_by="Order.id"
    )
    trades: Mapped[list["Trade"]] = relationship(
        back_populates="portfolio", cascade="all, delete-orphan", order_by="Trade.id"
    )
    snapshots: Mapped[list["Snapshot"]] = relationship(
        back_populates="portfolio", cascade="all, delete-orphan", order_by="Snapshot.day"
    )
    events: Mapped[list["Event"]] = relationship(
        back_populates="portfolio", cascade="all, delete-orphan", order_by="Event.id"
    )

    #: Portföy bir öneriyi izliyorsa o öneri (strateji portföylerinde None)
    recommendation: Mapped["Recommendation | None"] = relationship(
        back_populates="portfolio", cascade="all, delete-orphan", uselist=False
    )

    @property
    def pending_orders(self) -> list["Order"]:
        return [o for o in self.orders if o.status == OrderStatus.PENDING]

    @property
    def market_spec(self) -> MarketSpec:
        """Piyasanın özellikleri (para birimi, takvim...)."""
        return spec(self.market or Market.BIST)

    @property
    def currency(self) -> str:
        return self.market_spec.currency


class Position(Base):
    __tablename__ = "positions"
    __table_args__ = (UniqueConstraint("portfolio_id", "symbol"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"))
    symbol: Mapped[str] = mapped_column(String(20))
    shares: Mapped[int]
    entry_date: Mapped[date]
    entry_price: Mapped[float]
    #: Alış komisyonu dahil ödenen toplam
    cost: Mapped[float]
    stop_price: Mapped[float | None]
    #: Son değerleme (kapanış) günü ve fiyatı; bedelsiz/bölünme tespiti için de kullanılır
    mark_date: Mapped[date]
    mark_price: Mapped[float]

    portfolio: Mapped[Portfolio] = relationship(back_populates="positions")

    @property
    def value(self) -> float:
        return self.shares * self.mark_price


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"))
    symbol: Mapped[str] = mapped_column(String(20))
    side: Mapped[str] = mapped_column(String(10))
    #: "sinyal", "stop" veya "süre" (önerinin süresi doldu)
    reason: Mapped[str] = mapped_column(String(20))
    #: Emrin planlandığı günün kapanışı (ertesi işlem günü açılışında uygulanır)
    plan_date: Mapped[date]
    #: Alış emrinde ayrılan tutar
    budget: Mapped[float | None]
    status: Mapped[str] = mapped_column(String(20), default=OrderStatus.PENDING)
    fill_date: Mapped[date | None]
    fill_price: Mapped[float | None]
    shares: Mapped[int | None]
    commission: Mapped[float | None]
    note: Mapped[str | None]

    portfolio: Mapped[Portfolio] = relationship(back_populates="orders")


class Trade(Base):
    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"))
    symbol: Mapped[str] = mapped_column(String(20))
    entry_date: Mapped[date]
    entry_price: Mapped[float]
    exit_date: Mapped[date]
    exit_price: Mapped[float]
    shares: Mapped[int]
    cost: Mapped[float]
    proceeds: Mapped[float]
    pnl: Mapped[float]
    return_pct: Mapped[float]
    reason: Mapped[str] = mapped_column(String(20))

    portfolio: Mapped[Portfolio] = relationship(back_populates="trades")


class Snapshot(Base):
    __tablename__ = "snapshots"

    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"), primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True)
    cash: Mapped[float]
    invested: Mapped[float]
    equity: Mapped[float]
    positions: Mapped[int]

    portfolio: Mapped[Portfolio] = relationship(back_populates="snapshots")


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"))
    day: Mapped[date]
    kind: Mapped[str] = mapped_column(String(30))
    message: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=_now)
    #: Bildirim gönderildi mi (Faz 4: Telegram)
    notified: Mapped[bool] = mapped_column(default=False)

    portfolio: Mapped[Portfolio] = relationship(back_populates="events")


class Recommendation(Base):
    """Bir bütçe ve süre için verilen öneri.

    Önerinin portföyü (`oneri-N`) sabit bir listeyi izler: yalnızca öneri anında
    planlanan hisseler alınır, trendi bozulan satılır (yerine yenisi alınmaz), süre
    dolunca kalanlar kapatılır. Tutar portföyün başlangıç nakdidir.
    """

    __tablename__ = "recommendations"

    id: Mapped[int] = mapped_column(primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"), unique=True)
    #: Süre anahtarı: "1h", "1a", "3a"
    horizon: Mapped[str] = mapped_column(String(5))
    #: Hisselerin hangi günün kapanışına göre seçildiği
    signal_day: Mapped[date]
    #: Öneri anında açılışı geçmiş son işlem günü; alışlar bunu izleyen açılıştadır
    start: Mapped[date]
    #: Sürenin dolduğu işlem günü (kapanışta portföy kapatılır)
    due: Mapped[date]
    #: Kapatıldığı gün (hâlâ izleniyorsa None)
    closed: Mapped[date | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=_now)

    portfolio: Mapped[Portfolio] = relationship(back_populates="recommendation")


class Prediction(Base):
    """Bir hisse için bir sürenin tahmini; süresi dolunca gerçekleşen sonuç yazılır."""

    __tablename__ = "predictions"
    __table_args__ = (UniqueConstraint("market", "symbol", "horizon", "day"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    market: Mapped[str] = mapped_column(String(10))
    symbol: Mapped[str] = mapped_column(String(20))
    #: Süre anahtarı: "1h", "1a", "3a"
    horizon: Mapped[str] = mapped_column(String(5))
    #: Tahminin yapıldığı gün (o günün kapanışına kadarki veriyle)
    day: Mapped[date]
    #: Sonucun kesinleşeceği işlem günü
    due: Mapped[date]
    #: Endeksi geçme olasılığı ve getiri aralığı (%10, %50, %90; basit getiri)
    probability: Mapped[float]
    low: Mapped[float]
    mid: Mapped[float]
    high: Mapped[float]
    #: Model başarı ölçütünü geçmiş miydi (geçmediyse tahmin yalnızca ölçüm içindir)
    approved: Mapped[bool]
    #: Modelin eğitimindeki son hedef günü (hangi modelin tahmini olduğu)
    model_until: Mapped[date]
    created_at: Mapped[datetime] = mapped_column(default=_now)
    #: Süresi dolunca: hissenin getirisi ve endeksi aşan kısmı (basit getiri)
    realized: Mapped[float | None] = mapped_column(default=None)
    excess: Mapped[float | None] = mapped_column(default=None)
    scored_at: Mapped[datetime | None] = mapped_column(default=None)


class PriceAlert(Base):
    """Gün içi düşüş uyarısı (hisse başına; birden çok portföyde olsa da tek kayıt).

    `step` o günün kaçıncı uyarısı olduğudur; benzersizlik kısıtı aynı uyarının bot
    yeniden başlasa bile iki kez verilmesini önler. Saatler UTC'dir.
    """

    __tablename__ = "price_alerts"
    __table_args__ = (UniqueConstraint("market", "symbol", "day", "step"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    market: Mapped[str] = mapped_column(String(10))
    symbol: Mapped[str] = mapped_column(String(20))
    day: Mapped[date]
    step: Mapped[int]
    #: "gün", "hız" veya "devam" (bkz. `watch.rules`)
    rule: Mapped[str] = mapped_column(String(10))
    price: Mapped[float]
    #: Önceki kapanışa göre değişim ve kuralın ölçtüğü düşüş
    change: Mapped[float]
    drop: Mapped[float]
    #: Aynı anda endeksin gün içi değişimi (alınamadıysa None)
    index_change: Mapped[float | None] = mapped_column(default=None)
    #: Depodaki önceki kapanış: kaynak geçmişi sonradan düzeltirse (bölünme) uyarı fiyatı
    #: da aynı oranla düzeltilebilsin
    base_day: Mapped[date | None] = mapped_column(default=None)
    base_close: Mapped[float | None] = mapped_column(default=None)
    #: Fiyatın ait olduğu mumun başlangıcı, fark edildiği an ve mesajın gönderildiği an
    data_time: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(default=_now)
    sent_at: Mapped[datetime | None] = mapped_column(default=None)
    #: Sonucun kesinleşeceği işlem günü
    due: Mapped[date]
    #: Uyarı fiyatına göre o günün kapanışı ve `due` gününün kapanışı (oran)
    after_day: Mapped[float | None] = mapped_column(default=None)
    after_due: Mapped[float | None] = mapped_column(default=None)


def db_path(data_dir: Path) -> Path:
    return Path(data_dir) / "portfoy.sqlite"


#: Sonradan eklenen sütunlar: (tablo, sütun, SQLite tanımı)
ADDED_COLUMNS = [
    ("portfolios", "market", "VARCHAR(10) NOT NULL DEFAULT 'BIST'"),
]


def upgrade_schema(engine: Engine) -> list[str]:
    """Eski veritabanına eksik sütunları ekler; eklenenleri döndürür.

    Mevcut satırlar varsayılan değeri alır (ör. eski portföyler BIST portföyüdür).
    """
    inspector = inspect(engine)
    added = []
    with engine.begin() as con:
        for table, column, definition in ADDED_COLUMNS:
            if column not in {c["name"] for c in inspector.get_columns(table)}:
                con.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                added.append(f"{table}.{column}")
    return added


def open_db(path: Path) -> sessionmaker:
    """Veritabanını açar (yoksa oluşturur, eskiyse yükseltir); oturum üreticisini döndürür."""
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(engine)
    upgrade_schema(engine)
    return sessionmaker(engine, expire_on_commit=False)
