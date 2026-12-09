"""Sanal cüzdan veritabanı (SQLite + SQLAlchemy).

Tablolar:
- `portfolios`: her sanal portföy (strateji, risk ayarları, nakit, son işlenen gün)
- `positions`: açık pozisyonlar
- `orders`: emirler (bekleyen, gerçekleşen, iptal edilen)
- `trades`: kapanan alım-satımlar (kâr/zarar)
- `snapshots`: her işlem günü kapanışındaki portföy değeri
- `events`: önemli olaylar (stop, bedelsiz düzeltmesi...) — bildirimler için

Birden çok portföy aynı anda tutulabilir (ör. her strateji için bir tane).
"""

from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker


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
    strategy: Mapped[str] = mapped_column(String(50))
    strategy_params: Mapped[dict] = mapped_column(JSON, default=dict)
    risk: Mapped[dict] = mapped_column(JSON, default=dict)
    initial_cash: Mapped[float]
    cash: Mapped[float]
    commission_rate: Mapped[float]
    slippage: Mapped[float]
    #: Fiyatlar BIST fiyat adımına yuvarlansın mı (canlı fiyatlarla: evet)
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

    @property
    def pending_orders(self) -> list["Order"]:
        return [o for o in self.orders if o.status == OrderStatus.PENDING]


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
    #: "sinyal" veya "stop"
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


def db_path(data_dir: Path) -> Path:
    return Path(data_dir) / "portfoy.sqlite"


def open_db(path: Path) -> sessionmaker:
    """Veritabanını açar (yoksa oluşturur) ve oturum üreticisini döndürür."""
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path.as_posix()}")
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)
