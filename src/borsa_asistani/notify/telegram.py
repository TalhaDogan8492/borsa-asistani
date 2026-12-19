"""Telegram gönderici, yetki kontrolü ve bot uygulaması.

Bot yalnızca ayarlardaki sohbet kimliğine (`BORSA_TELEGRAM_CHAT_ID`) yanıt
verir; başka birinden gelen mesajlar yanıtsız bırakılır ve loglanır.

`borsa bot` aynı süreçte hem komutları dinler hem de her piyasanın işlem günü
akşamı (piyasanın kendi saatiyle) günlük döngüyü çalıştırıp raporu gönderir,
ardından yedek alır. ABD raporu Türkiye'de gece geldiği için sessiz gönderilir.
Programdaki hatalar (ERROR logları) da Telegram'a uyarı olarak gider.
"""

import asyncio
import logging
import re
import time as monotime
from collections.abc import Awaitable, Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import time, timedelta
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy.orm import Session
from telegram import Bot, BotCommand, Update
from telegram.constants import ParseMode
from telegram.error import NetworkError, TelegramError
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from borsa_asistani import version_text
from borsa_asistani.analysis.explain import EventFetcher, default_events, explain
from borsa_asistani.analysis.factors import WINDOWS
from borsa_asistani.core import clock
from borsa_asistani.core.config import Settings
from borsa_asistani.core.logger import ROOT_LOGGER, get_logger
from borsa_asistani.core.markets import STOCK_MARKETS, Market, spec
from borsa_asistani.forecast.records import latest_for, live_accuracy
from borsa_asistani.forecast.service import MarketModels, load_models, needs_training
from borsa_asistani.notify import messages
from borsa_asistani.ops.backup import create_backup
from borsa_asistani.ops.health import BEAT_INTERVAL, beat
from borsa_asistani.portfolio.manager import (
    SessionReport,
    active_markets,
    get_portfolio,
    list_portfolios,
    list_recommendations,
    unnotified_events,
)
from borsa_asistani.recommend.request import USAGE, RequestError, parse_request
from borsa_asistani.recommend.service import (
    RecommendationError,
    hit_rate,
    outcomes,
    recommend,
)
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import load_sectors
from borsa_asistani.watch.accuracy import accuracy, recent_alerts
from borsa_asistani.watch.monitor import Monitor
from borsa_asistani.watch.service import (
    CheckResult,
    is_watch_time,
    mark_sent,
    unsent_alerts,
    watched,
)

log = get_logger(__name__)

#: BIST: THYAO; ABD: F, BRK-B
#: Haftalık model eğitiminin saati (cumartesi, İstanbul)
TRAINING_AT = time(9, 0)
#: Gün içi uyarıların sessiz (bildirim sesi olmadan) geldiği saatler (İstanbul)
QUIET_FROM, QUIET_UNTIL = time(23, 0), time(8, 0)

SYMBOL_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9.-]{0,9}$")

COMMANDS = [
    ("portfoy", "Portföylerin değeri ve pozisyonları"),
    ("sinyaller", "Sonraki açılışta uygulanacak emirler"),
    ("hisse", "Hisse durumu, ör. /hisse THYAO veya /hisse AAPL"),
    ("performans", "Portföy getirisi ve endeks karşılaştırması"),
    ("neden", "Hareketin nedenleri, ör. /neden THYAO 1a (1g, 1h, 1a, 3a)"),
    ("tahmin", "Tahmin modelleri; /tahmin THYAO: 1 hafta, 1 ay, 3 ay tahmini"),
    ("oner", "Tutar ve süreye göre öneri, ör. /oner 50000 TL 3a veya /oner 2000 USD 1a"),
    ("onerilerim", "Önerilerin sonuçları ve isabet oranı"),
    ("uyarilar", "Gün içi düşüş uyarıları, isabetleri ve izlemenin durumu"),
    ("yardim", "Komut listesi"),
]


class TelegramConfigError(ValueError):
    pass


def credentials(settings: Settings) -> tuple[str, int] | None:
    """Ayarlardan (token, sohbet kimliği); Telegram ayarlanmamışsa None."""
    token = settings.telegram_bot_token.get_secret_value() if settings.telegram_bot_token else ""
    chat = (settings.telegram_chat_id or "").strip()
    if not token and not chat:
        return None
    if not token or not chat:
        raise TelegramConfigError(
            "Telegram için hem BORSA_TELEGRAM_BOT_TOKEN hem BORSA_TELEGRAM_CHAT_ID gerekli"
        )
    try:
        return token, int(chat)
    except ValueError:
        raise TelegramConfigError(
            f"BORSA_TELEGRAM_CHAT_ID bir sayı olmalı (ör. 123456789), verilen: {chat!r}"
        ) from None


# --- gönderme ----------------------------------------------------------------------


class _MessageBot(Protocol):
    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> Any: ...

    async def send_document(self, chat_id: int, document: Any, **kwargs: Any) -> Any: ...


class TelegramSender:
    """Tek bir sohbete HTML mesaj gönderir; uzun mesajları böler."""

    def __init__(self, bot: _MessageBot, chat_id: int):
        self.bot = bot
        self.chat_id = chat_id

    async def send(self, text: str, silent: bool = False) -> None:
        for part in messages.split_message(text):
            await self.bot.send_message(
                chat_id=self.chat_id,
                text=part,
                parse_mode=ParseMode.HTML,
                disable_notification=silent,
            )

    async def send_document(self, path: Path, caption: str = "") -> None:
        """Dosya gönderir (sessizce; telefonda bildirim sesi çıkmaz)."""
        with Path(path).open("rb") as file:
            await self.bot.send_document(
                chat_id=self.chat_id,
                document=file,
                filename=Path(path).name,
                caption=caption,
                parse_mode=ParseMode.HTML,
                disable_notification=True,
            )


async def deliver(
    sender: TelegramSender, db: Session, reports: Sequence[SessionReport], silent: bool = False
) -> int:
    """Günlük raporu ve bekleyen uyarıları gönderir; gönderilen mesaj sayısını döndürür.

    Uyarılar yalnızca başarıyla gönderildikten sonra `notified=True` yapılır;
    gönderim başarısız olursa bir sonraki çalıştırmada yeniden denenir.
    """
    sent = 0
    for text in messages.daily_report(reports):
        await sender.send(text, silent=silent)
        sent += 1
    events = unnotified_events(db)
    text = messages.alerts((event.portfolio.name, event) for event in events)
    if text:
        await sender.send(text, silent=silent)
        for event in events:
            event.notified = True
        db.commit()
        sent += 1
    return sent


def run_with_sender[T](
    token: str, chat_id: int, action: Callable[[TelegramSender], Awaitable[T]]
) -> T:
    """Eşzamanlı (sync) koddan Telegram'a erişmek için: bot açılır, iş yapılır, kapanır."""

    async def main() -> T:
        async with Bot(token) as bot:
            return await action(TelegramSender(bot, chat_id))

    return asyncio.run(main())


# --- hata uyarıları ve yedek ---------------------------------------------------------


class TelegramAlertHandler(logging.Handler):
    """ERROR ve üstü logları Telegram'a uyarı olarak gönderir.

    Mesaj yağmuru olmasın diye en fazla `min_interval` saniyede bir uyarı gider;
    aradaki hatalar sayılıp bir sonraki uyarıda belirtilir. Kayıt zaten başka
    yoldan bildirildiyse `extra={"alert": False}` ile atlanır. Uyarılar botun
    olay döngüsüne gönderilir; başka iş parçacıklarından da güvenle çağrılabilir.
    """

    def __init__(
        self,
        sender: TelegramSender,
        loop: asyncio.AbstractEventLoop,
        min_interval: float = 600.0,
        clock: Callable[[], float] = monotime.monotonic,
    ):
        super().__init__(level=logging.ERROR)
        self.sender = sender
        self.loop = loop
        self.min_interval = min_interval
        self.clock = clock
        self.suppressed = 0
        self._last: float | None = None

    def emit(self, record: logging.LogRecord) -> None:
        if not getattr(record, "alert", True) or self.loop.is_closed():
            return
        now = self.clock()
        if self._last is not None and now - self._last < self.min_interval:
            self.suppressed += 1
            return
        self._last = now
        error = None
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            error = f"{type(exc).__name__}: {exc}"
        text = messages.error_alert(record.getMessage(), error, self.suppressed)
        self.suppressed = 0
        try:
            future = asyncio.run_coroutine_threadsafe(self.sender.send(text), self.loop)
        except RuntimeError:  # döngü kapanıyor
            return
        future.add_done_callback(self._sent)

    @staticmethod
    def _sent(future: Future) -> None:
        if not future.cancelled() and future.exception() is not None:
            # WARNING: bu işleyiciye geri dönmez (yalnızca ERROR ve üstü)
            log.warning("Hata uyarısı Telegram'a gönderilemedi: %s", future.exception())


async def backup_and_send(settings: Settings, sender: TelegramSender | None) -> Path | None:
    """Yedek alır; ayar açıksa Telegram'a da gönderir. Hata döngüyü bozmaz."""
    try:
        path = await asyncio.to_thread(create_backup, settings.data_dir, settings.backup_keep)
    except Exception:
        log.exception("Yedek alınamadı")
        return None
    log.info("Yedek alındı: %s", path)
    if settings.backup_telegram and sender is not None:
        try:
            await sender.send_document(
                path, messages.backup_caption(path.name, path.stat().st_size)
            )
        except TelegramError as exc:
            log.warning("Yedek Telegram'a gönderilemedi: %s", exc)
    return path


# --- bot ---------------------------------------------------------------------------


def is_authorized(update: object, allowed_chat_id: int) -> bool:
    chat = getattr(update, "effective_chat", None)
    return chat is not None and chat.id == allowed_chat_id


def make_guard(allowed_chat_id: int):
    """Yetkisiz sohbetlerden gelen her güncellemeyi sessizce durduran işleyici."""

    async def guard(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        if is_authorized(update, allowed_chat_id):
            return
        chat = getattr(update, "effective_chat", None)
        user = getattr(update, "effective_user", None)
        log.warning(
            "Yetkisiz Telegram isteği yok sayıldı: sohbet=%s kullanıcı=%s (%s)",
            getattr(chat, "id", None),
            getattr(user, "id", None),
            getattr(user, "username", None),
        )
        raise ApplicationHandlerStop

    return guard


@dataclass
class BotServices:
    """Komutların ihtiyaç duyduğu kaynaklar (testte sahteleri verilebilir)."""

    open_db: Callable[[], Session]
    store: BarStore
    settings: Settings
    #: Günlük döngü: `cycle(market=...)` o piyasanın verisini güncelleyip portföylerini
    #: işler (eşzamanlı, uzun sürebilir)
    cycle: Callable[..., list[SessionReport]] | None = None
    #: Hisse olaylarını (KAP, bilanço) veren fonksiyon; None ise olaylara bakılmaz
    fetch_events: EventFetcher | None = default_events
    #: Tahmin modellerini eğiten fonksiyon: `train(market)` (uzun sürer); None ise
    #: haftalık eğitim işi kurulmaz
    train: Callable[[Market], MarketModels] | None = None
    #: Gün içi izleyici; None ise izleme kapalıdır
    monitor: Monitor | None = None


class Commands:
    """Bot komutlarının yanıtları. Her yanıt bir mesaj listesidir."""

    def __init__(self, services: BotServices):
        self.services = services

    def portfoy(self, args: Sequence[str]) -> list[str]:
        with self.services.open_db() as db:
            if args:
                portfolio = get_portfolio(db, args[0])
                if portfolio is None:
                    return [f"'{messages.esc(args[0])}' adında portföy yok."]
                return [messages.portfolio_text(portfolio)]
            tracked = len(list_recommendations(db, open_only=True))
            return messages.portfolios_text(list_portfolios(db), tracked)

    def sinyaller(self, args: Sequence[str]) -> list[str]:
        with self.services.open_db() as db:
            strategies = list_portfolios(db)
            # Öneriler çoğu gün emir vermez; yalnızca bekleyen emri olanlar gösterilir
            tracked = [r.portfolio for r in list_recommendations(db, open_only=True)]
            return [messages.signals_text(strategies + [p for p in tracked if p.pending_orders])]

    def hisse(self, args: Sequence[str]) -> list[str]:
        if not args:
            return ["Kullanım: /hisse THYAO veya /hisse AAPL"]
        symbol = args[0].upper().removeprefix("#")
        if not SYMBOL_PATTERN.match(symbol):
            return ["Geçersiz hisse kodu. Örnek: /hisse THYAO"]
        store = self.services.store
        # Aynı kod iki piyasada olabilir; önce BIST
        market = next((m for m in STOCK_MARKETS if store.exists(m, symbol)), None)
        bars = store.read(market, symbol) if market is not None else None
        if market is None or bars is None or bars.empty:
            return [f"<b>{symbol}</b> için kayıtlı veri yok (takip edilen endekste olmayabilir)."]
        with self.services.open_db() as db:
            holdings = [
                (p.name, pos.mark_price / pos.entry_price - 1)
                for p in list_portfolios(db, market, include_recommendations=True)
                for pos in p.positions
                if pos.symbol == symbol
            ]
        sector = load_sectors(self.services.settings.data_dir, market).get(symbol)
        return [messages.stock_text(symbol, bars, sector, holdings, market)]

    def neden(self, args: Sequence[str]) -> list[str]:
        usage = "Kullanım: /neden THYAO [1g|1h|1a|3a] (varsayılan 1a = son 1 ay)"
        if not args:
            return [usage]
        symbol = args[0].upper().removeprefix("#")
        window = args[1].lower() if len(args) > 1 else "1a"
        if not SYMBOL_PATTERN.match(symbol) or window not in WINDOWS:
            return [usage]
        store = self.services.store
        market = next((m for m in STOCK_MARKETS if store.exists(m, symbol)), None)
        if market is None:
            return [f"<b>{symbol}</b> için kayıtlı veri yok (takip edilen endekste olmayabilir)."]
        settings = self.services.settings
        result = explain(
            store,
            settings.data_dir,
            symbol,
            market,
            settings.market_config(market).benchmark,
            fetch_events=self.services.fetch_events,
        )
        if result is None:
            return [f"<b>{symbol}</b> için kayıtlı veri yok."]
        return [messages.why_text(result, window)]

    def tahmin(self, args: Sequence[str]) -> list[str]:
        store, settings = self.services.store, self.services.settings
        if not args:
            markets = [m for m in STOCK_MARKETS if store.symbols(m)]
            if not markets:
                return ["Henüz hisse verisi yok."]
            with self.services.open_db() as db:
                return [
                    messages.forecast_status_text(
                        m, load_models(settings.data_dir, m), live_accuracy(db, m)
                    )
                    for m in markets
                ]
        symbol = args[0].upper().removeprefix("#")
        if not SYMBOL_PATTERN.match(symbol):
            return ["Kullanım: /tahmin veya /tahmin THYAO"]
        market = next((m for m in STOCK_MARKETS if store.exists(m, symbol)), None)
        if market is None:
            return [f"<b>{symbol}</b> için kayıtlı veri yok (takip edilen endekste olmayabilir)."]
        with self.services.open_db() as db:
            items = latest_for(db, market, symbol)
        return [
            messages.forecast_text(symbol, market, items, load_models(settings.data_dir, market))
        ]

    def oner(self, args: Sequence[str]) -> list[str]:
        usage = messages.esc(USAGE)
        if not args:
            return [usage]
        try:
            request = parse_request(" ".join(args))
        except RequestError as exc:
            return [f"{messages.esc(exc)}\n{usage}"]
        store, settings = self.services.store, self.services.settings
        with self.services.open_db() as db:
            try:
                advice = recommend(
                    db, store, settings, request.market, request.amount, request.horizon
                )
            except RecommendationError as exc:
                return [messages.esc(exc)]
        return [messages.advice_text(advice, load_models(settings.data_dir, request.market))]

    def onerilerim(self, args: Sequence[str]) -> list[str]:
        with self.services.open_db() as db:
            items = outcomes(db, self.services.store, self.services.settings)
            return [messages.recommendations_text(items, hit_rate(items))]

    def uyarilar(self, args: Sequence[str]) -> list[str]:
        store, monitor = self.services.store, self.services.monitor
        now = clock.now() if monitor is None else monitor.now()
        with self.services.open_db() as db:
            markets = active_markets(store, db)
            status = [
                (
                    market,
                    monitor.last.get(market) if monitor is not None else None,
                    is_watch_time(market, now),
                    len(watched(db, market, spec(market).calendar.to_local(now).date())),
                )
                for market in markets
            ]
            results = {market: accuracy(db, store, market) for market in markets}
            return [
                messages.alerts_status_text(monitor is not None, status, recent_alerts(db), results)
            ]

    def performans(self, args: Sequence[str]) -> list[str]:
        settings = self.services.settings
        benchmarks = {}
        with self.services.open_db() as db:
            portfolios = list_portfolios(db)
            if not portfolios:
                return ["Henüz portföy yok."]
            texts = []
            for p in portfolios:
                market = Market(p.market)
                if market not in benchmarks:
                    name = settings.market_config(market).benchmark
                    benchmarks[market] = (name, self.services.store.read(Market.INDEX, name))
                name, bars = benchmarks[market]
                texts.append(messages.performance_text(p, bars, name))
            return texts

    def yardim(self, args: Sequence[str]) -> list[str]:
        return [messages.HELP]


async def reply(update: Update, texts: Sequence[str]) -> None:
    for text in texts:
        for part in messages.split_message(text):
            await update.effective_message.reply_text(part, parse_mode=ParseMode.HTML)


def _command_handler(method: Callable[[Sequence[str]], list[str]]):
    async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        args = list(context.args or [])
        try:
            texts = await asyncio.to_thread(method, args)
        except Exception:
            # kullanıcı zaten yanıtı görüyor; ayrıca uyarı gönderilmez
            log.exception("Komut başarısız: %s %s", method.__name__, args, extra={"alert": False})
            texts = ["Komut çalışırken bir hata oluştu; ayrıntı loglarda."]
        await reply(update, texts)

    return handle


async def _unknown(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(update, ["Bilinmeyen komut. Komut listesi için /yardim"])


async def _on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, NetworkError):
        # bağlantı kopukluğu: kütüphane kendisi yeniden dener; uyarı da zaten gidemez
        log.warning("Telegram bağlantı sorunu: %s", context.error)
        return
    log.error("Telegram botunda hata", exc_info=context.error)


def make_heartbeat_job(data_dir: Path):
    """Sağlık kontrolü için her dakika kalp atışı yazar (bkz. `ops.health`)."""

    async def job(context: ContextTypes.DEFAULT_TYPE) -> None:
        try:
            beat(data_dir)
        except OSError as exc:
            log.warning("Kalp atışı yazılamadı: %s", exc)

    return job


def market_is_active(services: BotServices, market: Market) -> bool:
    """BIST her zaman; diğer piyasalar yalnızca verisi veya portföyü varsa işlenir."""
    if market is Market.BIST:
        return True
    with services.open_db() as db:
        return market in active_markets(services.store, db)


def make_daily_job(
    services: BotServices, chat_id: int, market: Market = Market.BIST, silent: bool = False
):
    """Piyasanın her işlem günü akşamı: günlük döngü → rapor ve uyarılar → yedek."""
    info = spec(market)

    async def job(context: ContextTypes.DEFAULT_TYPE) -> None:
        today = info.calendar.today()
        if not info.calendar.is_trading_day(today):
            log.info("%s: %s kapalı, günlük döngü atlandı", today, info.title)
            return
        if services.cycle is None:
            return
        if not await asyncio.to_thread(market_is_active, services, market):
            log.info("%s: veri veya portföy yok, günlük döngü atlandı", info.title)
            return
        sender = TelegramSender(context.bot, chat_id)
        try:
            reports = await asyncio.to_thread(services.cycle, market=market)
        except Exception as exc:
            log.exception("%s: günlük döngü başarısız", info.title, extra={"alert": False})
            await sender.send(
                f"❗ {messages.esc(info.title)}: günlük döngü başarısız: "
                f"{messages.esc(type(exc).__name__)}: {messages.esc(exc)}",
                silent=silent,
            )
            return
        if not reports:
            await sender.send(
                f"ℹ️ {messages.esc(info.title)}: bugün işlenecek yeni gün yok "
                "(veri henüz inmemiş olabilir; loglara bakın).",
                silent=silent,
            )
        with services.open_db() as db:
            await deliver(sender, db, reports, silent=silent)
        await backup_and_send(services.settings, sender)

    return job


def is_quiet(moment: time) -> bool:
    return moment >= QUIET_FROM or moment < QUIET_UNTIL


async def send_price_alerts(
    services: BotServices, sender: TelegramSender, result: CheckResult
) -> int:
    """Bugünün gönderilmemiş uyarılarını tek mesajda gönderir; uyarı sayısını döndürür.

    Gönderim başarısız olursa uyarılar işaretlenmez ve sonraki kontrolde yeniden denenir.
    """
    market, now = result.market, result.at
    with services.open_db() as db:
        alerts = unsent_alerts(db, market, now)
        day = spec(market).calendar.to_local(now).date()
        text = messages.price_alerts_text(market, alerts, watched(db, market, day))
        if text is None:
            return 0
        await sender.send(text, silent=is_quiet(clock.to_istanbul(now).time()))
        mark_sent(db, alerts, now)
        return len(alerts)


def make_watch_job(services: BotServices, chat_id: int):
    """Seans sürerken birkaç dakikada bir: izlenen hisselere bak, yeni düşüşleri bildir."""

    async def job(context: ContextTypes.DEFAULT_TYPE) -> None:
        if services.monitor is None:
            return
        sender = TelegramSender(context.bot, chat_id)
        for result in await asyncio.to_thread(services.monitor.run):
            try:
                if services.monitor.should_report(result):
                    await sender.send(messages.watch_problem_text(result), silent=True)
                    services.monitor.mark_reported(result)
                await send_price_alerts(services, sender, result)
            except TelegramError as exc:
                log.warning("Gün içi uyarı gönderilemedi, yeniden denenecek: %s", exc)

    return job


def make_training_job(services: BotServices, chat_id: int):
    """Haftalık: modeli olmayan ya da eskiyen piyasaların tahmin modellerini eğitir."""

    async def job(context: ContextTypes.DEFAULT_TYPE) -> None:
        if services.train is None:
            return
        sender = TelegramSender(context.bot, chat_id)
        for market in STOCK_MARKETS:
            if not services.store.symbols(market):
                continue
            if not needs_training(services.settings.data_dir, market):
                continue
            title = spec(market).title
            log.info("%s: tahmin modelleri eğitiliyor", title)
            try:
                models = await asyncio.to_thread(services.train, market)
            except Exception as exc:
                log.exception("%s: model eğitimi başarısız", title, extra={"alert": False})
                await sender.send(
                    f"❗ {messages.esc(title)}: model eğitimi başarısız: "
                    f"{messages.esc(type(exc).__name__)}: {messages.esc(exc)}",
                    silent=True,
                )
                continue
            with services.open_db() as db:
                text = messages.forecast_status_text(market, models, live_accuracy(db, market))
            await sender.send(text, silent=True)

    return job


def build_application(
    token: str,
    chat_id: int,
    services: BotServices,
    at: time | None = None,
    *,
    us_at: time | None = None,
    alerts: bool = True,
) -> Application:
    """Komutları, kalp atışını ve günlük işleri kurulmuş bot.

    `at` (İstanbul saati) BIST'in, `us_at` (New York saati) ABD'nin günlük işidir;
    verilmeyen iş kurulmaz. ABD raporu Türkiye'de gece geldiği için sessiz gider.
    `alerts=True` ise bot açılınca kısa bir "başladı" mesajı gönderir ve
    programdaki hataları Telegram'a uyarı olarak iletir.
    """
    root = logging.getLogger(ROOT_LOGGER)
    watch_every = services.settings.alert_interval if services.monitor is not None else 0

    async def post_init(application: Application) -> None:
        await application.bot.set_my_commands([BotCommand(n, d) for n, d in COMMANDS])
        if not alerts:
            return
        sender = TelegramSender(application.bot, chat_id)
        handler = TelegramAlertHandler(sender, asyncio.get_running_loop())
        root.addHandler(handler)
        application.bot_data["alert_handler"] = handler
        schedule = schedule_text(at, us_at, watch_every)
        try:
            await sender.send(messages.startup_text(version_text(), schedule), silent=True)
        except TelegramError as exc:
            log.warning("Başlangıç mesajı gönderilemedi: %s", exc)

    async def post_shutdown(application: Application) -> None:
        handler = application.bot_data.pop("alert_handler", None)
        if handler is not None:
            root.removeHandler(handler)

    application = (
        Application.builder().token(token).post_init(post_init).post_shutdown(post_shutdown).build()
    )
    application.job_queue.run_repeating(
        make_heartbeat_job(services.settings.data_dir),
        interval=BEAT_INTERVAL,
        first=0,
        name="kalp-atisi",
    )
    application.add_handler(TypeHandler(Update, make_guard(chat_id)), group=-1)
    commands = Commands(services)
    for name, _ in COMMANDS:
        application.add_handler(CommandHandler(name, _command_handler(getattr(commands, name))))
    application.add_handler(CommandHandler(["start", "help"], _command_handler(commands.yardim)))
    application.add_handler(MessageHandler(filters.COMMAND, _unknown))
    application.add_error_handler(_on_error)
    weekdays = (1, 2, 3, 4, 5)  # python-telegram-bot: 0 = pazar
    if at is not None:
        application.job_queue.run_daily(
            make_daily_job(services, chat_id, Market.BIST),
            time=at.replace(tzinfo=clock.BIST_TZ),
            days=weekdays,
            name="gunluk-dongu",
        )
    if us_at is not None:
        application.job_queue.run_daily(
            make_daily_job(services, chat_id, Market.US, silent=True),
            time=us_at.replace(tzinfo=clock.NYSE_TZ),
            days=weekdays,
            name="gunluk-dongu-abd",
        )
    if watch_every:
        application.job_queue.run_repeating(
            make_watch_job(services, chat_id),
            interval=timedelta(minutes=watch_every),
            first=15,
            name="gun-ici-izleme",
        )
    if services.train is not None:
        application.job_queue.run_daily(
            make_training_job(services, chat_id),
            time=TRAINING_AT.replace(tzinfo=clock.BIST_TZ),
            days=(6,),  # cumartesi
            name="model-egitimi",
        )
    return application


def schedule_text(at: time | None, us_at: time | None, watch_every: int = 0) -> str:
    """Başlangıç mesajı ve konsol için günlük işlerin saatleri."""
    parts = []
    if at is not None:
        parts.append(f"BIST hafta içi {at:%H:%M} (İstanbul)")
    if us_at is not None:
        parts.append(f"ABD hafta içi {us_at:%H:%M} (New York, veri varsa)")
    text = "Günlük döngü: " + "; ".join(parts) + "." if parts else "Günlük döngü kapalı."
    if watch_every:
        text += f" Gün içi düşüş kontrolü: seans sürerken {watch_every} dakikada bir."
    return text
