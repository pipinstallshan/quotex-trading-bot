"""Regression tests for the granted-payout gate.

    python test_qxpayouts.py

Temporary files only. Nothing reads state/, nothing touches Quotex.

What these pin down:
  * a real fill in the last 10 minutes beats any estimate
  * otherwise table + the MEDIAN measured gap, not a hardcoded number
  * with too few fills the offset is zero -- no calibration on thin data
  * a closed, OTC or unknown pair is never made tradeable by calibration
  * a stale table is treated as no table, which is the 2026-10-05 lesson:
    a two-hour-old 91% was served as current while EURUSD paid 70%
"""
import json
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qxpayouts as qp                                  # noqa: E402

FAILED = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        want {want!r}\n        got  {got!r}")
        FAILED.append(name)


def setup(snapshots, fills):
    tmp = tempfile.mkdtemp()
    qp.SNAPSHOTS = os.path.join(tmp, "p.jsonl")
    qp.TRADES = os.path.join(tmp, "t.jsonl")
    with open(qp.SNAPSHOTS, "w", encoding="utf-8") as fh:
        for t_ms, table in snapshots:
            fh.write(json.dumps({"t": t_ms, "assets": [
                [s, p, o, "currency"] for s, (p, o) in table.items()]}) + "\n")
    with open(qp.TRADES, "w", encoding="utf-8") as fh:
        for i, (asset, ts_s, granted) in enumerate(fills):
            fh.write(json.dumps({"event": "open", "id": f"id{i}",
                                 "asset": asset, "openTimestamp": ts_s,
                                 "percentProfit": granted}) + "\n")
    # drop caches so each case reads its own files
    qp._cache.update({"t": 0.0, "pay": {}, "stamp": 0})
    qp._gcache.update({"t": 0.0, "recent": {}, "offset": 0.0, "n": 0})
    return tmp


def main():
    now = time.time()
    now_ms = int(now * 1000)
    old_s = int(now - 3600)          # an hour ago: past the direct window
    snap_old = (old_s * 1000 - 60_000, {"EURUSD": (80, True),
                                        "GBPUSD": (80, True)})
    # twelve historical fills, each granted 4 over the table -> offset +4
    hist = [("EURUSD", old_s + i, 84) for i in range(12)]
    current = {"EURUSD": (80, True), "GBPUSD": (77, True),
               "AUDUSD": (70, True), "USDCHF": (90, False),
               "NZDUSD_otc": (93, True)}

    print("\ngranted-payout gate")

    tmp = setup([snap_old, (now_ms - 30_000, current)], hist)
    check("offset is the measured median gap", qp.calibration()[0], 4.0)
    check("no recent fill -> table + offset", qp.granted_pct("GBPUSD"), 81)
    check("77% table now clears an 80% floor", qp.tradeable("GBPUSD"), True)
    check("70% table still does not", qp.tradeable("AUDUSD"), False)
    check("a CLOSED pair is never made tradeable",
          qp.granted_pct("USDCHF"), None)
    check("OTC is never in the table", qp.granted_pct("NZDUSD_otc"), None)
    check("an unknown pair stays unknown", qp.granted_pct("XXXYYY"), None)
    shutil.rmtree(tmp, ignore_errors=True)

    recent = hist + [("GBPUSD", int(now - 120), 76)]
    tmp = setup([snap_old, (now_ms - 30_000, current)], recent)
    check("a fill 2 min ago beats the estimate",
          qp.granted_pct("GBPUSD"), 76)
    check("...and can therefore SHUT the gate", qp.tradeable("GBPUSD"), False)
    shutil.rmtree(tmp, ignore_errors=True)

    tmp = setup([snap_old, (now_ms - 30_000, current)], hist[:5])
    check("fewer than MIN_OBS fills -> no offset", qp.calibration()[0], 0.0)
    check("...so the raw table decides", qp.granted_pct("GBPUSD"), 77)
    shutil.rmtree(tmp, ignore_errors=True)

    stale = now_ms - (qp.MAX_AGE_S + 60) * 1000
    tmp = setup([snap_old, (stale, current)], hist)
    check("a stale table is no table", qp.granted_pct("EURUSD"), None)
    shutil.rmtree(tmp, ignore_errors=True)

    print()
    if FAILED:
        print(f"{len(FAILED)} FAILED")
        sys.exit(1)
    print("all pass")


if __name__ == "__main__":
    main()


def test_qxpayouts_regression():
    # pytest entrypoint
    global FAILED
    FAILED[:] = []
    main()
