"""Sağlık kontrolü.

Günlük döngüyü çalıştıran süreç (`borsa bot` veya `borsa scheduler`) her dakika
`<veri>/durum/zamanlayici` dosyasına o anki zamanı yazar ("kalp atışı"). Dosya
eskimişse süreç durmuş ya da takılmış demektir.

Docker sağlık kontrolü için doğrudan çalıştırılır:

    python -m borsa_asistani.ops.health zamanlayici      # kalp atışı taze mi?
    python -m borsa_asistani.ops.health web              # web paneli yanıt veriyor mu?
"""

import argparse
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

STATE_DIR = "durum"
SCHEDULER = "zamanlayici"
#: Kalp atışı aralığı ve bundan eski atışın "sorun" sayıldığı süre
BEAT_INTERVAL = timedelta(minutes=1)
MAX_BEAT_AGE = timedelta(minutes=5)
#: Günlük döngü akşam çalışır; kapanıştan bu kadar sonra hâlâ işlenmemiş gün varsa sorun
LAG_GRACE = timedelta(hours=6)
WEB_URL = "http://127.0.0.1:8000/saglik"


def heartbeat_file(data_dir: Path, name: str = SCHEDULER) -> Path:
    return Path(data_dir) / STATE_DIR / name


def beat(data_dir: Path, name: str = SCHEDULER, now: datetime | None = None) -> None:
    """Kalp atışını yazar (yarım kalmış dosya okunmasın diye önce geçici dosyaya)."""
    file = heartbeat_file(data_dir, name)
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".tmp")
    tmp.write_text((now or datetime.now(UTC)).isoformat(), encoding="utf-8")
    os.replace(tmp, file)


def last_beat(data_dir: Path, name: str = SCHEDULER) -> datetime | None:
    try:
        return datetime.fromisoformat(heartbeat_file(data_dir, name).read_text("utf-8").strip())
    except (FileNotFoundError, ValueError):
        return None


def _minutes(delta: timedelta) -> str:
    return f"{int(delta.total_seconds() // 60)} dakikadır"


def heartbeat_problem(
    data_dir: Path,
    *,
    required: bool = True,
    max_age: timedelta = MAX_BEAT_AGE,
    now: datetime | None = None,
) -> str | None:
    """Kalp atışında sorun varsa açıklaması, yoksa None.

    `required=False` ise hiç atış olmaması sorun sayılmaz (zamanlayıcı kurulmamış olabilir).
    """
    last = last_beat(data_dir)
    if last is None:
        return "zamanlayıcı hiç çalışmamış (kalp atışı yok)" if required else None
    age = (now or datetime.now(UTC)) - last
    if age > max_age:
        return f"zamanlayıcı {_minutes(age)} sinyal vermiyor"
    return None


def lagging_sessions(
    last_sessions: Iterable[tuple[str, date | None]], now: datetime | None = None
) -> int:
    """Kendi piyasasının son kesinleşmiş gününü (pay süresiyle) işlememiş portföy sayısı.

    `last_sessions`: (piyasa, son işlenen gün) çiftleri.
    """
    # tatil takvimleri; Docker sağlık komutunda gerekmez, burada yüklenir
    from borsa_asistani.core.markets import spec

    moment = datetime.now(UTC) if now is None else now
    expected: dict[str, date] = {}
    lagging = 0
    for market, day in last_sessions:
        if day is None:
            continue
        if market not in expected:
            calendar = spec(market or "BIST").calendar
            expected[market] = calendar.last_completed_session(moment - LAG_GRACE)
        lagging += day < expected[market]
    return lagging


def web_problem(url: str = WEB_URL, timeout: float = 5.0) -> str | None:
    """Web sunucusu herhangi bir HTTP yanıtı veriyorsa çalışıyordur (503 de olsa)."""
    try:
        urllib.request.urlopen(url, timeout=timeout).close()
    except urllib.error.HTTPError:
        return None
    except (urllib.error.URLError, OSError) as exc:
        return f"web paneli yanıt vermiyor: {exc}"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m borsa_asistani.ops.health", description="Docker sağlık kontrolü."
    )
    targets = parser.add_subparsers(dest="target", required=True)
    scheduler = targets.add_parser("zamanlayici", help="kalp atışı taze mi?")
    scheduler.add_argument(
        "--max-age",
        type=int,
        default=int(MAX_BEAT_AGE.total_seconds()),
        help="en eski kabul edilen atış (sn)",
    )
    web = targets.add_parser("web", help="web paneli yanıt veriyor mu?")
    web.add_argument("--url", default=WEB_URL)
    args = parser.parse_args(argv)

    if args.target == "zamanlayici":
        from borsa_asistani.core.config import Settings

        problem = heartbeat_problem(Settings().data_dir, max_age=timedelta(seconds=args.max_age))
    else:
        problem = web_problem(args.url)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
