import pytest

from borsa_asistani.trading.execution import (
    Costs,
    buy_price,
    can_trade,
    sell_price,
    shares_for,
    stop_reference,
)
from borsa_asistani.trading.planning import Signal, plan_orders
from borsa_asistani.trading.risk import RiskConfig, position_budget, stop_price


def sig(hold=True, score=1.0):
    return Signal(hold, score)


# --- risk ---------------------------------------------------------------------


def test_stop_seviyesi():
    risk = RiskConfig(stop_atr=2)
    assert stop_price(100, 5, risk) == 90
    assert stop_price(100, 5, RiskConfig()) is None  # stop kapalı
    assert stop_price(100, float("nan"), risk) is None
    assert stop_price(10, 6, risk) is None  # sıfırın altına düşen stop anlamsız


def test_risk_ayarlari_denetlenir():
    for kwargs in [{"max_positions": 0}, {"stop_atr": 0}, {"max_per_sector": 0}]:
        with pytest.raises(ValueError):
            RiskConfig(**kwargs)
    assert position_budget(100_000, RiskConfig(max_positions=4)) == 25_000


# --- planlama -------------------------------------------------------------------


def test_sinyali_kapanan_satilir_sinyali_olmayan_tutulur():
    plan = plan_orders(
        held=["A", "B", "C"],
        signals={"A": sig(False), "B": sig(True)},  # C için veri yok
        equity=1000,
        risk=RiskConfig(max_positions=3),
    )
    assert plan.sells == ["A"]
    assert plan.buys == []


def test_bos_yer_kadar_puan_sirasiyla_alir():
    signals = {"A": sig(score=1), "B": sig(score=3), "C": sig(score=2), "D": sig(False, 9)}
    plan = plan_orders([], signals, 1000, RiskConfig(max_positions=2))
    assert [b.symbol for b in plan.buys] == ["B", "C"]
    assert plan.buys[0].budget == 500


def test_satilacak_yer_acar():
    signals = {"A": sig(False), "B": sig(score=5)}
    plan = plan_orders(["A"], signals, 1000, RiskConfig(max_positions=1))
    assert plan.sells == ["A"]
    assert [b.symbol for b in plan.buys] == ["B"]


def test_sektor_siniri_ve_bekleme():
    signals = {s: sig(score=10 - i) for i, s in enumerate(["A", "B", "C", "D", "E"])}
    sectors = {"A": "Banka", "B": "Banka", "C": "Banka", "D": "Enerji"}
    plan = plan_orders(
        held=["X"],
        signals={**signals, "X": sig()},
        equity=1000,
        risk=RiskConfig(max_positions=10, max_per_sector=2),
        sectors={**sectors, "X": "Banka"},
        blocked={"D"},
    )
    # X zaten Banka; en fazla 2 -> yalnızca A. D beklemede. E'nin sektörü bilinmiyor.
    assert [b.symbol for b in plan.buys] == ["A", "E"]


def test_gecersiz_puan_atlanir():
    plan = plan_orders([], {"A": sig(score=float("nan")), "B": sig()}, 1000, RiskConfig())
    assert [b.symbol for b in plan.buys] == ["B"]


# --- gerçekleşme --------------------------------------------------------------


def test_islem_yapilabilirlik():
    assert can_trade(10, 11, 9)
    assert not can_trade(10, 10, 10)  # kilitli
    assert not can_trade(float("nan"), 11, 9)


def test_fiyatlar_ve_lot():
    costs = Costs(commission_rate=0.001, slippage=0.01, use_ticks=True)
    assert buy_price(10.0, costs) == 10.10
    assert sell_price(10.0, costs) == 9.90
    assert buy_price(10.004, Costs(slippage=0, use_ticks=True)) == 10.01  # adıma yukarı
    assert buy_price(10.004, Costs(slippage=0, use_ticks=False)) == pytest.approx(10.004)
    assert shares_for(1000, 500, 10, Costs(commission_rate=0)) == 50  # nakit sınırlar


@pytest.mark.parametrize(
    ("open_", "low", "entered_today", "expected"),
    [
        (100, 95, False, None),  # stopa değmedi
        (100, 85, False, 90),  # gün içinde değdi -> stoptan
        (80, 75, False, 80),  # stopun altında açıldı -> açılıştan
        (80, 75, True, 90),  # bugün alındıysa açılış alış fiyatıdır -> stoptan
    ],
)
def test_stop_tetiklenmesi(open_, low, entered_today, expected):
    assert stop_reference(open_, low, 90, entered_today) == expected
