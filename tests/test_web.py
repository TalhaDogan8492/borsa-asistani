import json
import re
import shutil
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from helpers import make_bars, wave_bars
from pydantic import SecretStr
from typer.testing import CliRunner

from borsa_asistani.cli import app as cli_app
from borsa_asistani.core import clock
from borsa_asistani.core.config import Settings, get_settings
from borsa_asistani.data.models import Market
from borsa_asistani.portfolio.db import Event, open_db
from borsa_asistani.portfolio.manager import create_portfolio, get_portfolio, run_portfolio
from borsa_asistani.storage.bars import BarStore
from borsa_asistani.storage.instruments import save_instruments
from borsa_asistani.trading.risk import RiskConfig
from borsa_asistani.web import views
from borsa_asistani.web.app import CSP, create_app
from borsa_asistani.web.auth import LoginLimiter, fingerprint, hash_password, verify_password

PASSWORD = "dogru-parola"
#: Testler hızlı olsun diye az tekrarlı özet
HASH = hash_password(PASSWORD, iterations=1000)


# --- parola ve deneme sınırı -----------------------------------------------------------


def test_parola_ozeti():
    encoded = hash_password(PASSWORD, iterations=1000)
    assert encoded.startswith("pbkdf2_sha256:1000:") and "$" not in encoded
    assert encoded != hash_password(PASSWORD, iterations=1000)  # her seferinde yeni tuz
    assert verify_password(PASSWORD, encoded)
    assert not verify_password("yanlis-parola", encoded)
    assert not verify_password(PASSWORD, "bozuk")
    assert not verify_password(PASSWORD, "md5:1:abc:def")
    with pytest.raises(ValueError, match="en az"):
        hash_password("kisa")
    assert fingerprint(encoded) != fingerprint(HASH)


def test_giris_deneme_siniri():
    now = [0.0]
    limiter = LoginLimiter(max_failures=3, window=60, clock=lambda: now[0])
    for _ in range(3):
        assert not limiter.blocked("1.2.3.4")
        limiter.failed("1.2.3.4")
    assert limiter.blocked("1.2.3.4")
    assert not limiter.blocked("5.6.7.8")
    now[0] = 61
    assert not limiter.blocked("1.2.3.4")
    limiter.failed("1.2.3.4")
    limiter.succeeded("1.2.3.4")
    assert not limiter.blocked("1.2.3.4")


# --- veri ve uygulama --------------------------------------------------------------------


@pytest.fixture(scope="module")
def seeded(tmp_path_factory) -> Path:
    """Fiyatlar, işlenmiş bir portföy ve bir rapor (modül başına bir kez üretilir)."""
    data_dir = tmp_path_factory.mktemp("web") / "veri"
    store = BarStore(data_dir)
    start, end = date(2024, 1, 1), date(2025, 12, 31)
    for i, symbol in enumerate(["AKBNK", "THYAO", "SISE"]):
        store.write(Market.BIST, symbol, wave_bars(start, end, 50 + 20 * i, 50 + 15 * i, i))
    store.write(Market.INDEX, "XU100", make_bars(start, end, 9000, 5))
    save_instruments(data_dir, {"THYAO": {"sector": "Ulaştırma"}, "AKBNK": {"sector": "Banka"}})

    with open_db(data_dir / "portfoy.sqlite")() as db:
        portfolio = create_portfolio(
            db,
            "trend",
            "trend",
            100_000,
            RiskConfig(max_positions=2, stop_atr=2.0),
            0.0015,
            0.001,
            strategy_params={"fast": 10, "slow": 40, "momentum": 20},
        )
        run_portfolio(db, portfolio, store, date(2025, 3, 3))
        run_portfolio(db, portfolio, store, date(2025, 12, 31))
        portfolio.events.append(Event(day=date(2025, 12, 31), kind="stop", message="<b>deneme</b>"))
        db.commit()

    reports = data_dir / "reports"
    reports.mkdir()
    (reports / "backtest-trend-20251231.html").write_text(
        "<!DOCTYPE html><title>rapor</title>", encoding="utf-8"
    )
    (data_dir / "gizli.html").write_text("gizli", encoding="utf-8")
    return data_dir


@pytest.fixture
def settings(seeded) -> Settings:
    data_dir = get_settings().data_dir
    shutil.copytree(seeded, data_dir)
    return Settings(
        data_dir=data_dir, web_password_hash=HASH, web_secret_key=SecretStr("anahtar" * 6)
    )


@pytest.fixture
def client(settings) -> TestClient:
    return TestClient(create_app(settings), follow_redirects=False)


def login(client: TestClient, password: str = PASSWORD, next: str = "/"):
    return client.post("/giris", data={"password": password, "next": next})


def test_parola_yoksa_uygulama_kurulmaz(settings):
    with pytest.raises(ValueError, match="borsa web password"):
        create_app(Settings(data_dir=settings.data_dir))
    open_app = TestClient(create_app(Settings(data_dir=settings.data_dir), auth=False))
    assert open_app.get("/").status_code == 200


def test_giris_gerekli(client):
    response = client.get("/portfoy/trend")
    assert response.status_code == 303
    assert response.headers["location"] == "/giris?next=/portfoy/trend"
    response = client.get("/sinyaller/tablo", headers={"HX-Request": "true"})
    assert response.status_code == 401 and response.headers["HX-Redirect"].startswith("/giris")
    assert client.get("/static/app.css").status_code == 200  # stil dosyası açık
    assert "surum" in client.get("/saglik").json()  # girişsiz
    assert client.get("/giris").status_code == 200


def test_giris_ve_cikis(client):
    response = login(client, "yanlis-parola")
    assert response.status_code == 401 and "Parola yanlış" in response.text

    response = login(client, next="/hisseler")
    assert response.status_code == 303 and response.headers["location"] == "/hisseler"
    assert client.get("/").status_code == 200
    assert client.get("/giris").status_code == 303  # zaten girişli

    assert client.post("/cikis").status_code == 303
    assert client.get("/").status_code == 303


def test_acik_yonlendirme_yok(client):
    for target in ["//kotu.example", "https://kotu.example", "/\\kotu.example"]:
        assert login(client, next=target).headers["location"] == "/"
        client.post("/cikis")


def test_cok_hatali_giris_engellenir(client):
    for _ in range(5):
        assert login(client, "yanlis-parola").status_code == 401
    response = login(client)
    assert response.status_code == 429 and "Çok fazla" in response.text


def test_parola_degisince_oturum_gecersiz(settings):
    first = TestClient(create_app(settings), follow_redirects=False)
    login(first)
    assert first.get("/").status_code == 200
    new_hash = SecretStr(hash_password("yeni-parola1", 1000))
    changed = settings.model_copy(update={"web_password_hash": new_hash})
    second = TestClient(create_app(changed), follow_redirects=False)
    second.cookies = first.cookies
    assert second.get("/").status_code == 303


def test_guvenlik_basliklari(client):
    cookie = login(client).headers["set-cookie"].lower()
    assert cookie.startswith("borsa_oturum=")
    assert "httponly" in cookie and "samesite=lax" in cookie
    response = client.get("/")
    assert response.headers["Content-Security-Policy"] == CSP
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Cache-Control"] == "no-store"


def _chart(html: str, chart_id: str) -> dict:
    match = re.search(
        rf'<script type="application/json" id="{chart_id}">(.*?)</script>', html, re.S
    )
    assert match, chart_id
    return json.loads(match.group(1))


def test_ozet(client):
    login(client)
    html = client.get("/").text
    assert 'href="/portfoy/trend"' in html
    assert "&lt;b&gt;deneme&lt;/b&gt;" in html  # olay metni kaçırılır
    chart = _chart(html, "ozet-grafik")
    assert chart["kind"] == "returns"
    assert chart["series"][0]["name"] == "trend"
    assert chart["series"][0]["points"][0] == {"time": "2025-03-03", "value": 0.0}
    assert [b["name"] for b in chart["benchmarks"]] == ["XU100"]
    assert chart["benchmarks"][0]["points"][0]["value"] == 0.0
    assert "100.000 TL" not in html and " TL</div>" in html


def test_portfoy_sayfasi(client):
    login(client)
    html = client.get("/portfoy/trend").text
    assert "Pozisyonlar" in html and "Kapanan işlemler" in html
    assert "stop 2.0 ATR" in html
    chart = _chart(html, "portfoy-grafik")
    assert chart["series"][0]["points"][0]["value"] == 100_000
    assert chart["benchmarks"][0]["name"] == "XU100"
    assert chart["benchmarks"][0]["points"][0]["value"] == 100_000
    assert "Portföy değeri ve XU100" in html and "Borsa İstanbul" in html
    response = client.get("/portfoy/yok")
    assert response.status_code == 404 and "adında portföy yok" in response.text


def test_sinyaller(client, settings):
    login(client)
    html = client.get("/sinyaller").text
    assert 'hx-get="/sinyaller/tablo"' in html and "gerçekleşti" in html
    partial = client.get("/sinyaller/tablo", params={"durum": "gerçekleşti", "hisse": "thy"}).text
    assert "<html" not in partial
    symbols = set(re.findall(r'href="/hisse/(\w+)"', partial))
    assert symbols <= {"THYAO"}
    assert "bekliyor" not in partial
    empty = client.get("/sinyaller/tablo", params={"portfoy": "yok"}).text
    assert "uyan emir yok" in empty


def test_hisseler_ve_hisse(client):
    login(client)
    html = client.get("/hisseler").text
    assert all(s in html for s in ["AKBNK", "THYAO", "SISE", "Ulaştırma"])

    response = client.get("/hisse/thyao")
    assert response.status_code == 307 and response.headers["location"] == "/hisse/THYAO"
    response = client.get("/hisse/THYAO")
    assert response.headers["content-encoding"] == "gzip"
    html = response.text
    assert "SMA200" in html and "Trend takibi" in html and "Ulaştırma" in html
    chart = _chart(html, "hisse-grafik")
    assert chart["kind"] == "stock"
    assert len(chart["candles"]) == len(chart["volume"]) > 400
    assert chart["sma200"][0]["time"] > chart["candles"][0]["time"]  # NaN'lar atlandı
    assert all(m["side"] in {"buy", "sell"} for m in chart["markers"])
    assert client.get("/hisse/YOKK").status_code == 404
    assert client.get("/hisse/..%2F..%2Fgizli").status_code == 404


def test_backtest_raporlari(client):
    login(client)
    html = client.get("/backtest").text
    assert "backtest-trend-20251231.html" in html
    response = client.get("/backtest/rapor/backtest-trend-20251231.html")
    assert response.status_code == 200 and "<title>rapor</title>" in response.text
    assert "unsafe-inline" in response.headers["Content-Security-Policy"]
    assert client.get("/backtest/rapor/..%2Fgizli.html").status_code == 404
    assert client.get("/backtest/rapor/yok.html").status_code == 404


def test_rapor_yolu_disari_cikamaz(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "a.html").write_text("x", encoding="utf-8")
    (tmp_path / "b.html").write_text("x", encoding="utf-8")
    assert views.report_file(reports, "a.html") == (reports / "a.html").resolve()
    for name in ["../b.html", "..\\b.html", "b.html", "a.txt", ""]:
        assert views.report_file(reports, name) is None
    assert views.backtest_reports(tmp_path / "yok") == []


def test_hisse_listesi_degisimleri(settings):
    rows = {r["symbol"]: r for r in views.stock_list(BarStore(settings.data_dir), {})}
    bars = BarStore(settings.data_dir).read(Market.BIST, "SISE")
    close = bars["close"]
    assert rows["SISE"]["close"] == pytest.approx(close.iloc[-1])
    assert rows["SISE"]["change"] == pytest.approx(close.iloc[-1] / close.iloc[-2] - 1)
    assert rows["SISE"]["month"] == pytest.approx(close.iloc[-1] / close.iloc[-22] - 1)
    assert rows["SISE"]["day"] == date(2025, 12, 31)


def test_bos_depo_ve_portfoysuz(tmp_path):
    settings = Settings(data_dir=tmp_path / "bos", web_password_hash=HASH)
    client = TestClient(create_app(settings), follow_redirects=False)
    login(client)
    assert "Henüz portföy yok" in client.get("/").text
    assert "Borsa İstanbul için fiyat verisi yok" in client.get("/hisseler").text
    html = client.get("/hisseler", params={"piyasa": "abd"}).text
    assert "borsa data update --market ABD" in html
    assert client.get("/hisseler", params={"piyasa": "kripto"}).status_code == 404
    assert "Henüz rapor yok" in client.get("/backtest").text
    assert "uyan emir yok" in client.get("/sinyaller").text


def test_abd_portfoyu_ve_hisseleri(settings):
    """ABD portföyü kendi para birimi, kıyaslaması ve hisse adresleriyle gösterilir."""
    start, end = date(2024, 1, 2), date(2025, 12, 31)
    store = BarStore(settings.data_dir)
    for i, symbol in enumerate(["AAPL", "BRK-B"]):
        store.write(Market.US, symbol, wave_bars(start, end, 150 + 30 * i, 55, i, clock.NYSE))
    store.write(Market.INDEX, "SPY", make_bars(start, end, 450, 0.5, clock.NYSE))
    save_instruments(settings.data_dir, {"AAPL": {"sector": "Teknoloji"}}, Market.US)
    with open_db(settings.data_dir / "portfoy.sqlite")() as db:
        portfolio = create_portfolio(
            db,
            "abd",
            "trend",
            10_000,
            RiskConfig(max_positions=2),
            0.001,
            0.0005,
            strategy_params={"fast": 10, "slow": 40, "momentum": 20},
            market=Market.US,
        )
        run_portfolio(db, portfolio, store, date(2025, 3, 3))
        run_portfolio(db, portfolio, store, date(2025, 12, 31))
        assert portfolio.trades or portfolio.positions
        db.commit()

    client = TestClient(create_app(settings), follow_redirects=False)
    login(client)
    html = client.get("/").text
    chart = _chart(html, "ozet-grafik")
    assert sorted(b["name"] for b in chart["benchmarks"]) == ["SPY", "XU100"]
    assert " USD</div>" in html and "SPY <b" in html

    html = client.get("/portfoy/abd").text
    assert "Portföy değeri ve SPY" in html and "10.000 USD ile başladı" in html
    assert "/hisse/AAPL?piyasa=ABD" in html or "/hisse/BRK-B?piyasa=ABD" in html
    assert _chart(html, "portfoy-grafik")["benchmarks"][0]["name"] == "SPY"

    html = client.get("/hisseler", params={"piyasa": "ABD"}).text
    assert "/hisse/BRK-B?piyasa=ABD" in html and "Teknoloji" in html and "THYAO" not in html
    html = client.get("/hisse/BRK-B", params={"piyasa": "ABD"}).text
    assert "USD" in html and "ABD (NYSE/NASDAQ)" in html and "abd" in html
    response = client.get("/hisse/aapl", params={"piyasa": "ABD"})
    assert response.headers["location"] == "/hisse/AAPL?piyasa=ABD"
    # Piyasa belirtilmezse veri bulunan piyasa seçilir
    assert "Teknoloji" in client.get("/hisse/AAPL").text


# --- CLI --------------------------------------------------------------------------------


def test_cli_web(monkeypatch):
    runner = CliRunner()
    result = runner.invoke(cli_app, ["web", "password"], input="cok-gizli-1\ncok-gizli-1\n")
    assert result.exit_code == 0, result.output
    encoded = re.search(r"BORSA_WEB_PASSWORD_HASH=(\S+)", result.output).group(1)
    assert verify_password("cok-gizli-1", encoded)
    assert re.search(r"BORSA_WEB_SECRET_KEY=\S{30,}", result.output)

    result = runner.invoke(cli_app, ["web", "password"], input="kisa\nkisa\n")
    assert result.exit_code == 2

    result = runner.invoke(cli_app, ["web"])
    assert result.exit_code == 2 and "parolası ayarlı değil" in result.output
    assert runner.invoke(cli_app, ["web", "--no-auth", "--host", "0.0.0.0"]).exit_code == 2

    started = {}
    import uvicorn

    monkeypatch.setattr(
        uvicorn, "run", lambda app, host, port, **kw: started.update(h=host, p=port)
    )
    result = runner.invoke(cli_app, ["web", "--no-auth", "--port", "8123"])
    assert result.exit_code == 0, result.output
    assert started == {"h": "127.0.0.1", "p": 8123}


def test_portfoy_sayfasi_veriyi_degistirmez(client, settings):
    login(client)
    with open_db(settings.data_dir / "portfoy.sqlite")() as db:
        before = (len(get_portfolio(db, "trend").orders), get_portfolio(db, "trend").cash)
    for path in ["/", "/portfoy/trend", "/sinyaller", "/hisse/THYAO"]:
        assert client.get(path).status_code == 200
    with open_db(settings.data_dir / "portfoy.sqlite")() as db:
        after = (len(get_portfolio(db, "trend").orders), get_portfolio(db, "trend").cash)
    assert before == after


def test_hsts_yalnizca_https_ve_gercek_alan_adinda(settings):
    secure = settings.model_copy(update={"web_secure_cookie": True})
    client = TestClient(create_app(secure), base_url="https://borsa.ornek.com")
    assert client.get("/giris").headers["strict-transport-security"] == "max-age=31536000"
    local = TestClient(create_app(secure), base_url="https://localhost")
    assert "strict-transport-security" not in local.get("/giris").headers
    plain = TestClient(create_app(settings), base_url="https://borsa.ornek.com")
    assert "strict-transport-security" not in plain.get("/giris").headers


def test_saglik(settings):
    from borsa_asistani.core import clock
    from borsa_asistani.ops.health import beat

    client = TestClient(create_app(settings))
    # örnek portföyün son günü 31.12.2025: bugüne göre geride
    response = client.get("/saglik")
    assert response.status_code == 503
    assert response.json()["sorunlar"] == ["1 portföy son işlem gününü işlememiş"]

    with open_db(settings.data_dir / "portfoy.sqlite")() as db:
        get_portfolio(db, "trend").last_session = clock.last_completed_session()
        db.commit()
    response = client.get("/saglik")
    assert response.status_code == 200 and response.json()["durum"] == "ok"

    # sunucuda zamanlayıcının kalp atışı da beklenir
    strict = TestClient(create_app(settings.model_copy(update={"health_scheduler": True})))
    assert "hiç çalışmamış" in strict.get("/saglik").json()["sorunlar"][0]
    beat(settings.data_dir)
    assert strict.get("/saglik").status_code == 200
