"""Three proposed rules, tested on the current setup before any is built.

  1. 15-MINUTE TREND. This strategy is a fade, so "don't trade against the
     trend" means: buy dips only in a 15m uptrend, sell rallies only in a
     15m downtrend. For a fade the against-trend trades could just as well
     be the winners, which is why it is measured rather than assumed.
       primary:    15m EMA(20) rising or falling over its last 3 bars
       robustness: 15m close above or below 15m EMA(50)

  2. FAIR VALUE GAP. 3-candle gap on 5-minute bars, formed in the last hour
     and not fully filled since. A CALL firing inside a bullish gap, or a
     PUT inside a bearish gap, counts as supported by it.

  3. DAILY LIMITS. Stop taking trades for the UTC day once realised P&L
     reaches +TP or -SL stakes. Realised means settled BEFORE the new
     signal -- a trade still open cannot be counted, which is what a live
     bot would face.

Higher-timeframe bars are built from the same 1-minute bars used for
settlement, so there is one clock. Only bars CLOSED at or before the signal
are used -- no look-ahead. Every trade is aligned by matching its bar close
to the stored decision_price; mismatches are excluded and counted.

Scored on ideal_result at a 90% payout, the current Quotex terms.

    python rules_test.py
"""
import collections
import datetime
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "trading-bot"))

from broker_mt5 import MT5Mirror                              # noqa: E402

import signals                                                # noqa: E402
import sr_test as S                                           # noqa: E402
from alldata import load_all                                  # noqa: E402

PAY = 0.90
HURDLE = 1.0 / (1.0 + PAY)
EFF = math.sqrt(498.0 / 778.0)        # correlation deflation, measured earlier


def resample(r, secs):
    """1m numpy rates -> list of (bucket_start_s, o, h, l, c), in order."""
    out, cur = [], None
    for x in r:
        t = int(x["time"])
        b = t - t % secs
        if cur is None or cur[0] != b:
            if cur:
                out.append(tuple(cur))
            cur = [b, float(x["open"]), float(x["high"]), float(x["low"]),
                   float(x["close"])]
        else:
            cur[2] = max(cur[2], float(x["high"]))
            cur[3] = min(cur[3], float(x["low"]))
            cur[4] = float(x["close"])
    if cur:
        out.append(tuple(cur))
    return out


def ema(vals, n):
    k = 2.0 / (n + 1)
    out, e = [], None
    for v in vals:
        e = v if e is None else e + k * (v - e)
        out.append(e)
    return out


def last_closed(bars, secs, at_s):
    """Index of the last bar whose close time <= at_s (binary search)."""
    lo, hi = 0, len(bars) - 1
    ans = None
    while lo <= hi:
        mid = (lo + hi) // 2
        if bars[mid][0] + secs <= at_s:
            ans, lo = mid, mid + 1
        else:
            hi = mid - 1
    return ans


def fvg_support(b5, j, direction, close, look=12):
    """Is close inside an unfilled 5m gap that favours this direction?"""
    for k in range(max(2, j - look + 1), j + 1):
        h2, l2 = b5[k - 2][2], b5[k - 2][3]
        hk, lk = b5[k][2], b5[k][3]
        if direction == "CALL" and lk > h2:            # bullish gap
            lo_z, hi_z = h2, lk
            if any(b5[m][3] < lo_z for m in range(k + 1, j + 1)):
                continue                               # filled through
            if lo_z <= close <= hi_z:
                return True
        if direction == "PUT" and hk < l2:             # bearish gap
            lo_z, hi_z = hk, l2
            if any(b5[m][2] > hi_z for m in range(k + 1, j + 1)):
                continue
            if lo_z <= close <= hi_z:
                return True
    return False


def acc(rs):
    n = len(rs)
    return (n, sum(1 for x in rs if x["win"]) / n) if n else (0, 0.0)


def zdiff(a, b):
    (na, pa), (nb, pb) = a, b
    if not na or not nb:
        return 0.0
    return (pa - pb) / math.sqrt(0.25 / na + 0.25 / nb) * EFF


def split_table(rows, title, key, labels):
    cut = int(len(rows) * 0.65)
    print(f"\n{title}")
    print(f"  {'':22s} {'n':>6s} {'win%':>8s} {'1st 65%':>9s} {'last 35%':>9s}")
    for lab in labels:
        a = acc([x for x in rows if key(x) == lab])
        t = acc([x for x in rows[:cut] if key(x) == lab])
        e = acc([x for x in rows[cut:] if key(x) == lab])
        if a[0]:
            print(f"  {lab:22s} {a[0]:6d} {a[1]*100:7.2f}% "
                  f"{t[1]*100:8.2f}% {e[1]*100:8.2f}%")
    if len(labels) >= 2:
        z = zdiff(acc([x for x in rows if key(x) == labels[0]]),
                  acc([x for x in rows if key(x) == labels[1]]))
        print(f"  {labels[0]} vs {labels[1]}: z = {z:+.2f}")


def daily_sim(rows, tp, sl):
    """Apply a daily take-profit / stop-loss in stake units."""
    days = collections.defaultdict(list)
    for x in rows:
        days[x["day"]].append(x)
    tot, taken, per_day = 0.0, 0, {}
    for d, rs in days.items():
        rs.sort(key=lambda x: x["t"])
        settled = []           # (settle_ms, pnl)
        day_pnl_final = 0.0
        stopped = False
        for x in rs:
            realised = sum(p for s, p in settled if s <= x["t"])
            if (tp is not None and realised >= tp) or \
               (sl is not None and realised <= -sl):
                stopped = True
            if stopped:
                continue
            pnl = PAY if x["win"] else -1.0
            settled.append((x["exp"], pnl))
            day_pnl_final += pnl
            taken += 1
        per_day[d] = day_pnl_final
        tot += day_pnl_final
    vals = list(per_day.values())
    return {"total": tot, "taken": taken, "days": len(vals),
            "worst": min(vals) if vals else 0.0,
            "best": max(vals) if vals else 0.0,
            "green": sum(1 for v in vals if v > 0)}


def main():
    cur = {w["symbol"] for w in signals.WATCHLIST}
    trades, _ = load_all()
    m = MT5Mirror()
    if not m.connect():
        print("MetaTrader not connected")
        return

    cache, rows = {}, []
    excl = collections.Counter()
    for t in trades:
        if t.get("_ideal") is None or t.get("direction") not in ("CALL",
                                                                 "PUT"):
            continue
        if t.get("timeframe", "1m") != "1m" or t.get("symbol") not in cur:
            continue
        dec = int(t.get("decided_at") or 0)
        h = datetime.datetime.utcfromtimestamp(dec / 1000).hour
        if not 12 <= h < 21:
            continue
        sym = t["symbol"]
        if sym not in cache:
            got = S.bars_for(m, sym)
            if got:
                r, idx = got
                cache[sym] = (r, idx, resample(r, 900), resample(r, 300))
            else:
                cache[sym] = None
        if not cache[sym]:
            excl["no history"] += 1
            continue
        r, idx, b15, b5 = cache[sym]
        i = idx.get(dec - 60_000)
        if i is None:
            excl["bar not found"] += 1
            continue
        close = float(r[i]["close"])
        if abs(close - float(t.get("decision_price") or 0)) > \
                max(abs(close) * 2e-6, 1e-9):
            excl["price mismatch"] += 1
            continue
        at_s = dec // 1000
        j15 = last_closed(b15, 900, at_s)
        j5 = last_closed(b5, 300, at_s)
        if j15 is None or j15 < 60 or j5 is None or j5 < 14:
            excl["too early"] += 1
            continue
        closes15 = [b[4] for b in b15[j15 - 59:j15 + 1]]
        e20, e50 = ema(closes15, 20), ema(closes15, 50)
        slope = e20[-1] - e20[-4]
        trend = "up" if slope > 0 else ("down" if slope < 0 else "flat")
        side50 = "up" if closes15[-1] > e50[-1] else "down"
        d = t["direction"]
        with_t = (d == "CALL" and trend == "up") or \
                 (d == "PUT" and trend == "down")
        with_50 = (d == "CALL" and side50 == "up") or \
                  (d == "PUT" and side50 == "down")
        rows.append({
            "t": dec, "exp": dec + int(t.get("expiry_bars") or 5) * 60_000,
            "day": datetime.datetime.utcfromtimestamp(dec / 1000).date(),
            "win": bool(t["_ideal"]),
            "trend": "WITH 15m trend" if with_t else "AGAINST 15m trend",
            "t50": "WITH (EMA50)" if with_50 else "AGAINST (EMA50)",
            "fvg": "inside a FVG" if fvg_support(b5, j5, d, close)
                   else "no FVG"})
    rows.sort(key=lambda x: x["t"])

    a = acc(rows)
    print(f"current setup: 22 pairs, 12-21 UTC, 90% payout "
          f"(need {HURDLE:.2%})")
    print(f"{a[0]} trades, {a[1]*100:.2f}% overall; excluded: "
          f"{dict(excl) or 'none'}")

    split_table(rows, "1. 15-MINUTE TREND (EMA20 slope) -- primary",
                lambda x: x["trend"], ["WITH 15m trend", "AGAINST 15m trend"])
    split_table(rows, "   robustness: price vs 15m EMA50",
                lambda x: x["t50"], ["WITH (EMA50)", "AGAINST (EMA50)"])
    split_table(rows, "2. FAIR VALUE GAP (5m, last hour, unfilled)",
                lambda x: x["fvg"], ["inside a FVG", "no FVG"])

    print("\n3. DAILY LIMITS (stake units; $1 stake on $100 = 1% each)")
    days = sorted({x["day"] for x in rows})
    cut_d = days[int(len(days) * 0.65)]
    first = [x for x in rows if x["day"] < cut_d]
    last = [x for x in rows if x["day"] >= cut_d]
    print(f"  {len(days)} trading days ({len(set(x['day'] for x in first))}"
          f" + {len(set(x['day'] for x in last))} held out)")
    print(f"  {'take-profit':>11s} {'stop-loss':>10s} {'trades':>7s} "
          f"{'total':>8s} {'worst day':>10s} {'green days':>11s} "
          f"{'1st':>7s} {'held out':>9s}")
    grid = [None, 3, 5, 8, 12]
    res = []
    for tp in grid:
        for sl in grid:
            s = daily_sim(rows, tp, sl)
            f = daily_sim(first, tp, sl)
            l_ = daily_sim(last, tp, sl)
            res.append((tp, sl, s, f, l_))
    base = [x for x in res if x[0] is None and x[1] is None][0]
    show = [base] + sorted([x for x in res if x is not base],
                           key=lambda x: -x[3]["total"])[:6]
    for tp, sl, s, f, l_ in show:
        print(f"  {str(tp or 'none'):>11s} {str(sl or 'none'):>10s} "
              f"{s['taken']:7d} {s['total']:+8.1f} {s['worst']:+10.1f} "
              f"{s['green']:>5d}/{s['days']:<5d} {f['total']:+7.1f} "
              f"{l_['total']:+9.1f}")
    print("  (rows after the first are the best 6 of 24 combinations on the"
          " FIRST 65% of days;\n   'held out' shows whether that choice "
          "survived the remaining days)")


if __name__ == "__main__":
    main()
