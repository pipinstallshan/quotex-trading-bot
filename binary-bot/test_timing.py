"""Regression tests for entry timing: trade at the signal or not at all.

    python test_timing.py

The case that prompted this: a second laptop started at 12:03 and bought
USDJPY at 12:03:03 on the bar that had closed at 12:02:00.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "quotex-bot"))

import signals as S                                        # noqa: E402

FAILED = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        want {want!r}\n        got  {got!r}")
        FAILED.append(name)


def late(now, close, tick=None):
    return S.signal_lateness_ms(now, close, tick) > S.MAX_ENTRY_LATE_MS


def main():
    close = 1_791_380_520_000          # 12:02:00 UTC
    print("\npaper bot: acting on a bar")
    check("40ms after the close -> trade", late(close + 40, close, close + 30),
          False)
    check("2.9s after -> trade", late(close + 2900, close), False)
    check("3.1s after -> skip", late(close + 3100, close), True)
    check("the 12:03:03 USDJPY case, 63s after -> skip",
          late(close + 63_000, close, close + 62_900), True)
    check("laptop clock 60s BEHIND: looks 3s late, broker says 63s -> skip",
          late(close + 3_000, close, close + 63_000), True)
    check("laptop clock AHEAD: looks late -> skip (fails safe)",
          late(close + 60_000, close, close + 200), True)
    check("no tick available -> falls back to the laptop clock",
          S.signal_lateness_ms(close + 500, close, None), 500)

    print("\nmirror: placing a paper trade")
    try:
        import qx_mirror as M
    except ImportError as exc:
        print(f"  SKIP  qx_mirror not importable ({exc})")
        M = None
    if M:
        now = 10_000_000
        fresh = {"late_ms": 200, "opened_local_ms": now - 1000}
        check("paper 0.2s late, opened 1s ago -> place",
              M.mirror_lateness_s(fresh, now) <= M.MAX_LAG_S, True)
        old = {"late_ms": 300, "opened_local_ms": now - 7000}
        check("opened 7s ago -> skip",
              M.mirror_lateness_s(old, now) <= M.MAX_LAG_S, False)
        legacy = {"decided_at": now - 63_000}
        check("old trade without the timing fields, 63s -> skip",
              M.mirror_lateness_s(legacy, now) <= M.MAX_LAG_S, False)
        check("laptop clock wrong does not matter: same-machine elapsed only",
              M.mirror_lateness_s({"late_ms": 100,
                                   "opened_local_ms": now - 500,
                                   "decided_at": now + 3_600_000}, now), 0.6)

    print()
    if FAILED:
        print(f"{len(FAILED)} FAILED")
        sys.exit(1)
    print("all pass")


if __name__ == "__main__":
    main()


def test_timing_regression():
    global FAILED
    FAILED[:] = []
    main()
