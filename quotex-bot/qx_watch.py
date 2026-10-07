"""Watch for paper trades that did not make it onto Quotex.

Silence here means every paper open reached the broker. One line is printed
per problem, and nothing is printed when things are fine, so this is safe
to leave running.

It reports three distinct failures, which have different causes and
different fixes:

  NOTSENT  the paper bot opened a position and the mirror never sent an
           order for it within the window. Either the mirror is down or it
           skipped the pair.
  NOFILL   the mirror sent an order and the broker never confirmed it.
           This is the silent-rejection failure: orders/open returns ok
           whether or not a trade is created.
  LOST     the broker confirmed an order but no close was ever recorded.
           Usually means the receive buffer went blind again.

SKIPPED is printed too but is not a fault -- it is the payout floor doing
its job, and it is worth seeing so a quiet session is explicable.
"""
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
BOT_LOG = os.path.join(os.path.dirname(HERE), "binary-bot", "state",
                       "bot.log")
SIGNALS = os.path.join(HERE, "state", "qx_signals.jsonl")
TRADES = os.path.join(HERE, "state", "qx_trades.jsonl")
SKIPS = os.path.join(HERE, "state", "qx_mirror_skips.jsonl")
try:
    from qx_mirror import ZONE_REVERSE     # follow whatever the mirror does
except Exception:
    ZONE_REVERSE = False


sys.path.insert(0, os.path.join(os.path.dirname(HERE), "binary-bot"))
try:
    import qxpayouts
except ImportError:
    qxpayouts = None

GRACE_S = 45          # how long the mirror gets to send an order
FILL_GRACE_S = 900    # 300s expiry plus generous slack
# 420s fired two minutes after expiry and that is too tight: a broker
# close can lag, and a LOST that resolves itself a minute later is a
# false alarm that trains you to ignore the real ones.
OPEN_RE = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) .*OPEN\s+(\w+)\s+(CALL|PUT)")


def jsonl(path):
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        yield json.loads(line)
                    except ValueError:
                        continue
    except OSError:
        return


def paper_opens(since_ms):
    """[(utc_ms, symbol, direction)] from the bot log."""
    out = []
    try:
        with open(BOT_LOG, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = OPEN_RE.match(line)
                if not m:
                    continue
                try:
                    t = time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    continue
                import calendar
                ms = calendar.timegm(t) * 1000
                if ms >= since_ms:
                    d = m.group(3)
                    # the mirror sends on-zone signals reversed
                    if "ON ZONE" in line and ZONE_REVERSE:
                        d = "PUT" if d == "CALL" else "CALL"
                    out.append((ms, m.group(2), d))
    except OSError:
        pass
    return out


def main():
    import logtee
    logtee.install(os.path.join(HERE, "state", "qx_watch.log"),
                   "QX Miss Watcher (silent = healthy)")
    hb = logtee.Heartbeat(os.path.join(HERE, "state", "heartbeat_watch"))
    start = time.time() * 1000
    seen = set()
    pending = {}      # key -> (ms, sym, dir)
    print(f"watching from {time.strftime('%H:%M:%S')} "
          f"-- only problems are printed", flush=True)

    while True:
        hb.beat()
        now = time.time() * 1000
        sent = [s for s in jsonl(SIGNALS) if s.get("expiry") == 300]
        closes = [c for c in jsonl(TRADES) if c.get("event") == "close"]
        opened = [c for c in jsonl(TRADES) if c.get("event") == "open"]

        for ms, sym, direction in paper_opens(start):
            key = (ms, sym, direction)
            if key in seen:
                continue
            if now - ms < GRACE_S * 1000:
                pending[key] = (ms, sym, direction)
                continue
            seen.add(key)
            pending.pop(key, None)
            match = [s for s in sent
                     if s.get("asset") == sym
                     and str(s.get("direction", "")).upper() == direction
                     and abs((s.get("ts") or 0) - ms) <= GRACE_S * 1000]
            if not match:
                why = [k for k in jsonl(SKIPS)
                       if k.get("asset") == sym
                       and k.get("direction") == direction
                       and abs((k.get("decided_at") or 0) - ms)
                       <= GRACE_S * 1000]
                if why:
                    print(f"SKIPPED {sym} {direction} -- "
                          f"{why[-1].get('reason')}", flush=True)
                    continue
                pct = qxpayouts.granted_pct(sym) if qxpayouts else None
                if pct is not None and pct < 80:
                    print(f"SKIPPED {sym} {direction} -- pays {pct}%, "
                          f"below the 80% floor", flush=True)
                else:
                    print(f"NOTSENT {sym} {direction} at "
                          f"{time.strftime('%H:%M:%S', time.gmtime(ms/1000))}"
                          f" UTC -- paper opened it, mirror sent nothing"
                          f" (payout {pct})", flush=True)
                continue
            got = [o for o in opened
                   if o.get("asset") == sym
                   and abs((o.get("openTimestamp") or 0) * 1000 - ms)
                   <= 120_000]
            if not got:
                print(f"NOFILL {sym} {direction} at "
                      f"{time.strftime('%H:%M:%S', time.gmtime(ms/1000))}"
                      f" UTC -- order sent, broker never confirmed it",
                      flush=True)

        for o in opened:
            oid = o.get("id")
            ots = (o.get("openTimestamp") or 0) * 1000
            if not oid or ots < start or ("L", oid) in seen:
                continue
            if now - ots < FILL_GRACE_S * 1000:
                continue
            seen.add(("L", oid))
            if not any(c.get("id") == oid for c in closes):
                print(f"LOST {o.get('asset')} opened "
                      f"{time.strftime('%H:%M:%S', time.gmtime(ots/1000))}"
                      f" UTC -- confirmed by the broker, no close recorded",
                      flush=True)

        time.sleep(10)


if __name__ == "__main__":
    main()
