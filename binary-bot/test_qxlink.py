"""Regression tests for the Quotex -> paper-record join.

    python test_qxlink.py

Everything here uses temporary files and a stubbed socket. Nothing touches
state/, nothing opens a browser, nothing sends an order.

The cases worth keeping are the ones that were actually wrong at some point:

  * one signal must not supply the RSI for two consecutive bars on the same
    asset. Matching each trade to its nearest signal allowed exactly that,
    which would have fabricated the one value this join exists to carry.
  * an order the broker rejected must still leave a signal line. A
    rejection that left no trace cost a day of debugging once already.

Note the units trap these tests were themselves caught by: the broker
stamps openTimestamp in SECONDS, our signal log writes ts in MILLISECONDS.
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "quotex-bot"))

import qxlink                                      # noqa: E402

FAILED = []
T = 1790000000          # trade open time, SECONDS
M = T * 1000            # signal time, MILLISECONDS


def check(name, got, want):
    good = got == want
    print(f"  {'PASS' if good else 'FAIL'}  {name}")
    if not good:
        print(f"        want {want}")
        print(f"        got  {got}")
        FAILED.append(name)


def ctrue(name, cond):
    check(name, bool(cond), True)


# --------------------------------------------------------------- join ----

def _close(tid, asset, cmd, open_s):
    return {"event": "close", "id": tid, "asset": asset, "command": cmd,
            "openTimestamp": open_s, "closeTimestamp": open_s + 60,
            "amount": 5, "profit": 1.0, "percentProfit": 84,
            "openPrice": 1.0, "closePrice": 1.1, "isDemo": 1}


def _sig(asset, direction, ts_ms, rsi):
    return {"ts": ts_ms, "asset": asset, "direction": direction,
            "rsi": rsi, "sent_ok": True}


def join_tests():
    print("\njoin: broker close -> logged signal")
    tmp = tempfile.mkdtemp()
    trades = os.path.join(tmp, "t.jsonl")
    sigs = os.path.join(tmp, "s.jsonl")
    keep = (qxlink.TRADES, qxlink.SIGNALS)
    qxlink.TRADES, qxlink.SIGNALS = trades, sigs

    def run(closes, signals):
        with open(trades, "w", encoding="utf-8") as fh:
            for c in closes:
                fh.write(json.dumps(c) + "\n")
        with open(sigs, "w", encoding="utf-8") as fh:
            for s in signals:
                fh.write(json.dumps(s) + "\n")
        return [(r["symbol"], r["direction"], r["rsi"])
                for r in qxlink.quotex_trades()]

    check("one signal cannot serve two bars",
          run([_close("a", "EURUSD", 0, T), _close("b", "EURUSD", 0, T + 60)],
              [_sig("EURUSD", "call", M, 30.0)]),
          [("EURUSD", "CALL", 30.0), ("EURUSD", "CALL", None)])

    check("two signals pair one-to-one",
          run([_close("a", "EURUSD", 0, T), _close("b", "EURUSD", 0, T + 60)],
              [_sig("EURUSD", "call", M, 30.0),
               _sig("EURUSD", "call", M + 60000, 40.0)]),
          [("EURUSD", "CALL", 30.0), ("EURUSD", "CALL", 40.0)])

    check("contested signal goes to the nearer trade",
          run([_close("a", "EURUSD", 0, T), _close("b", "EURUSD", 0, T + 20)],
              [_sig("EURUSD", "call", M + 18000, 55.0)]),
          [("EURUSD", "CALL", None), ("EURUSD", "CALL", 55.0)])

    check("opposite directions do not cross",
          run([_close("a", "EURUSD", 0, T), _close("b", "EURUSD", 1, T + 5)],
              [_sig("EURUSD", "put", M + 5000, 70.0)]),
          [("EURUSD", "CALL", None), ("EURUSD", "PUT", 70.0)])

    check("29s joins, 31s does not",
          run([_close("a", "EURUSD", 0, T), _close("b", "GBPUSD", 0, T)],
              [_sig("EURUSD", "call", M - 29000, 33.0),
               _sig("GBPUSD", "call", M - 31000, 44.0)]),
          [("EURUSD", "CALL", 33.0), ("GBPUSD", "CALL", None)])

    os.remove(sigs)
    check("missing signals file leaves rsi None",
          [(r["symbol"], r["rsi"]) for r in qxlink.quotex_trades()],
          [("EURUSD", None), ("GBPUSD", None)])

    # the broker replays its closed-deals history on every drain, so the
    # same order arrives many times. Without dedupe the record showed 23
    # trades and roughly six times the true P&L.
    dup = _close("a", "EURUSD", 0, T)
    with open(trades, "w", encoding="utf-8") as fh:
        for _ in range(7):
            fh.write(json.dumps(dup) + "\n")
    check("duplicate close ids collapse to one trade",
          len(qxlink.quotex_trades()), 1)

    # a refund is neither a win nor a loss and must not score as either
    with open(trades, "w", encoding="utf-8") as fh:
        ref = _close("r", "EURUSD", 0, T)
        ref["profit"] = 0.0
        fh.write(json.dumps(ref) + "\n")
    check("refund rows are dropped", qxlink.quotex_trades(), [])

    qxlink.TRADES, qxlink.SIGNALS = keep
    shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------ sidecar ----

def signal_tests():
    print("\nsidecar: order() writes the trigger")
    try:
        import qx_live
    except ImportError as exc:
        print(f"  SKIP  qx_live not importable ({exc})")
        return

    tmp = tempfile.mkdtemp()
    keep = qx_live.SIGLOG
    qx_live.SIGLOG = os.path.join(tmp, "s.jsonl")

    class Fake(qx_live.Quotex):
        """No socket, no browser, no order ever leaves the machine."""

        def __init__(self, demo=True, ok=True):
            self._demo, self._ok = demo, ok
            self.sent = []

        def is_demo(self):
            return (self._demo, "demo" if self._demo else "REAL")

        def send(self, cmd, payload):
            self.sent.append((cmd, payload))
            return {"ok": self._ok}

    def lines():
        if not os.path.exists(qx_live.SIGLOG):
            return []
        with open(qx_live.SIGLOG, encoding="utf-8") as fh:
            return [json.loads(ln) for ln in fh if ln.strip()]

    q = Fake()
    q.order("EURUSD", "call", rsi=28.4)
    rows = lines()
    check("writes one signal line", len(rows), 1)
    check("records asset, direction and rsi",
          (rows[0]["asset"], rows[0]["direction"], rows[0]["rsi"]),
          ("EURUSD", "call", 28.4))
    ctrue("marks sent_ok True", rows[0]["sent_ok"] is True)
    check("requestId matches the order actually sent",
          rows[0]["requestId"], q.sent[0][1]["requestId"])
    ctrue("ts is epoch milliseconds", rows[0]["ts"] > 1_700_000_000_000)

    Fake(ok=False).order("GBPUSD", "put", rsi=71.2)
    rows = lines()
    ctrue("a rejected order is still logged",
          len(rows) == 2 and rows[1]["sent_ok"] is False)

    q.order("USDJPY", "call")
    ctrue("missing rsi stays None, never invented", lines()[2]["rsi"] is None)

    before = len(lines())
    try:
        Fake(demo=False).order("EURUSD", "call", rsi=1)
        check("a real account is refused", "no exception", "RuntimeError")
    except RuntimeError:
        check("a real account is refused", "RuntimeError", "RuntimeError")
    check("the refusal writes no signal", len(lines()), before)

    qx_live.SIGLOG = keep
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    join_tests()
    signal_tests()
    print()
    if FAILED:
        print(f"{len(FAILED)} FAILED: " + ", ".join(FAILED))
        sys.exit(1)
    print("all pass")


def test_qxlink_join_and_sidecar():
    global FAILED
    FAILED[:] = []
    join_tests()
    signal_tests()
    assert not FAILED
