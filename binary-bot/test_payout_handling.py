import paper


class FakeMT5:
    def __init__(self, candles):
        self._candles = candles

    def candles(self, _sym, n=12, timeframe="1m"):
        return list(self._candles)


def test_settle_due_uses_trade_payout(monkeypatch):
    recs = []
    monkeypatch.setattr(paper, "append_trade", lambda t: recs.append(t))
    # Make sure payout_for is NOT used when the trade already carries payout.
    monkeypatch.setattr(paper, "payout_for", lambda _s: 0.10)
    monkeypatch.setattr(paper, "hurdle_for", lambda _s: 0.99)

    m = FakeMT5([{"close_time": 1, "close": 2.0}])
    t = {
        "symbol": "EURUSD",
        "timeframe": "1m",
        "expiry_at": 0,
        "direction": "CALL",
        "decision_price": 1.0,
        "entry_price": 1.0,
        "payout": 0.90,
        "key": "EURUSD/1m/5",
        "tier": "major",
        "decided_at": 0,
    }
    still = paper.settle_due(m, [t])
    assert still == []
    assert len(recs) == 1
    assert recs[0]["result"] == "WIN"
    assert recs[0]["payout"] == 0.90
    assert recs[0]["pnl"] == paper.STAKE * 0.90


def test_stats_breakeven_uses_avg_payout():
    trades = [
        {"result": "WIN", "pnl": 9.0, "payout": 0.9},
        {"result": "LOSS", "pnl": -10.0, "payout": 0.8},
    ]
    s = paper.stats(trades)
    assert s is not None
    assert abs(s["avg_payout"] - 0.85) < 1e-9
    assert abs(s["breakeven_needed"] - (1 / (1 + 0.85))) < 1e-9

