"""Bring Quotex's real demo trades into the paper record, as one history.

Two sources that describe the same activity in different languages:

    paper   state/trades.jsonl        our own simulator, 10/trade, no orders
    quotex  ../quotex-bot/state/qx_trades.jsonl   broker fills on a demo account

Joining them is only useful if the join is honest about three differences,
because all three have bitten this project before:

  1. PAYOUT. Paper rows are re-scored at the configured PAYOUT so the
     column means one thing. A Quotex row must NOT be re-scored -- it has
     a real profit figure at the payout the broker actually granted, which
     is the number we spent weeks trying to learn. Keep it verbatim.

  2. INSTRUMENT. Quotex's early trades are CADJPY_otc, and OTC was
     measured to be a random walk. Those rows belong in the record as
     evidence, and nowhere near an accuracy statistic. Every row is
     tagged with venue and otc so nothing silently averages them in.

  3. THE TRIGGER. The broker's close record has no RSI, because the broker
     does not know we trade one. qx_live now writes state/qx_signals.jsonl
     at order time; this joins on it. Trades placed before that existed,
     or by hand, simply have rsi None rather than a plausible guess.

Direction: command 0 = CALL, 1 = PUT, read off the fills rather than
assumed -- command 1 with price falling 111.328 -> 111.283 paid +4.20, and
command 0 with price falling 111.351 -> 111.287 lost the stake.
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
QX = os.path.join(os.path.dirname(HERE), "quotex-bot", "state")
TRADES = os.path.join(QX, "qx_trades.jsonl")
SIGNALS = os.path.join(QX, "qx_signals.jsonl")
# The bot fires at most once per 60s bar per asset, so two same-direction
# trades can sit 60s apart. A window wider than that lets one signal attach
# to both, and the join starts inventing trigger values. 30s is comfortably
# longer than the gap between sending an order and the broker stamping it
# open, and comfortably shorter than one bar.
JOIN_WINDOW_MS = 30_000


def _rows(path):
    if not os.path.exists(path):
        return []
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if not line.strip():
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    return out


def _signals():
    sigs = {}
    for s in _rows(SIGNALS):
        a = s.get("asset")
        if not a:
            continue
        sigs.setdefault(a, []).append(s)
    for v in sigs.values():
        v.sort(key=lambda s: s.get("ts") or 0)
    return sigs


def _assign(sigs, trades):
    """One signal to one trade, closest pairs first.

    Nearest-match alone is not enough: a signal is not a shared fact, it is
    the record of one order. Matching each trade independently lets a single
    signal supply the RSI for two consecutive bars on the same asset, which
    would quietly fabricate the one value this join exists to carry. So pair
    greedily by smallest gap and strike both sides out once used.
    """
    cands = []
    for i, t in enumerate(trades):
        for s in sigs.get(t["symbol"], ()):
            if s.get("direction") != t["direction"].lower():
                continue
            gap = abs((s.get("ts") or 0) - t["decided_at"])
            if gap <= JOIN_WINDOW_MS:
                cands.append((gap, i, id(s), s))
    cands.sort(key=lambda c: (c[0], c[1]))
    used_t, used_s, out = set(), set(), {}
    for gap, i, sid, sig in cands:
        if i in used_t or sid in used_s:
            continue
        used_t.add(i)
        used_s.add(sid)
        out[i] = sig
    return out


def quotex_trades():
    """Quotex closes in the dashboard's row schema, newest last."""
    sigs = _signals()
    out, seen = [], set()
    for t in _rows(TRADES):
        if t.get("event") != "close":
            continue
        tid = t.get("id")
        if tid in seen:
            continue
        seen.add(tid)
        profit = t.get("profit")
        amount = t.get("amount") or 0
        if profit is None or not amount:
            continue
        if abs(profit) < 1e-9:
            continue            # refund, neither a win nor a loss
        o = (t.get("openTimestamp") or 0) * 1000
        c = (t.get("closeTimestamp") or 0) * 1000
        direction = "PUT" if t.get("command") == 1 else "CALL"
        asset = t.get("asset") or "?"
        secs = max(int((c - o) / 1000), 0)
        out.append({
            "settled_at": c, "decided_at": o,
            "symbol": asset,
            "timeframe": f"{secs}s" if secs and secs < 60 else
                         f"{secs // 60}m" if secs else "?",
            "expiry_bars": 1,
            "direction": direction,
            "rsi": None,
            "settled_on": t.get("openPrice"),
            "decision_price": t.get("openPrice"),
            "settle_price": t.get("closePrice"),
            "result": "WIN" if profit > 0 else "LOSS",
            "lag_flipped": False,
            "pnl": round(float(profit), 2),
            "era": "quotex",
            "venue": "quotex",
            "otc": str(asset).lower().endswith("_otc"),
            "payout": round((t.get("percentProfit") or 0) / 100.0, 4),
            "stake": float(amount),
            "demo": bool(t.get("isDemo")),
        })
    out.sort(key=lambda r: r["decided_at"])
    for i, sig in _assign(sigs, out).items():
        out[i]["rsi"] = sig.get("rsi")
        for k in ("strategy_id", "strategy_version", "put_only", "tag"):
            if k in sig:
                out[i][k] = sig.get(k)
    return out


def quotex_summary(rows=None):
    rows = quotex_trades() if rows is None else rows
    real = [r for r in rows if not r["otc"]]

    def block(rs):
        n = len(rs)
        w = sum(1 for r in rs if r["result"] == "WIN")
        pnl = round(sum(r["pnl"] for r in rs), 2)
        stake = sum(r["stake"] for r in rs)
        pays = [r["payout"] for r in rs if r["payout"]]
        acc = (w / n) if n else None
        # The hurdle is set by the payout the broker actually granted, not
        # by whatever the paper bot is configured for.
        avg_pay = (sum(pays) / len(pays)) if pays else None
        return {"trades": n, "wins": w, "losses": n - w, "accuracy": acc,
                "pnl": pnl, "staked": round(stake, 2),
                "avg_payout": avg_pay,
                "hurdle": (1.0 / (1.0 + avg_pay)) if avg_pay else None,
                "roi": (pnl / stake) if stake else None}

    return {"all": block(rows), "real_only": block(real),
            "otc_count": len(rows) - len(real),
            "with_rsi": sum(1 for r in rows if r["rsi"] is not None),
            "last_ms": rows[-1]["settled_at"] if rows else None}


if __name__ == "__main__":
    rs = quotex_trades()
    s = quotex_summary(rs)
    print(f"{len(rs)} Quotex closes, {s['with_rsi']} joined to a signal")
    print(f"  OTC rows (excluded from real stats): {s['otc_count']}")
    for name in ("all", "real_only"):
        b = s[name]
        if not b["trades"]:
            print(f"  {name:10s} none")
            continue
        print(f"  {name:10s} {b['trades']:3d} trades  "
              f"{b['accuracy']:.1%} accuracy  "
              f"hurdle {b['hurdle']:.1%}  "
              f"P&L ${b['pnl']:+.2f}  ROI {b['roi']:+.1%}")
    for r in rs[-6:]:
        print(f"    {r['symbol']:12s} {r['direction']:4s} "
              f"{r['result']:4s} ${r['pnl']:+6.2f} "
              f"pay {r['payout']:.0%} rsi {r['rsi']}")
