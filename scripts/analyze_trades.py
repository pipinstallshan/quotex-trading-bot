#!/usr/bin/env python3
"""Analyze paper and/or Quotex demo trades for the PUT-only experiment.

Reports:
  - win rate
  - 95% Wilson confidence interval
  - average payout and implied break-even accuracy
  - P&L and ROI

By default this reads the Quotex demo fills and joins them to the logged
signals (RSI + strategy_id) via `binary-bot/qxlink.py`.

Examples:
  python scripts/analyze_trades.py --venue quotex --real-only --strategy-id <id>
  BOT_PUT_ONLY=1 python binary-bot/run.py   # collect trades
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "binary-bot"))


def wilson_ci(wins: int, n: int, z: float = 1.96) -> Optional[Tuple[float, float]]:
    if n <= 0:
        return None
    phat = wins / n
    den = 1 + (z * z) / n
    center = (phat + (z * z) / (2 * n)) / den
    rad = (z * math.sqrt((phat * (1 - phat) / n) + (z * z) / (4 * n * n))) / den
    return max(0.0, center - rad), min(1.0, center + rad)


def _read_jsonl(path: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8") as fh:
            for ln in fh:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    d = json.loads(ln)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    out.append(d)
    except OSError:
        pass
    return out


def load_paper_trades(path: str) -> List[Dict[str, Any]]:
    rows = _read_jsonl(path)
    return [r for r in rows if r.get("result") in ("WIN", "LOSS")]


def load_quotex_trades() -> List[Dict[str, Any]]:
    import qxlink  # type: ignore
    return [r for r in qxlink.quotex_trades() if r.get("result") in ("WIN", "LOSS")]


def summarize(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    n = len(rows)
    wins = sum(1 for r in rows if r.get("result") == "WIN")
    pnl = float(sum(float(r.get("pnl") or 0.0) for r in rows))
    stake_sum = float(sum(float(r.get("stake") or 0.0) for r in rows))
    pays = [float(r.get("payout")) for r in rows
            if isinstance(r.get("payout"), (int, float)) and float(r.get("payout")) > 0]
    avg_pay = (sum(pays) / len(pays)) if pays else None
    be = (1.0 / (1.0 + avg_pay)) if avg_pay else None
    ci = wilson_ci(wins, n)
    return {
        "trades": n,
        "wins": wins,
        "losses": n - wins,
        "win_rate": (wins / n) if n else None,
        "wilson95": ci,
        "avg_payout": avg_pay,
        "breakeven_accuracy": be,
        "pnl": pnl,
        "staked": stake_sum,
        "roi": (pnl / stake_sum) if stake_sum else None,
    }


def fmt_pct(x: Optional[float]) -> str:
    return "—" if x is None else f"{x*100:5.2f}%"


def fmt_money(x: Optional[float]) -> str:
    return "—" if x is None else f"{x:+.2f}"


def show_block(label: str, rows: List[Dict[str, Any]]) -> None:
    s = summarize(rows)
    ci = s["wilson95"]
    ci_s = "—" if ci is None else f"[{ci[0]*100:.2f}%, {ci[1]*100:.2f}%]"
    print(f"\n{label}")
    print(f"  trades   {s['trades']}")
    print(f"  win rate {fmt_pct(s['win_rate'])}   wilson95 {ci_s}")
    print(f"  payout   {fmt_pct(s['avg_payout'])}   breakeven {fmt_pct(s['breakeven_accuracy'])}")
    print(f"  P&L      {fmt_money(s['pnl'])}   staked {s['staked']:.2f}   ROI {fmt_pct(s['roi'])}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--venue", choices=("quotex", "paper", "both"), default="quotex")
    ap.add_argument("--paper-path", default=os.path.join(ROOT, "binary-bot", "state", "trades.jsonl"))
    ap.add_argument("--real-only", action="store_true", help="Quotex: exclude *_otc")
    ap.add_argument("--strategy-id", default=None, help="filter by strategy_id")
    ap.add_argument("--put-only", action="store_true", help="filter to PUT direction only")
    args = ap.parse_args()

    rows: List[Dict[str, Any]] = []
    if args.venue in ("quotex", "both"):
        qr = load_quotex_trades()
        if args.real_only:
            qr = [r for r in qr if not r.get("otc")]
        qr = [r for r in qr if r.get("demo") is True or r.get("demo") is None]
        rows += [{"venue": "quotex", **r} for r in qr]
    if args.venue in ("paper", "both"):
        pr = load_paper_trades(args.paper_path)
        rows += [{"venue": "paper", **r} for r in pr]

    if args.strategy_id:
        rows = [r for r in rows if r.get("strategy_id") == args.strategy_id]
    if args.put_only:
        rows = [r for r in rows if r.get("direction") == "PUT"]

    by_venue: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        by_venue.setdefault(r.get("venue") or "?", []).append(r)

    for venue in sorted(by_venue):
        rs = by_venue[venue]
        show_block(f"{venue}: overall", rs)
        show_block(f"{venue}: CALL", [r for r in rs if r.get("direction") == "CALL"])
        show_block(f"{venue}: PUT", [r for r in rs if r.get("direction") == "PUT"])

    if not rows:
        print("\nNo trades matched. (Have you collected demo fills and kept the repo's state/ files?)")


if __name__ == "__main__":
    main()

