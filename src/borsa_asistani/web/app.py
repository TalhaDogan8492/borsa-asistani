"""Web paneli: FastAPI uygulaması.

Panel yalnızca okur (portföyleri değiştirmez). Tek kullanıcılıdır: parola
özeti `BORSA_WEB_PASSWORD_HASH` ayarında durur, giriş yapan tarayıcıya imzalı
bir oturum çerezi verilir. Aynı adresten 15 dakikada 5 hatalı giriş olursa
giriş geçici olarak kapanır.

Başlatmak için: `borsa web` (varsayılan http://127.0.0.1:8000).
"""

import math
import secrets
from collections.abc import Callable, Iterator
from datetime import date, datetime
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from borsa_asistani import version_text
from borsa_asistani.analysis.explain import EventFetcher, default_events
from borsa_asistani.backtest.report import num, pct
from borsa_asistani.core.config import Settings, get_settings
from borsa_asistani.core.logger import get_logger
from borsa_asistani.core.markets import STOCK_MARKETS, Market, spec
from borsa_asistani.notify.messages import macro_value_text
from borsa_asistani.ops.health import heartbeat_problem, lagging_sessions
from borsa_asistani.portfolio.db import Portfolio, Recommendation, db_path, open_db
from borsa_asistani.portfolio.manager import list_portfolios, list_recommendations
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import load_sectors
from borsa_asistani.web import views
from borsa_asistani.web.auth import LoginLimiter, fingerprint, verify_password

log = get_logger(__name__)

HERE = Path(__file__).parent
SESSION_COOKIE = "borsa_oturum"
SESSION_DAYS = 7
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

#: Sayfalar için içerik güvenlik politikası: betikler yalnızca bu sunucudan ve
#: sürümü sabitlenmiş, bütünlük karması doğrulanan CDN dosyalarından yüklenir.
CSP = (
    "default-src 'self'; script-src 'self' https://unpkg.com; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; "
    "font-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)
#: Backtest raporları kendi içinde CSS/JS barındıran, bizim ürettiğimiz dosyalardır
REPORT_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "img-src data:; frame-ancestors 'none'"
)


class LoginRequired(Exception):
    pass


# --- şablon filtreleri ------------------------------------------------------------------


def signed_pct(value: float | None, digits: int = 1) -> str:
    text = pct(value, digits)
    if value is not None and math.isfinite(value) and value > 0:
        return f"+{text}"
    return text


def tone(value: float | None) -> str:
    """Pozitif/negatif değer için CSS sınıfı."""
    if value is None or not math.isfinite(value) or value == 0:
        return ""
    return "pos" if value > 0 else "neg"


def day_text(value: date | datetime | None) -> str:
    if value is None:
        return "—"
    if isinstance(value, datetime):
        return f"{value:%d.%m.%Y %H:%M}"
    return f"{value:%d.%m.%Y}"


def make_templates() -> Jinja2Templates:
    templates = Jinja2Templates(directory=HERE / "templates")
    env = templates.env
    env.filters.update(num=num, pct=pct, spct=signed_pct, tone=tone, day=day_text)
    env.globals.update(version=version_text(), stock_url=views.stock_url)
    env.filters.update(macro=macro_value_text)
    return templates


# --- uygulama -----------------------------------------------------------------------


def create_app(
    settings: Settings | None = None,
    *,
    auth: bool = True,
    store: BarStore | None = None,
    session_factory: Callable[[], Session] | None = None,
    limiter: LoginLimiter | None = None,
    fetch_events: EventFetcher | None = default_events,
) -> FastAPI:
    """Web uygulamasını kurar. `auth=False` yalnızca yerel kullanım içindir."""
    settings = settings or get_settings()
    password_hash = (
        settings.web_password_hash.get_secret_value() if settings.web_password_hash else ""
    )
    if auth and not password_hash:
        raise ValueError(
            "Web paneli parolası ayarlı değil: `borsa web password` ile özet üretip "
            ".env dosyasına BORSA_WEB_PASSWORD_HASH olarak yazın"
        )
    secret = settings.web_secret_key.get_secret_value() if settings.web_secret_key else ""
    if not secret:
        if auth:
            log.warning("BORSA_WEB_SECRET_KEY boş: oturumlar sunucu her başladığında sıfırlanır")
        secret = secrets.token_urlsafe(32)

    store = store or BarStore(settings.data_dir)
    session_factory = session_factory or open_db(db_path(settings.data_dir))
    limiter = limiter or LoginLimiter()
    templates = make_templates()
    reports_dir = settings.data_dir / "reports"

    def sectors_of(market: Market) -> dict[str, str]:
        return load_sectors(settings.data_dir, market)

    session_mark = fingerprint(password_hash) if password_hash else ""

    app = FastAPI(title="Borsa Asistanı", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        session_cookie=SESSION_COOKIE,
        max_age=SESSION_DAYS * 24 * 3600,
        same_site="lax",
        https_only=settings.web_secure_cookie,
    )
    # Hisse sayfasındaki grafik verisi büyük (~800 KB); sıkıştırınca ~8'de birine iner
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers.setdefault("Cache-Control", "no-store")
        if (
            settings.web_secure_cookie
            and request.url.scheme == "https"
            and request.url.hostname not in LOCAL_HOSTS
        ):
            # tarayıcı bu siteye bir yıl boyunca yalnızca HTTPS ile bağlansın
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    def get_db() -> Iterator[Session]:
        with session_factory() as db:
            yield db

    def require_login(request: Request) -> None:
        if auth and request.session.get("auth") != session_mark:
            raise LoginRequired

    Db = Annotated[Session, Depends(get_db)]
    protected = [Depends(require_login)]

    def render(request: Request, name: str, context: dict, status_code: int = 200):
        context.setdefault("active", "")
        context.setdefault("auth", auth)
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    @app.exception_handler(LoginRequired)
    async def to_login(request: Request, exc: LoginRequired):
        target = "/giris?next=" + quote(request.url.path)
        if request.headers.get("HX-Request"):
            return Response(status_code=401, headers={"HX-Redirect": target})
        return RedirectResponse(target, status_code=303)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code == 404:
            return render(
                request, "error.html", {"title": "Bulunamadı", "message": exc.detail}, 404
            )
        return HTMLResponse(str(exc.detail), status_code=exc.status_code)

    # --- herkese açık ----------------------------------------------------------------

    @app.get("/saglik")
    def health() -> JSONResponse:
        """Dış izleme servisleri için: sorun yoksa 200, varsa 503 ve kısa açıklama."""
        problems = []
        if problem := heartbeat_problem(settings.data_dir, required=settings.health_scheduler):
            problems.append(problem)
        try:
            with session_factory() as db:
                # süresi dolan öneriler artık işlenmez; geride kalmış sayılmaz
                finished = Portfolio.recommendation.has(Recommendation.closed.is_not(None))
                rows = db.execute(select(Portfolio.market, Portfolio.last_session).where(~finished))
                lagging = lagging_sessions((market, day) for market, day in rows)
        except SQLAlchemyError:
            log.exception("Sağlık kontrolünde veritabanı okunamadı")
            problems.append("veritabanı okunamadı")
        else:
            if lagging:
                problems.append(f"{lagging} portföy son işlem gününü işlememiş")
        return JSONResponse(
            {
                "durum": "sorunlu" if problems else "ok",
                "surum": version_text(),
                "sorunlar": problems,
            },
            status_code=503 if problems else 200,
        )

    @app.get("/giris", response_class=HTMLResponse)
    def login_page(request: Request, next: str = "/"):
        if not auth or request.session.get("auth") == session_mark:
            return RedirectResponse(_safe_next(next), status_code=303)
        return render(request, "login.html", {"next": _safe_next(next)})

    @app.post("/giris", response_class=HTMLResponse)
    def login(
        request: Request,
        password: Annotated[str, Form()] = "",
        next: Annotated[str, Form()] = "/",
    ):
        client = request.client.host if request.client else "?"
        target = _safe_next(next)
        if limiter.blocked(client):
            log.warning("Web girişi geçici olarak engellendi: %s", client)
            return render(
                request,
                "login.html",
                {
                    "next": target,
                    "error": "Çok fazla hatalı deneme. 15 dakika sonra tekrar deneyin.",
                },
                429,
            )
        if not verify_password(password, password_hash):
            limiter.failed(client)
            log.warning("Hatalı web paneli parolası: %s", client)
            return render(request, "login.html", {"next": target, "error": "Parola yanlış."}, 401)
        limiter.succeeded(client)
        request.session.clear()
        request.session["auth"] = session_mark
        return RedirectResponse(target, status_code=303)

    @app.post("/cikis")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/giris", status_code=303)

    # --- sayfalar ----------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse, dependencies=protected)
    def index(request: Request, db: Db):
        data = views.dashboard(db, store, settings)
        return render(request, "index.html", {**data, "active": "ozet"})

    @app.get("/portfoy/{name}", response_class=HTMLResponse, dependencies=protected)
    def portfolio(request: Request, name: str, db: Db):
        data = views.portfolio_page(db, store, name, settings, sectors_of)
        if data is None:
            raise HTTPException(404, f"'{name}' adında portföy yok.")
        return render(request, "portfolio.html", {**data, "active": "ozet"})

    def _orders_context(db: Session, portfolio: str, status: str, symbol: str) -> dict:
        symbol = symbol.strip().upper()[:10]
        return {
            "orders": views.order_history(db, portfolio or None, status or None, symbol or None),
            "limit": views.ORDER_LIMIT,
            "filters": {"portfoy": portfolio, "durum": status, "hisse": symbol},
        }

    @app.get("/sinyaller", response_class=HTMLResponse, dependencies=protected)
    def signals(request: Request, db: Db, portfoy: str = "", durum: str = "", hisse: str = ""):
        context = _orders_context(db, portfoy, durum, hisse)
        context.update(
            portfolios=[
                *(p.name for p in list_portfolios(db)),
                *(r.portfolio.name for r in list_recommendations(db)),
            ],
            statuses=views.ORDER_STATUSES,
            active="sinyaller",
        )
        return render(request, "signals.html", context)

    @app.get("/sinyaller/tablo", response_class=HTMLResponse, dependencies=protected)
    def signals_table(
        request: Request, db: Db, portfoy: str = "", durum: str = "", hisse: str = ""
    ):
        return render(request, "_orders.html", _orders_context(db, portfoy, durum, hisse))

    @app.get("/hisseler", response_class=HTMLResponse, dependencies=protected)
    def stocks(request: Request, piyasa: str = "BIST"):
        try:
            market = spec(piyasa.upper()).market
        except ValueError:
            raise HTTPException(404, f"Bilinmeyen piyasa: {piyasa}") from None
        rows = views.stock_list(store, sectors_of(market), market)
        tabs = [(spec(m), bool(store.symbols(m))) for m in STOCK_MARKETS]
        return render(
            request,
            "stocks.html",
            {"rows": rows, "market": spec(market), "tabs": tabs, "active": "hisseler"},
        )

    @app.get("/hisse/{symbol}", response_class=HTMLResponse, dependencies=protected)
    def stock(request: Request, symbol: str, db: Db, piyasa: str | None = None):
        symbol = symbol.upper()
        if symbol != request.path_params["symbol"]:
            query = f"?piyasa={quote(piyasa)}" if piyasa else ""
            return RedirectResponse(f"/hisse/{quote(symbol)}{query}", status_code=307)
        data = views.stock_page(db, store, symbol, sectors_of, piyasa)
        if data is None:
            raise HTTPException(404, f"{symbol} için kayıtlı veri yok.")
        return render(request, "stock.html", {**data, "active": "hisseler"})

    @app.get("/hisse/{symbol}/etkenler", response_class=HTMLResponse, dependencies=protected)
    def stock_factors(request: Request, symbol: str, piyasa: str | None = None):
        data = views.factors_section(store, settings, symbol.upper(), piyasa, fetch_events)
        if data is None:
            raise HTTPException(404, f"{symbol} için kayıtlı veri yok.")
        return render(request, "_factors.html", data)

    @app.get("/backtest", response_class=HTMLResponse, dependencies=protected)
    def backtests(request: Request):
        reports = views.backtest_reports(reports_dir)
        return render(request, "backtests.html", {"reports": reports, "active": "backtest"})

    @app.get("/backtest/rapor/{name}", dependencies=protected)
    def backtest_report(name: str):
        path = views.report_file(reports_dir, name)
        if path is None:
            raise HTTPException(404, "Rapor bulunamadı.")
        return HTMLResponse(
            path.read_text(encoding="utf-8"), headers={"Content-Security-Policy": REPORT_CSP}
        )

    return app


def _safe_next(target: str) -> str:
    """Girişten sonra yalnızca bu sitedeki bir sayfaya dönülür (açık yönlendirme olmasın)."""
    if not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target
