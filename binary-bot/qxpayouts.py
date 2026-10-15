"""Live Quotex payouts, so the simulator scores at what the broker pays.

The paper test ran for weeks on a flat PAYOUT of 0.80 and a hurdle of
55.6%. Quotex does not pay a flat 80%. On 5 October it paid EURJPY 91%,
CADJPY 87%, EURUSD 85% -- and 57% at 02:00 UTC on the same pairs. The
payout is a property of the instrument AND the hour, and the hurdle moves
with it:

    80% payout -> need 55.6%
    85% payout -> need 54.1%
    91% payout -> need 52.4%

That is not a rounding difference. Scoring a 91% instrument as though it
paid 80% understates it by more than three points of required accuracy,
which is most of the gap the strategy is currently failing by.

This reads the snapshots the Quotex trader appends and answers two
questions: what does this instrument pay, and is it above the threshold
right now. It deliberately does NOT invent a payout for an instrument it
has never seen -- the caller gets None and decides, because a guessed
payout silently rewrites every P&L figure downstream.
"""
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SNAPSHOTS = os.path.join(os.path.dirname(HERE), "quotex-bot", "state",
                         "qx_payouts.jsonl")
MIN_PAYOUT_PCT = 80
# The mirror writes a snapshot every two minutes, so anything older than a
# quarter of an hour means the sampler has stopped. This was 3 hours until
# 2026-10-05, when sampling was orphaned for two hours and a remembered 91%
# for EURUSD kept being served as current while the broker paid 70%.
MAX_AGE_S = 15 * 60

TRADES = os.path.join(os.path.dirname(HERE), "quotex-bot", "state",
                      "qx_trades.jsonl")
# The table figure (field 5 of instruments/list) is NOT what a 300-second
# contract pays. Across 35 five-minute orders on 2026-10-05 the broker
# granted a mean 4.2 points MORE than the table showed, higher in 29 of 35,
# up to +10 (GBPUSD table 80, granted 90). The floor is about returns, so it
# must be applied to what is granted.
#
# Two sources, best first:
#   1. a payout the broker actually granted on this pair within the last
#      DIRECT_WINDOW_S -- real terms, nothing estimated
#   2. the table plus the median granted-minus-table gap measured across
#      recent fills, recomputed as fills accumulate rather than hardcoded
#
# One bias to know about: fills only exist for pairs that already passed the
# gate, so the offset is measured on pairs near or above the floor. Once
# pairs at 76-79% start getting traded their own fills enter the sample, so
# the estimate corrects itself on exactly the pairs it matters for.
DIRECT_WINDOW_S = 600
MIN_OBS = 10              # below this the offset is 0: no calibration yet
OFFSET_LOOKBACK_S = 3 * 86400
SNAP_MATCH_S = 300        # a table reading must be this fresh to pair a fill
_gcache = {"t": 0.0, "recent": {}, "offset": 0.0, "n": 0}
def _offset_quantile():
    """Quantile used for payout estimates when making trade/no-trade decisions.

    Using the median observed (granted - table) can be optimistic on some
    instruments/hours. A lower quantile is a conservative guardrail: it
    trades slightly less, but it avoids claiming a payout that isn't there.
    """
    v = os.getenv("BOT_PAYOUT_OFFSET_QUANTILE", "0.25").strip()
    try:
        q = float(v)
    except ValueError:
        q = 0.25
    return max(0.0, min(1.0, q))


_cache = {"t": 0.0, "pay": {}, "stamp": 0}


def _newest():
    """The last snapshot line. Read from the end -- the file grows all day
    and only the final row is ever wanted."""
    try:
        size = os.path.getsize(SNAPSHOTS)
    except OSError:
        return None
    if not size:
        return None
    try:
        with open(SNAPSHOTS, "rb") as fh:
            back = min(size, 262_144)
            fh.seek(size - back)
            tail = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(tail):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("assets"):
            return row
    return None


def payouts(max_age_s=MAX_AGE_S, reload_after=60):
    """{symbol: payout_percent} for OPEN, non-OTC instruments.

    Empty when there is no snapshot or the newest one is too old. Empty
    means 'unknown', never 'zero'.
    """
    now = time.time()
    if now - _cache["t"] < reload_after:
        return _cache["pay"]
    row = _newest()
    pay = {}
    stamp = 0
    if row:
        stamp = int(row.get("t") or 0)
        if max_age_s is None or (now * 1000 - stamp) <= max_age_s * 1000:
            for item in row["assets"]:
                try:
                    sym, pct, is_open, _kind = item[0], item[1], item[2], item[3]
                except (IndexError, TypeError):
                    continue
                if not is_open or str(sym).endswith("_otc"):
                    continue
                if isinstance(pct, (int, float)) and pct > 0:
                    pay[str(sym)] = int(pct)
    _cache.update({"t": now, "pay": pay, "stamp": stamp})
    return pay


def snapshot_age_s():
    payouts()
    if not _cache["stamp"]:
        return None
    return (time.time() * 1000 - _cache["stamp"]) / 1000.0


def payout_pct(symbol):
    """What Quotex pays on this instrument, or None if unknown."""
    return payouts().get(symbol)


def _tail_lines(path, max_bytes):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(max(0, size - max_bytes))
            data = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return data[1:] if size > max_bytes else data   # first may be partial


def _jsonl_tail(path, max_bytes):
    out = []
    for line in _tail_lines(path, max_bytes):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _calibrate(reload_after=60):
    """Refresh recent granted payouts and the table-to-granted offset."""
    import bisect
    now = time.time()
    if now - _gcache["t"] < reload_after:
        return _gcache
    snaps = []
    for r in _jsonl_tail(SNAPSHOTS, 6_000_000):
        if not isinstance(r, dict) or not r.get("assets"):
            continue
        table = {}
        for item in r["assets"]:
            try:
                sym, pct = str(item[0]), item[1]
            except (IndexError, TypeError):
                continue
            if not sym.endswith("_otc") and isinstance(pct, (int, float)):
                table[sym] = pct
        snaps.append((int(r.get("t") or 0), table))
    snaps.sort(key=lambda x: x[0])
    stamps = [t for t, _ in snaps]

    recent, obs, seen = {}, [], set()
    for t in _jsonl_tail(TRADES, 4_000_000):
        if not isinstance(t, dict) or t.get("event") != "open":
            continue
        oid, sym = t.get("id"), str(t.get("asset") or "")
        granted = t.get("percentProfit")
        ts = (t.get("openTimestamp") or 0) * 1000
        if (not oid or oid in seen or sym.endswith("_otc")
                or not isinstance(granted, (int, float)) or not ts):
            continue
        seen.add(oid)
        if now * 1000 - ts <= DIRECT_WINDOW_S * 1000:
            if sym not in recent or ts > recent[sym][0]:
                recent[sym] = (ts, int(granted))
        if now * 1000 - ts > OFFSET_LOOKBACK_S * 1000:
            continue
        i = bisect.bisect_right(stamps, ts) - 1
        if i < 0 or ts - stamps[i] > SNAP_MATCH_S * 1000:
            continue
        tab = snaps[i][1].get(sym)
        if tab:
            obs.append(granted - tab)
    obs.sort()
    med = obs[len(obs) // 2] if len(obs) >= MIN_OBS else 0.0
    q = _offset_quantile()
    q_idx = int(round((len(obs) - 1) * q)) if len(obs) >= MIN_OBS else 0
    q_idx = max(0, min(len(obs) - 1, q_idx)) if obs else 0
    gate = obs[q_idx] if len(obs) >= MIN_OBS else 0.0
    _gcache.update({"t": now, "recent": {k: v[1] for k, v in recent.items()},
                    "offset": float(med), "offset_gate": float(gate),
                    "quantile": q, "n": len(obs)})
    return _gcache


def calibration():
    """(offset_points, observations, pairs_with_direct_evidence)"""
    c = _calibrate()
    return c["offset"], c["n"], len(c["recent"])


def gate_calibration():
    """(offset_points_used_for_gate, quantile, observations)"""
    c = _calibrate()
    return c.get("offset_gate", c["offset"]), c.get("quantile", 0.25), c["n"]


def granted_pct(symbol):
    """What a 5-minute contract on this pair actually pays, best estimate.

    None when the pair is closed, OTC, or missing from a fresh table --
    calibration adjusts a known payout, it never invents one.
    """
    table = payout_pct(symbol)
    if table is None:
        return None
    c = _calibrate()
    direct = c["recent"].get(symbol)
    if direct is not None:
        return direct
    return int(round(table + c["offset"]))


def granted_pct_gate(symbol):
    """Conservative granted-payout estimate used for gating/scoring.

    Uses direct evidence for this symbol when available; otherwise uses a
    lower-quantile calibration offset.
    """
    table = payout_pct(symbol)
    if table is None:
        return None
    c = _calibrate()
    direct = c["recent"].get(symbol)
    if direct is not None:
        return direct
    off = c.get("offset_gate", c["offset"])
    return int(round(table + off))


def tradeable(symbol, floor=MIN_PAYOUT_PCT):
    """Is this instrument real, open, and GRANTING at or above the floor?

    Unknown is NOT tradeable. The whole point of the filter is that we only
    simulate what could actually have been placed on Quotex, and an
    instrument we have no payout for is one we cannot claim that about.
    """
    pct = granted_pct_gate(symbol)
    return pct is not None and pct >= floor


def qualifying(floor=MIN_PAYOUT_PCT):
    """[(symbol, granted_pct)] at or above the floor, best first."""
    out = []
    for sym in payouts():
        g = granted_pct_gate(sym)
        if g is not None and g >= floor:
            out.append((sym, g))
    return sorted(out, key=lambda x: -x[1])

if __name__ == "__main__":
    age = snapshot_age_s()
    print(f"snapshot age: "
          f"{'none' if age is None else f'{age/60:.0f} min'}")
    all_real = payouts()
    print(f"open non-OTC instruments: {len(all_real)}")
    off, n, direct = calibration()
    print(f"calibration: table {off:+.1f} pts, from {n} fills; "
          f"{direct} pairs filled in the last {DIRECT_WINDOW_S // 60} min "
          f"use that payout directly")
    q = qualifying()
    print(f"GRANTING at or above {MIN_PAYOUT_PCT}%: {len(q)}\n")
    for sym, pct in q:
        src = "fill" if sym in _gcache["recent"] else "est "
        print(f"  {sym:10s} {pct:3d}% {src}  (table {all_real[sym]:3d}%)  "
              f"needs {100.0 / (1 + pct / 100.0):5.2f}%")
    below = sorted(((s, granted_pct(s) or 0) for s in all_real
                    if (granted_pct(s) or 0) < MIN_PAYOUT_PCT),
                   key=lambda x: -x[1])
    if below:
        print(f"\n  below the floor ({len(below)}): " +
              ", ".join(f"{s} {p}%" for s, p in below[:14]))
