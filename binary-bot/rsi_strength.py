"""Does a stronger RSI signal actually win more often?

The claim worth testing before any sizing or recovery scheme: an RSI of 15
is a better bet than an RSI of 29. If true, it is an edge on its own terms
-- trade only the extremes. If false, there is nothing for a martingale to
recover TO, because recovery systems manage variance, they do not create
return.

Measured honestly, which here means four specific things:

  * scored on ideal_result, candle close to candle close. P&L from
    entry_price is not comparable across the three fill models in the
    history (ask/bid, mid, bid).
  * strength is distance BEYOND the threshold -- 30 minus rsi for a CALL,
    rsi minus 70 for a PUT -- not distance from 50, because the two sides
    have different gates.
  * split in time, 65/35. A bucket that looks good on the whole record and
    cannot repeat on held-out data is the selection effect that already
    fooled this project once: ranking 59 OTC pairs on the first half and
    trading the winners in the second produced top-3 50.74% and bottom-5
    50.67%, the avoided pairs beating the chosen ones.
  * judged against a multiple-testing threshold. Picking the best of N
    buckets and quoting its z-score is how noise becomes a discovery; the
    best of N coin flips averages sqrt(2*ln N) standard errors above zero.

    python rsi_strength.py
"""
import math
import sys

from alldata import load_all

PAYOUT = 0.80
HURDLE = 1.0 / (1.0 + PAYOUT)
# Correlated pairs: design effect and block bootstrap independently put the
# effective sample at about 498 of 778 nominal. Every z-score computed as
# though trades were independent is overstated by roughly this much.
EFF = math.sqrt(498.0 / 778.0)

BUCKETS = [(0, 1, "0-1"), (1, 3, "1-3"), (3, 6, "3-6"),
           (6, 10, "6-10"), (10, 99, "10+")]


def strength(t):
    """How far beyond its threshold the signal fired."""
    rsi = t.get("rsi")
    if rsi is None:
        return None
    if t.get("direction") == "CALL":
        return 30.0 - rsi
    if t.get("direction") == "PUT":
        return rsi - 70.0
    return None


def label(s):
    for lo, hi, name in BUCKETS:
        if lo <= s < hi:
            return name
    return None


def stats(rows):
    n = len(rows)
    if not n:
        return None
    w = sum(1 for r in rows if r["_ideal"])
    acc = w / n
    se = math.sqrt(0.25 / n)          # under H0, p = 0.5
    z_raw = (acc - HURDLE) / (math.sqrt(HURDLE * (1 - HURDLE) / n))
    return {"n": n, "w": w, "acc": acc, "se": se,
            "z_hurdle": z_raw * EFF}


def show(title, groups):
    print(f"\n{title}")
    print(f"  {'strength':>9s} {'n':>6s} {'accuracy':>9s} {'vs hurdle':>10s}")
    for _lo, _hi, name in BUCKETS:
        s = groups.get(name)
        if not s:
            print(f"  {name:>9s} {'-':>6s}")
            continue
        gap = (s["acc"] - HURDLE) * 100
        print(f"  {name:>9s} {s['n']:6d} {s['acc']*100:8.2f}% "
              f"{gap:+9.2f}pt")


def main():
    trades, _excl = load_all()
    rows = []
    for t in trades:
        if t.get("_ideal") is None:
            continue
        s = strength(t)
        if s is None or s < 0:
            continue
        lab = label(s)
        if lab:
            rows.append({**t, "_s": s, "_b": lab})
    rows.sort(key=lambda r: r.get("decided_at") or 0)

    print(f"{len(rows)} trades with a usable RSI and ideal_result")
    print(f"hurdle at {PAYOUT:.0%} payout: {HURDLE:.2%}")
    print(f"z-scores deflated by sqrt(498/778) = {EFF:.3f} for correlation")

    cut = int(len(rows) * 0.65)
    train, test = rows[:cut], rows[cut:]

    def group(rs):
        out = {}
        for _lo, _hi, name in BUCKETS:
            sub = [r for r in rs if r["_b"] == name]
            st = stats(sub)
            if st:
                out[name] = st
        return out

    g_all, g_tr, g_te = group(rows), group(train), group(test)
    show(f"WHOLE RECORD ({len(rows)})", g_all)
    show(f"TRAIN, first 65% ({len(train)})", g_tr)
    show(f"TEST, held out 35% ({len(test)})", g_te)

    # Is strength related to accuracy at all, or is this noise shaped like
    # a trend? Compare the weakest bucket against the strongest directly.
    print("\nWEAKEST vs STRONGEST, whole record")
    weak = [r for r in rows if r["_b"] in ("0-1",)]
    strong = [r for r in rows if r["_b"] in ("6-10", "10+")]
    sw, ss = stats(weak), stats(strong)
    if sw and ss:
        diff = ss["acc"] - sw["acc"]
        se = math.sqrt(0.25 / sw["n"] + 0.25 / ss["n"])
        z = (diff / se) * EFF
        print(f"  weak   0-1   n={sw['n']:5d}  {sw['acc']*100:.2f}%")
        print(f"  strong 6+    n={ss['n']:5d}  {ss['acc']*100:.2f}%")
        print(f"  difference {diff*100:+.2f} points, z = {z:+.2f}")
        print(f"  (|z| > 1.96 would be significant for a SINGLE "
              f"pre-chosen comparison)")

    k = len(BUCKETS)
    thresh = math.sqrt(2 * math.log(k))
    print(f"\nMULTIPLE TESTING")
    print(f"  {k} buckets examined. The best of {k} pure-noise buckets "
          f"averages")
    print(f"  z = +{thresh:.2f} by chance alone, so a winner must clear "
          f"that, not 1.96.")
    best = max(g_all.items(), key=lambda kv: kv[1]["z_hurdle"])
    print(f"  best bucket: {best[0]} at z = {best[1]['z_hurdle']:+.2f} "
          f"vs hurdle")
    print(f"  -> {'CLEARS' if best[1]['z_hurdle'] > thresh else 'does NOT clear'}"
          f" the chance threshold")

    print("\nDOES THE TRAIN WINNER REPEAT ON HELD-OUT DATA?")
    if g_tr:
        win = max(g_tr.items(), key=lambda kv: kv[1]["acc"])
        print(f"  best on train : {win[0]} at {win[1]['acc']*100:.2f}% "
              f"(n={win[1]['n']})")
        te = g_te.get(win[0])
        if te:
            print(f"  same bucket on test: {te['acc']*100:.2f}% "
                  f"(n={te['n']})")
            print(f"  hurdle is {HURDLE*100:.2f}% -- "
                  f"{'still above' if te['acc'] > HURDLE else 'BELOW'}")
        else:
            print("  that bucket has no test rows")

    # rank correlation between strength and winning, trade by trade
    print("\nIS THERE A TREND AT ALL?")
    xs = [r["_s"] for r in rows]
    ys = [1.0 if r["_ideal"] else 0.0 for r in rows]
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    vx = sum((x - mx) ** 2 for x in xs)
    vy = sum((y - my) ** 2 for y in ys)
    r = cov / math.sqrt(vx * vy) if vx and vy else 0.0
    zr = r * math.sqrt(n - 1) * EFF
    print(f"  correlation between signal strength and winning: "
          f"r = {r:+.4f}")
    print(f"  z = {zr:+.2f}  (|z| > 1.96 would be a real relationship)")


if __name__ == "__main__":
    main()
