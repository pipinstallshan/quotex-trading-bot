from risk import RiskLimits, RiskState, check_can_place
import time


def test_max_open_trades_blocks():
    rs = RiskState(day="2099-01-01")
    ok, why = check_can_place(state=rs,
                              limits=RiskLimits(max_open_trades=3),
                              balance=100.0,
                              open_trades=3)
    assert not ok
    assert "max open trades" in why


def test_min_balance_blocks_when_unknown():
    rs = RiskState(day="2099-01-01")
    ok, why = check_can_place(state=rs,
                              limits=RiskLimits(min_balance=50.0),
                              balance=None,
                              open_trades=0)
    assert not ok
    assert "balance unknown" in why


def test_daily_loss_limit_blocks():
    day = time.strftime("%Y-%m-%d", time.gmtime())
    rs = RiskState(day=day, daily_realised=-10.0)
    ok, why = check_can_place(state=rs,
                              limits=RiskLimits(daily_loss_limit=10.0),
                              balance=100.0,
                              open_trades=0)
    assert not ok
    assert "daily loss limit" in why


def test_consecutive_loss_stop_blocks():
    day = time.strftime("%Y-%m-%d", time.gmtime())
    rs = RiskState(day=day, consecutive_losses=5)
    ok, why = check_can_place(state=rs,
                              limits=RiskLimits(max_consecutive_losses=5),
                              balance=100.0,
                              open_trades=0)
    assert not ok
    assert "consecutive-loss" in why


def test_streak_updates_from_closes():
    rs = RiskState(day="2099-01-01")
    rs.on_close(-1.0, close_ts_s=9999999999)
    rs.on_close(-1.0, close_ts_s=9999999999)
    assert rs.consecutive_losses == 2
    rs.on_close(+1.0, close_ts_s=9999999999)
    assert rs.consecutive_losses == 0

