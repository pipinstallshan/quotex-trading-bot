"""Does support / resistance change whether an RSI fade wins?

The bot buys a CALL when RSI < 30 (price has been falling) and a PUT when
RSI > 70. A support zone underneath a falling price should help that CALL
-- a zone that holds is the bounce being bet on. The danger is the
opposite case: RSI is oversold BECAUSE price just broke through support,
sellers are in control, and the fade is fighting momentum.

So each trade is placed relative to the nearest prior zone:

    zone   lowest low (CALL) / highest high (PUT) of the LOOKBACK one-minute
           bars before the move, excluding the last SKIP bars, which are the
           move itself -- a zone has to predate the thing it is judging
    d      (signal close - support) / ATR14 for a CALL
           (resistance - signal close) / ATR14 for a PUT
           > 0  zone not reached yet
           ~ 0  sitting on the zone
           < 0  broke through it

The definition is fixed before looking at results. Zones drawn by eye can
be found everywhere after the fact; this one is mechanical.

Alignment is checked, not assumed: for every trade, the close of the bar
the signal fired on must equal the stored decision_price. Anything that
does not match is excluded and counted.

Scored on ideal_result (candle close to candle close), the only outcome
comparable across all three fill models in the history.

    python sr_test.py               lookback 60
    python sr_test.py --lookback 240
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "trading-bot"))

import MetaTrader5 as mt5                                   # noqa: E402
from broker_mt5 import MT5Mirror                             # noqa: E402

from alldata import load_all                                 # noqa: E402

LOOKBACK = 60
SKIP = 5
ATR_N = 14
HURDLE_90 = 1.0 / 1.90
# correlated pairs: effective sample ~498 of 778 nominal, measured earlier
EFF = math.sqrt(498.0 / 778.0)

BUCKETS = [(-99, -1.0, "broke >1 ATR"),
           (-1.0, -0.25, "broke a little"),
           (-0.25, 0.25, "ON the zone"),
           (0.25, 1.0, "near, above it"),
           (1.0, 99, "far from zone")]


def bars_for(m, sym, count=60000):
    real = m.resolve(sym)
    if not real:
        return None
    r = mt5.copy_rates_from_pos(real, mt5.TIMEFRAME_M1, 0, count)
    if r is None or not len(r):
        return None
    idx = {int(x["time"]) * 1000: i for i, x in enumerate(r)}
    return r, idx


def atr(r, i, n=ATR_N):
    if i < n + 1:
        return None
    tr = []
    for k in range(i - n + 1, i + 1):
        h, l, pc = float(r[k]["high"]), float(r[k]["low"]), \
            float(r[k - 1]["close"])
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(tr) / n
    return a if a > 0 else None


def label(d):
    for lo, hi, name in BUCKETS:
        if lo <= d < hi:
            return name
    return None


def acc(rows):
    n = len(rows)
    if not n:
        return None
    w = sum(1 for r in rows if r["win"])
    return n, w / n


def zline(a, b):
    """z for the difference in win rate between two groups, deflated."""
    if not a or not b:
        return None
    (na, pa), (nb, pb) = a, b
    se = math.sqrt(0.25 / na + 0.25 / nb)
    return (pa - pb) / se * EFF


def main():
    lookback = LOOKBACK
    if "--lookback" in sys.argv:
        lookback = int(sys.argv[sys.argv.index("--lookback") + 1])

    trades, _ex = load_all()
    m = MT5Mirror()
    if not m.connect():
        print("MetaTrader not connected")
        return

    cache, rows = {}, []
    excl = {"no rsi/result": 0, "no history": 0, "bar not found": 0,
            "price mismatch": 0, "too early in history": 0}
    for t in trades:
        if t.get("_ideal") is None or t.get("direction") not in ("CALL",
                                                                 "PUT"):
            excl["no rsi/result"] += 1
            continue
        if t.get("timeframe", "1m") != "1m":
            excl["no rsi/result"] += 1
            continue
        sym = t.get("symbol")
        if sym not in cache:
            cache[sym] = bars_for(m, sym)
        got = cache[sym]
        if not got:
            excl["no history"] += 1
            continue
        r, idx = got
        open_ms = int(t.get("decided_at") or 0) - 60_000
        i = idx.get(open_ms)
        if i is None:
            excl["bar not found"] += 1
            continue
        close = float(r[i]["close"])
        dp = float(t.get("decision_price") or 0)
        tol = max(abs(close) * 2e-6, 1e-9)
        if abs(close - dp) > tol:
            excl["price mismatch"] += 1
            continue
        lo_i = i - lookback
        hi_i = i - SKIP
        if lo_i < ATR_N + 2 or hi_i <= lo_i:
            excl["too early in history"] += 1
            continue
        a = atr(r, i)
        if not a:
            excl["too early in history"] += 1
            continue
        win = r[lo_i:hi_i]
        if t["direction"] == "CALL":
            zone = float(min(win["low"]))
            d = (close - zone) / a
        else:
            zone = float(max(win["high"]))
            d = (zone - close) / a
        rows.append({"t": t.get("decided_at") or 0, "d": d,
                     "win": bool(t["_ideal"]), "b": label(d),
                     "sym": sym, "dir": t["direction"]})

    rows.sort(key=lambda x: x["t"])
    used = len(rows)
    print(f"lookback {lookback} bars, zone excludes the last {SKIP}, "
          f"distance in ATR({ATR_N})")
    print(f"{used} trades aligned and scored; excluded: " +
          ", ".join(f"{k} {v}" for k, v in excl.items() if v))
    print(f"hurdle at a 90% payout: {HURDLE_90:.2%}")

    cut = int(used * 0.65)
    halves = {"all": rows, "train": rows[:cut], "test": rows[cut:]}

    print(f"\n  {'where the signal fired':22s} {'n':>6s} {'acc':>8s} "
          f"{'train':>8s} {'test':>8s}")
    for _lo, _hi, name in BUCKETS:
        a_ = acc([x for x in halves["all"] if x["b"] == name])
        tr = acc([x for x in halves["train"] if x["b"] == name])
        te = acc([x for x in halves["test"] if x["b"] == name])
        if not a_:
            print(f"  {name:22s} {'-':>6s}")
            continue
        f = lambda v: f"{v[1]*100:7.2f}%" if v else "      -"
        print(f"  {name:22s} {a_[0]:6d} {a_[1]*100:7.2f}% {f(tr)} {f(te)}")

    on = [x for x in rows if x["b"] == "ON the zone"]
    broke = [x for x in rows if x["d"] < -0.25]
    held = [x for x in rows if x["d"] >= -0.25]
    print("\nTHE QUESTION: does breaking through the zone hurt?")
    for nm, part in (("whole record", rows), ("train", halves["train"]),
                     ("test", halves["test"])):
        hb = acc([x for x in part if x["d"] >= -0.25])
        bb = acc([x for x in part if x["d"] < -0.25])
        z = zline(hb, bb)
        if hb and bb:
            print(f"  {nm:13s} zone held {hb[1]*100:6.2f}% (n={hb[0]:4d})  "
                  f"broke {bb[1]*100:6.2f}% (n={bb[0]:4d})  "
                  f"gap {100*(hb[1]-bb[1]):+5.2f}pt  z={z:+.2f}")

    print("\n  ON the zone vs everything else:")
    oz = acc(on)
    rest = acc([x for x in rows if x["b"] != "ON the zone"])
    if oz and rest:
        print(f"    on zone {oz[1]*100:.2f}% (n={oz[0]})  "
              f"rest {rest[1]*100:.2f}% (n={rest[0]})  "
              f"z={zline(oz, rest):+.2f}")

    xs = [x["d"] for x in rows]
    ys = [1.0 if x["win"] else 0.0 for x in rows]
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    rr = cov / math.sqrt(vx * vy) if vx and vy else 0.0
    print(f"\n  trend across all distances: r = {rr:+.4f}, "
          f"z = {rr * math.sqrt(n - 1) * EFF:+.2f}")
    print(f"\n  best-of-{len(BUCKETS)} chance threshold: "
          f"z > {math.sqrt(2 * math.log(len(BUCKETS))):.2f}; a single "
          f"pre-chosen comparison needs z > 1.96")


if __name__ == "__main__":
    main()
