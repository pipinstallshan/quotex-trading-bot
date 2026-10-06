"""Report Quotex payouts through the New York session, one line per hour.

NY (16:00-21:00 UTC) is the only session where strong signals held up
across both halves of the record -- 57.5% then 58.7%, where Overlap went
69.2% then 52.3%. But accuracy decides nothing on its own. The Asian
session shows why: real pairs pay a median 35% at 02:00 UTC, which loses
money at any win rate a strategy could plausibly reach.

So the open question is narrow and purely factual: what does Quotex pay
between 16:00 and 21:00 UTC? We have never sampled those hours, because
the trading window closed at 16:00 and the old logger ran mornings.

This reads the snapshots the mirror is already writing every two minutes
and prints one summary per completed hour. It places nothing and touches
no socket.
"""
import collections
import datetime
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PAYOUTS = os.path.join(HERE, "state", "qx_payouts.jsonl")
FROM_H, TO_H = 16, 22
NEED = 1.0 / 1.90 * 100      # breakeven at a 90% payout, for reference


def samples():
    out = collections.defaultdict(list)
    try:
        with open(PAYOUTS, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                h = datetime.datetime.utcfromtimestamp(
                    r["t"] / 1000).hour
                real = [(s, p) for s, p, o, _t in r.get("assets", [])
                        if not str(s).endswith("_otc") and o and p]
                if real:
                    out[h].append(real)
    except OSError:
        pass
    return out


def main():
    done = set()
    print(f"watching Quotex payouts {FROM_H:02d}:00-{TO_H-1:02d}:59 UTC "
          f"-- one line per hour", flush=True)
    while True:
        now = datetime.datetime.utcnow()
        data = samples()
        for h in range(FROM_H, TO_H):
            if h in done or h not in data:
                continue
            # only report an hour once it is over, or has enough samples
            if now.hour == h and len(data[h]) < 8:
                continue
            done.add(h)
            ss = data[h]
            last = ss[-1]
            pays = sorted(p for _s, p in last)
            med = pays[len(pays) // 2]
            best = max(max(p for _s, p in s) for s in ss)
            n80 = sum(1 for p in pays if p >= 80)
            top = sorted(last, key=lambda x: -x[1])[:5]
            print(f"{h:02d}:00 UTC  median {med}%  best {best}%  "
                  f"{n80} pairs >=80%  | "
                  + ", ".join(f"{s} {p}%" for s, p in top), flush=True)
        if now.hour >= TO_H:
            print("NY session complete.", flush=True)
            return
        time.sleep(60)


if __name__ == "__main__":
    main()
