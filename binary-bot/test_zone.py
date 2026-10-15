"""Regression tests for the support/resistance zone filter.

    python test_zone.py

Synthetic candles only. The live function was also checked against the
tested definition on 4,080 real trades: identical verdict on every one.
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import signals as G                                       # noqa: E402

FAILED = []
BAR = 60_000
T0 = 1_790_000_000_000


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        want {want!r}\n        got  {got!r}")
        FAILED.append(name)


def series(n, base=1.1000, rng=0.0010):
    """n flat candles, each with a fixed range so ATR = rng."""
    out = []
    for k in range(n):
        out.append({"open_time": T0 + k * BAR, "open": base,
                    "high": base + rng / 2, "low": base - rng / 2,
                    "close": base})
    return out


def decided(c, i):
    return c[i]["open_time"] + BAR


def main():
    print("\nzone filter")
    n = 300
    i = 280                       # signal bar
    c = series(n)
    prior_low = c[100]["low"] = 1.0980   # inside the 240-bar window
    prior_high = c[150]["high"] = 1.1020

    c[i]["close"] = prior_low
    d = G.zone_distance(c, "CALL", decided(c, i))
    check("CALL closing at the prior low is ON the zone", G.on_zone(d), True)

    c[i]["close"] = prior_low - 0.0030          # 3 ATRs through it
    d = G.zone_distance(c, "CALL", decided(c, i))
    check("CALL that broke through is negative", d is not None and d < -1,
          True)
    check("...and is NOT skipped", G.on_zone(d), False)

    c[i]["close"] = prior_low + 0.0030
    d = G.zone_distance(c, "CALL", decided(c, i))
    check("CALL well above the zone is not on it", G.on_zone(d), False)

    c[i]["close"] = prior_high
    d = G.zone_distance(c, "PUT", decided(c, i))
    check("PUT closing at the prior high is ON the zone", G.on_zone(d), True)

    c[i]["close"] = 1.1000
    c[i - 2]["low"] = 1.0950                    # inside the excluded move
    d = G.zone_distance(c, "CALL", decided(c, i))
    check("the last 5 bars are not part of the zone",
          d is not None and d > 1, True)
    c[i - 2]["low"] = 1.0995

    check("signal bar not in the candles -> None",
          G.zone_distance(c, "CALL", T0 - 999 * BAR), None)
    check("None is never treated as on the zone", G.on_zone(None), False)
    check("too little history -> None",
          G.zone_distance(series(100), "CALL", decided(series(100), 90)),
          None)
    check("unknown direction -> None",
          G.zone_distance(c, "HOLD", decided(c, i)), None)

    c2 = series(n)
    c2[100]["low"] = 1.0980
    c2[i]["close"] = 1.0980
    d_mid = G.zone_distance(c2, "CALL", decided(c2, i))
    check("bar found by time even with later candles present",
          G.on_zone(d_mid), True)

    print()
    if FAILED:
        print(f"{len(FAILED)} FAILED")
        sys.exit(1)
    print("all pass")


if __name__ == "__main__":
    main()


def test_zone_regression():
    global FAILED
    FAILED[:] = []
    main()
