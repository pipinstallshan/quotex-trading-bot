"""Load EVERY trade ever recorded, from every file, and never drop one silently.

Analyses in this project kept quietly using subsets -- "the 235", "the 309" --
and ignoring the rest. That is how you end up reasoning about a slice while
believing you are looking at the whole record. This module is the one place
trades are loaded, and it accounts for every row: anything it cannot use is
counted and explained, never discarded.

Three fill models exist in the history:

    ask/bid      the original: crossed the spread on entry (Sept 11)
    mid          entered at the mid, settled on a bid-based candle close.
                 A half-spread bias in every trade -- see the archive name.
    bid          entry on the bid, matching the candle basis. Correct.

P&L computed from `entry_price` is therefore NOT comparable across them. But
`ideal_result` -- decision_price to settle_price, both candle closes -- uses
the same basis in every record, so it is the metric that makes the whole
history comparable. Real fills are reported separately, per model.

    python alldata.py            inventory + unified breakdown
    python alldata.py csv        every trade, every file, one stream
"""
import collections
import datetime
import glob
import json
import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")
PAYOUT = 0.80
HURDLE = 1.0 / (1.0 + PAYOUT)
STAKE = 10.0

SESSIONS = [("Asian", 0, 7), ("London", 7, 12), ("Overlap", 12, 16),
            ("NY", 16, 21), ("Late", 21, 24)]


def sources():
    """Every trade file, oldest first. The live file always comes last."""
    arch = sorted(glob.glob(os.path.join(STATE, "archive", "*.jsonl")))
    live = os.path.join(STATE, "trades.jsonl")
    return arch + ([live] if os.path.exists(live) else [])


def load_all():
    """Returns (usable, excluded). Nothing is dropped without a reason."""
    usable, excluded, seen = [], [], set()
    for path in sources():
        src = os.path.basename(path)
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    excluded.append(("unparsable line", src, None))
                    continue
                r["_src"] = src
                r["_fill"] = r.get("fill_model", "ask/bid (original)")
                if r.get("result") not in ("WIN", "LOSS"):
                    excluded.append(("never settled", src, r))
                    continue
                key = (r.get("decided_at"), r.get("symbol"),
                       r.get("direction"))
                if key in seen:
                    excluded.append(("duplicate of an earlier file", src, r))
                    continue
                seen.add(key)
                d = datetime.datetime.utcfromtimestamp(r["decided_at"] / 1000)
                r["_hour"] = d.hour
                r["_day"] = d.strftime("%a %m-%d")
                r["_dt"] = d
                r["_session"] = next(
                    (n for n, a, b in SESSIONS if a <= d.hour < b), "Late")
                # comparable across every fill model
                r["_ideal"] = (r["ideal_result"] == "WIN"
                               if "ideal_result" in r else None)
                r["_real"] = r["result"] == "WIN"
                usable.append(r)
    usable.sort(key=lambda r: r["decided_at"])
    return usable, excluded


def bucket(trades, keyfn, winfn):
    out = collections.defaultdict(lambda: {"n": 0, "w": 0})
    for t in trades:
        w = winfn(t)
        if w is None:
            continue
        b = out[keyfn(t)]
        b["n"] += 1
        b["w"] += 1 if w else 0
    for b in out.values():
        b["acc"] = b["w"] / b["n"]
        b["se"] = math.sqrt(0.25 / b["n"])
        b["z"] = (b["acc"] - HURDLE) / b["se"]
        b["pnl"] = b["w"] * STAKE * PAYOUT - (b["n"] - b["w"]) * STAKE
    return out


def show(title, b, order=None, thin=25):
    print(f"\n{title}")
    print(f"  {'bucket':22s} {'n':>5s} {'acc':>7s} {'vs bar':>8s} "
          f"{'z':>6s} {'P&L':>10s}")
    keys = order or sorted(b, key=lambda k: -b[k]["z"])
    for k in keys:
        if k not in b:
            continue
        x = b[k]
        print(f"  {str(k):22s} {x['n']:5d} {x['acc']:6.2%} "
              f"{x['acc']-HURDLE:+7.2%} {x['z']:+6.2f} {x['pnl']:+10.2f}"
              f"{'  thin' if x['n'] < thin else ''}")


def main():
    usable, excluded = load_all()

    if len(sys.argv) > 1 and sys.argv[1] == "csv":
        cols = ["decided_at", "_day", "_hour", "_session", "symbol",
                "timeframe", "direction", "rsi", "decision_price",
                "entry_price", "settle_price", "result", "ideal_result",
                "detect_lag_ms", "_fill", "_src"]
        print(",".join(cols))
        for t in usable:
            print(",".join(str(t.get(c, "")) for c in cols))
        return

    print("=" * 74)
    print("EVERY RECORDED TRADE")
    print("=" * 74)
    by_src = collections.Counter(t["_src"] for t in usable)
    for s in sources():
        n = by_src.get(os.path.basename(s), 0)
        print(f"  {os.path.basename(s):52s} {n:5d}")
    print(f"  {'TOTAL usable':52s} {len(usable):5d}")

    if excluded:
        print("\n  excluded, with reasons (nothing dropped silently):")
        for reason, cnt in collections.Counter(
                e[0] for e in excluded).most_common():
            print(f"    {reason:46s} {cnt:5d}")

    span = (usable[0]["_dt"], usable[-1]["_dt"])
    print(f"\n  span {span[0]:%Y-%m-%d %H:%M} -> {span[1]:%Y-%m-%d %H:%M} UTC")
    print(f"  payout {PAYOUT:.0%}, breakeven {HURDLE:.2%}")

    print("\n" + "-" * 74)
    print("FILL MODELS -- real results are NOT comparable across these")
    print("-" * 74)
    fm = bucket(usable, lambda t: t["_fill"], lambda t: t["_real"])
    show("  real fills, per model", fm, order=sorted(fm))
    print("\n  (the 'mid' block carries a half-spread bias in every trade;"
          "\n   its real-fill numbers are an artefact, not a result)")

    print("\n" + "-" * 74)
    print(f"UNIFIED VIEW -- candle-close basis, comparable across all "
          f"{sum(1 for t in usable if t['_ideal'] is not None)} trades")
    print("-" * 74)
    ideal = [t for t in usable if t["_ideal"] is not None]
    w = sum(1 for t in ideal if t["_ideal"])
    acc = w / len(ideal)
    se = math.sqrt(0.25 / len(ideal))
    print(f"  {len(ideal)} trades   accuracy {acc:.2%}   needs {HURDLE:.2%}"
          f"   z {(acc-HURDLE)/se:+.2f}"
          f"   P&L ${w*STAKE*PAYOUT-(len(ideal)-w)*STAKE:+,.2f}")

    IW = lambda t: t["_ideal"]
    show("BY SESSION", bucket(ideal, lambda t: t["_session"], IW),
         order=[s[0] for s in SESSIONS])
    dead = [t for t in ideal if t["_hour"] < 7 or t["_hour"] >= 21]
    live_h = [t for t in ideal if 7 <= t["_hour"] < 21]
    for group, label in ((dead, "dead hours 21-07"),
                         (live_h, "active hours 07-21")):
        if not group:
            continue
        gw = sum(1 for t in group if t["_ideal"])
        ga = gw / len(group)
        gz = (ga - HURDLE) / math.sqrt(0.25 / len(group))
        print(f"\n  {label:22s} n={len(group):4d}  acc {ga:.2%}  "
              f"z {gz:+.2f}  ${gw*STAKE*PAYOUT-(len(group)-gw)*STAKE:+,.2f}")

    show("\nBY PAIR", bucket(ideal, lambda t: t["symbol"], IW))
    show("BY HOUR (UTC)",
         bucket(ideal, lambda t: f"{t['_hour']:02d}:00", IW), thin=20)
    show("BY DIRECTION", bucket(ideal, lambda t: t["direction"], IW))
    show("BY DAY", bucket(ideal, lambda t: t["_day"], IW),
         order=sorted({t["_day"] for t in ideal},
                      key=lambda d: [t["_dt"] for t in ideal
                                     if t["_day"] == d][0]))


if __name__ == "__main__":
    main()
