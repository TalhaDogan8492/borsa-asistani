import http.server
import socket
import sqlite3
import threading
import zipfile
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime, timedelta

import pytest
from typer.testing import CliRunner

from borsa_asistani import version_text
from borsa_asistani.cli import app
from borsa_asistani.core import clock
from borsa_asistani.core.config import get_settings
from borsa_asistani.ops import backup, health
from borsa_asistani.portfolio.db import open_db
from borsa_asistani.portfolio.manager import create_portfolio, get_portfolio, list_portfolios
from borsa_asistani.storage.instruments import load_sectors, save_instruments
from borsa_asistani.trading.risk import RiskConfig

runner = CliRunner()
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


def test_surum_metni(monkeypatch):
    monkeypatch.delenv("BORSA_REVISION", raising=False)
    assert "(" not in version_text()
    monkeypatch.setenv("BORSA_REVISION", "0123456789abcdef")
    assert version_text().endswith("(0123456)")


# --- sağlık kontrolü --------------------------------------------------------------------


def test_kalp_atisi(tmp_path):
    assert health.last_beat(tmp_path) is None
    assert health.heartbeat_problem(tmp_path, required=False, now=NOW) is None
    assert "hiç çalışmamış" in health.heartbeat_problem(tmp_path, now=NOW)

    health.beat(tmp_path, now=NOW)
    assert health.last_beat(tmp_path) == NOW
    assert health.heartbeat_problem(tmp_path, now=NOW + timedelta(minutes=4)) is None
    problem = health.heartbeat_problem(tmp_path, now=NOW + timedelta(minutes=12))
    assert problem == "zamanlayıcı 12 dakikadır sinyal vermiyor"

    health.heartbeat_file(tmp_path).write_text("bozuk", encoding="utf-8")
    assert health.last_beat(tmp_path) is None


def test_geciken_portfoyler():
    # Çarşamba 10 Aralık 2025, 21:00 İstanbul: Salı işlenmiş olmalı, Çarşamba için henüz erken
    evening = datetime(2025, 12, 10, 21, 0, tzinfo=clock.BIST_TZ)

    def bist(*days):
        return [("BIST", day) for day in days]

    assert health.lagging_sessions(bist(date(2025, 12, 9)), evening) == 0
    assert health.lagging_sessions(bist(date(2025, 12, 8), None, date(2025, 12, 9)), evening) == 1
    # Ertesi gün 01:00: Çarşamba artık işlenmiş olmalı
    night = datetime(2025, 12, 11, 1, 0, tzinfo=clock.BIST_TZ)
    assert health.lagging_sessions(bist(date(2025, 12, 9)), night) == 1
    assert health.lagging_sessions(bist(date(2025, 12, 10)), night) == 0
    # Cumartesi: Cuma yeterli
    saturday = datetime(2025, 12, 13, 12, 0, tzinfo=clock.BIST_TZ)
    assert health.lagging_sessions(bist(date(2025, 12, 12)), saturday) == 0


def test_abd_portfoyu_kendi_takvimiyle_denetlenir():
    # 01:00 İstanbul = Çarşamba 17:00 New York: ABD'de Çarşamba henüz beklenmez (6 sa pay)
    night = datetime(2025, 12, 11, 1, 0, tzinfo=clock.BIST_TZ)
    assert health.lagging_sessions([("ABD", date(2025, 12, 9))], night) == 0
    # 08:00 İstanbul = Perşembe 00:00 New York: Çarşamba artık işlenmiş olmalı
    morning = datetime(2025, 12, 11, 8, 0, tzinfo=clock.BIST_TZ)
    assert health.lagging_sessions([("ABD", date(2025, 12, 9))], morning) == 1
    assert health.lagging_sessions([("ABD", date(2025, 12, 10))], morning) == 0


@pytest.fixture
def http_server():
    statuses = {"/ok": 200, "/sorun": 503}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(statuses.get(self.path, 404))
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_web_denetimi(http_server):
    assert health.web_problem(f"{http_server}/ok") is None
    assert health.web_problem(f"{http_server}/sorun") is None  # yanıt veriyor = ayakta
    with closing(socket.socket()) as sock:  # boş bir port bul (kimse dinlemiyor)
        sock.bind(("127.0.0.1", 0))
        free_port = sock.getsockname()[1]
    assert "yanıt vermiyor" in health.web_problem(f"http://127.0.0.1:{free_port}/", timeout=1)


def test_saglik_komutu(http_server, capsys):
    data_dir = get_settings().data_dir
    assert health.main(["zamanlayici"]) == 1
    assert "hiç çalışmamış" in capsys.readouterr().err
    health.beat(data_dir)
    assert health.main(["zamanlayici"]) == 0
    health.beat(data_dir, now=datetime.now(UTC) - timedelta(minutes=3))
    assert health.main(["zamanlayici", "--max-age", "60"]) == 1
    assert health.main(["web", "--url", f"{http_server}/ok"]) == 0


# --- yedekleme --------------------------------------------------------------------------


@contextmanager
def session(data_dir):
    """Veritabanı oturumu; sonunda bağlantılar kapanır (Windows'ta dosya kilitli kalmasın)."""
    factory = open_db(data_dir / "portfoy.sqlite")
    try:
        with factory() as db:
            yield db
    finally:
        factory.kw["bind"].dispose()


@pytest.fixture
def data_dir():
    data_dir = get_settings().data_dir
    with session(data_dir) as db:
        create_portfolio(db, "trend", "trend", 100_000, RiskConfig(), 0.0015, 0.001)
    save_instruments(data_dir, {"THYAO": {"sector": "Ulaştırma"}})
    return data_dir


def _names(data_dir):
    with session(data_dir) as db:
        return [p.name for p in list_portfolios(db)]


def test_yedek_al_ve_geri_yukle(data_dir):
    first = backup.create_backup(data_dir, now=datetime(2026, 12, 1, 18, 50))
    assert first.name == "borsa-20261201-185000.zip"
    with zipfile.ZipFile(first) as zf:
        assert sorted(zf.namelist()) == ["instruments.json", "portfoy.sqlite"]

    # yedekten sonra değişiklik: yeni portföy, sektör listesi silindi
    with session(data_dir) as db:
        create_portfolio(db, "donus", "donus", 50_000, RiskConfig(), 0.0015, 0.001)
    (data_dir / "instruments.json").unlink()
    assert _names(data_dir) == ["donus", "trend"]

    assert backup.restore_backup(first, data_dir) == ["instruments.json", "portfoy.sqlite"]
    assert _names(data_dir) == ["trend"]
    assert load_sectors(data_dir) == {"THYAO": "Ulaştırma"}
    # geri yüklemeden önceki durum da yedeklendi
    assert len(backup.list_backups(data_dir)) == 2


def test_eski_yedekler_silinir(data_dir):
    for day in range(1, 6):
        backup.create_backup(data_dir, keep=3, now=datetime(2026, 12, day, 19, 0))
    names = [p.name for p in backup.list_backups(data_dir)]
    assert names == [f"borsa-202612{day:02d}-190000.zip" for day in (5, 4, 3)]
    with pytest.raises(ValueError):
        backup.prune(data_dir, 0)


def test_ayni_saniyede_yedek_ezilmez(data_dir):
    moment = datetime(2026, 12, 1, 18, 50)
    first = backup.create_backup(data_dir, now=moment)
    second = backup.create_backup(data_dir, now=moment)
    assert first != second and first.exists() and second.name == "borsa-20261201-185000-1.zip"
    assert backup.list_backups(data_dir) == [second, first]  # en yenisi başta
    # geri yükleme öncesi alınan güvenlik yedeği, geri yüklenen dosyanın üzerine yazmaz
    content = first.read_bytes()
    backup.restore_backup(first, data_dir)
    assert first.read_bytes() == content


def test_yedek_calisirken_tutarli(data_dir):
    """Açık bir yazma işlemi sürerken alınan yedek, son onaylanmış durumu içerir."""
    db_file = data_dir / "portfoy.sqlite"
    with closing(sqlite3.connect(db_file)) as conn:
        conn.execute("BEGIN")
        conn.execute("UPDATE portfolios SET cash = 1")
        archive = backup.create_backup(data_dir)
        conn.rollback()
    restored = data_dir.parent / "geri"
    backup.restore_backup(archive, restored)
    with session(restored) as db:
        assert get_portfolio(db, "trend").cash == 100_000


def test_yedek_hatalari(tmp_path, data_dir):
    with pytest.raises(backup.BackupError, match="Yedeklenecek dosya yok"):
        backup.create_backup(tmp_path / "bos")

    foreign = tmp_path / "baska.zip"
    with zipfile.ZipFile(foreign, "w") as zf:
        zf.writestr("../../kotu.txt", "x")
    with pytest.raises(backup.BackupError, match="borsa yedeği değil"):
        backup.restore_backup(foreign, data_dir)

    broken = tmp_path / "bozuk.zip"
    with zipfile.ZipFile(broken, "w") as zf:
        zf.writestr("portfoy.sqlite", "SQLite olmayan içerik")
    with pytest.raises(backup.BackupError, match="okunamadı"):
        backup.restore_backup(broken, data_dir)

    (tmp_path / "zip-degil.zip").write_text("x", encoding="utf-8")
    with pytest.raises(backup.BackupError, match="açılamadı"):
        backup.restore_backup(tmp_path / "zip-degil.zip", data_dir)
    assert _names(data_dir) == ["trend"]  # hiçbiri mevcut veriye dokunmadı


def test_cli_yedek(data_dir):
    result = runner.invoke(app, ["backup", "list"])
    assert result.exit_code == 0 and "Yedek yok" in result.output

    result = runner.invoke(app, ["backup", "--keep", "2"])
    assert result.exit_code == 0, result.output
    assert "Yedek alındı" in result.output
    [archive] = backup.list_backups(data_dir)
    assert archive.name in runner.invoke(app, ["backup", "list"]).output

    result = runner.invoke(app, ["backup", "restore", archive.name], input="h\n")
    assert result.exit_code == 1  # onay verilmedi
    result = runner.invoke(app, ["backup", "restore", archive.name, "--yes"])
    assert result.exit_code == 0 and "portfoy.sqlite" in result.output
    assert runner.invoke(app, ["backup", "restore", "yok.zip", "-y"]).exit_code == 2


def test_cli_yedek_veri_yoksa():
    result = runner.invoke(app, ["backup"])
    assert result.exit_code == 1 and "Yedeklenecek dosya yok" in result.output
