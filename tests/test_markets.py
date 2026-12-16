import pytest

from borsa_asistani.core import clock
from borsa_asistani.core.config import Settings
from borsa_asistani.core.markets import STOCK_MARKETS, Market, parse_market, spec


@pytest.mark.parametrize(
    ("text", "expected"),
    [("BIST", Market.BIST), ("bist", Market.BIST), ("ABD", Market.US), ("us", Market.US)],
)
def test_piyasa_adi_okunur(text, expected):
    assert parse_market(text) is expected


def test_bilinmeyen_piyasa():
    with pytest.raises(ValueError, match="Bilinmeyen piyasa"):
        parse_market("LSE")


def test_piyasa_ozellikleri():
    assert STOCK_MARKETS == (Market.BIST, Market.US)
    assert spec(Market.BIST).currency == "TL"
    assert spec("ABD").currency == "USD"
    assert spec(Market.US).calendar is clock.NYSE
    with pytest.raises(ValueError):
        spec(Market.INDEX)


def test_piyasa_ayarlari(monkeypatch):
    monkeypatch.setenv("BORSA_US_INITIAL_CASH", "2500")
    settings = Settings()
    bist = settings.market_config(Market.BIST)
    us = settings.market_config(Market.US)
    assert (bist.universe, bist.benchmark, bist.run_at) == ("XU100", "XU100", "18:45")
    assert (us.universe, us.benchmark, us.run_at) == ("SP500", "SPY", "17:30")
    assert us.initial_cash == 2500.0
    assert us.commission_rate < bist.commission_rate


def test_gecersiz_saat_reddedilir(monkeypatch):
    from pydantic import ValidationError

    monkeypatch.setenv("BORSA_US_RUN_AT", "25:00")
    with pytest.raises(ValidationError):
        Settings()
