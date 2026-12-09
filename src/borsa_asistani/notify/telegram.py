"""Telegram gönderici, yetki kontrolü ve bot uygulaması.

Bot yalnızca ayarlardaki sohbet kimliğine (`BORSA_TELEGRAM_CHAT_ID`) yanıt
verir; başka birinden gelen mesajlar yanıtsız bırakılır ve loglanır.

`borsa bot` aynı süreçte hem komutları dinler hem de her işlem günü akşamı
günlük döngüyü çalıştırıp raporu gönderir.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import time
from typing import Any, Protocol

from sqlalchemy.orm import Session
from telegram import Bot, BotCommand, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from borsa_asistani.core import clock
from borsa_asistani.core.config import Settings
from borsa_asistani.core.logger import get_logger
from borsa_asistani.data.models import Market
from borsa_asistani.notify import messages
from borsa_asistani.portfolio.manager import (
    SessionReport,
    get_portfolio,
    list_portfolios,
    unnotified_events,
)
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import load_sectors

log = get_logger(__name__)

SYMBOL_PATTERN = re.compile(r"^[A-Z0-9]{2,10}$")

COMMANDS = [
    ("portfoy", "Portföylerin değeri ve pozisyonları"),
    ("sinyaller", "Sonraki açılışta uygulanacak emirler"),
    ("hisse", "Hisse durumu, ör. /hisse THYAO"),
    ("performans", "Portföy getirisi ve XU100 karşılaştırması"),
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


class TelegramSender:
    """Tek bir sohbete HTML mesaj gönderir; uzun mesajları böler."""

    def __init__(self, bot: _MessageBot, chat_id: int):
        self.bot = bot
        self.chat_id = chat_id

    async def send(self, text: str) -> None:
        for part in messages.split_message(text):
            await self.bot.send_message(chat_id=self.chat_id, text=part, parse_mode=ParseMode.HTML)


async def deliver(sender: TelegramSender, db: Session, reports: Sequence[SessionReport]) -> int:
    """Günlük raporu ve bekleyen uyarıları gönderir; gönderilen mesaj sayısını döndürür.

    Uyarılar yalnızca başarıyla gönderildikten sonra `notified=True` yapılır;
    gönderim başarısız olursa bir sonraki çalıştırmada yeniden denenir.
    """
    sent = 0
    for text in messages.daily_report(reports):
        await sender.send(text)
        sent += 1
    events = unnotified_events(db)
    text = messages.alerts((event.portfolio.name, event) for event in events)
    if text:
        await sender.send(text)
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
    #: Günlük döngü: veriyi güncelleyip portföyleri işler (eşzamanlı, uzun sürebilir)
    cycle: Callable[[], list[SessionReport]] | None = None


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
            return messages.portfolios_text(list_portfolios(db))

    def sinyaller(self, args: Sequence[str]) -> list[str]:
        with self.services.open_db() as db:
            return [messages.signals_text(list_portfolios(db))]

    def hisse(self, args: Sequence[str]) -> list[str]:
        if not args:
            return ["Kullanım: /hisse THYAO"]
        symbol = args[0].upper().removeprefix("#")
        if not SYMBOL_PATTERN.match(symbol):
            return ["Geçersiz hisse kodu. Örnek: /hisse THYAO"]
        bars = self.services.store.read(Market.BIST, symbol)
        if bars.empty:
            return [f"<b>{symbol}</b> için kayıtlı veri yok (takip edilen endekste olmayabilir)."]
        with self.services.open_db() as db:
            holdings = [
                (p.name, pos.mark_price / pos.entry_price - 1)
                for p in list_portfolios(db)
                for pos in p.positions
                if pos.symbol == symbol
            ]
        sector = load_sectors(self.services.settings.data_dir).get(symbol)
        return [messages.stock_text(symbol, bars, sector, holdings)]

    def performans(self, args: Sequence[str]) -> list[str]:
        name = self.services.settings.benchmark
        benchmark = self.services.store.read(Market.INDEX, name)
        with self.services.open_db() as db:
            portfolios = list_portfolios(db)
            if not portfolios:
                return ["Henüz portföy yok."]
            return [messages.performance_text(p, benchmark, name) for p in portfolios]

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
            log.exception("Komut başarısız: %s %s", method.__name__, args)
            texts = ["Komut çalışırken bir hata oluştu; ayrıntı loglarda."]
        await reply(update, texts)

    return handle


async def _unknown(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(update, ["Bilinmeyen komut. Komut listesi için /yardim"])


async def _on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Telegram botunda hata", exc_info=context.error)


def make_daily_job(services: BotServices, chat_id: int):
    """Her işlem günü akşamı: günlük döngü → rapor ve uyarılar."""

    async def job(context: ContextTypes.DEFAULT_TYPE) -> None:
        if not clock.is_trading_day(clock.today()):
            log.info("%s: borsa kapalı, günlük döngü atlandı", clock.today())
            return
        sender = TelegramSender(context.bot, chat_id)
        if services.cycle is None:
            return
        try:
            reports = await asyncio.to_thread(services.cycle)
        except Exception as exc:
            log.exception("Günlük döngü başarısız")
            await sender.send(
                f"❗ Günlük döngü başarısız: {messages.esc(type(exc).__name__)}: "
                f"{messages.esc(exc)}"
            )
            return
        if not reports:
            await sender.send(
                "ℹ️ Bugün işlenecek yeni gün yok (veri henüz inmemiş olabilir; loglara bakın)."
            )
        with services.open_db() as db:
            await deliver(sender, db, reports)

    return job


def build_application(
    token: str, chat_id: int, services: BotServices, at: time | None = None
) -> Application:
    """Komutları ve (verilirse) `at` saatindeki günlük işi kurulmuş bot uygulaması."""

    async def post_init(application: Application) -> None:
        await application.bot.set_my_commands([BotCommand(n, d) for n, d in COMMANDS])

    application = Application.builder().token(token).post_init(post_init).build()
    application.add_handler(TypeHandler(Update, make_guard(chat_id)), group=-1)
    commands = Commands(services)
    for name in ("portfoy", "sinyaller", "hisse", "performans", "yardim"):
        application.add_handler(CommandHandler(name, _command_handler(getattr(commands, name))))
    application.add_handler(CommandHandler(["start", "help"], _command_handler(commands.yardim)))
    application.add_handler(MessageHandler(filters.COMMAND, _unknown))
    application.add_error_handler(_on_error)
    if at is not None:
        application.job_queue.run_daily(
            make_daily_job(services, chat_id),
            time=at.replace(tzinfo=clock.BIST_TZ),
            days=(1, 2, 3, 4, 5),  # python-telegram-bot: 0 = pazar
            name="gunluk-dongu",
        )
    return application
