"""Mirror every paper-bot trade onto the Quotex demo account.

The paper bot decides. This places. Nothing here re-derives a signal --
that was the mistake in qx_overlap.py, which ran its OWN RSI on its OWN
bar history and so fired at different moments, on a different pair set,
than the record the dashboard shows. Two strategies pretending to be one.

The paper bot writes every position to binary-bot/state/open.json the
instant it opens, with the decision price and the RSI that triggered it.
This tails that file and sends the matching order over the Quotex socket.

Expiry is matched, not assumed: the paper trade is 5 one-minute bars, so
the Quotex order is 300 seconds. Sending the default 60s would place a
different bet from the one being recorded and make the two records
incomparable, which is the whole point of mirroring.

A trade is skipped, loudly, when the pair is not paying the floor. The
paper record keeps it either way -- that asymmetry is deliberate, because
the simulator is measuring the strategy while this is measuring what could
actually be executed.

DEMO ONLY. The account is re-checked before every order.

    python qx_mirror.py              mirror live
    python qx_mirror.py --dry        show what would be sent
"""
import json
import os
import sys
import time

from qx_chrome import debugger
from qx_live import MIN_PAYOUT, Quotex
from risk import RiskLimits, RiskState, check_can_place

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    from bot_config import QUOTEX as QX_CFG, RISK as RISK_CFG
except Exception:  # pragma: no cover
    QX_CFG = None
    RISK_CFG = None

# One gate for both sides. The mirror used to filter on its own live table
# reading while the paper bot filtered on the snapshot file, so the two
# could disagree about the same pair at the same minute. Both now ask
# qxpayouts, which calibrates the table to what 300s contracts are granted.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "binary-bot"))
import qxpayouts                                    # noqa: E402
import logtee                                       # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OPEN_F = os.path.join(os.path.dirname(HERE), "binary-bot", "state",
                      "open.json")
SEEN_F = os.path.join(HERE, "state", "qx_mirror_seen.json")
LOG_TRADES = os.path.join(HERE, "state", "qx_trades.jsonl")
# This process owns the only live socket, so it owns payout sampling too.
# That duty moved from qx_payout_log.py to qx_overlap.py and was then
# orphaned when qx_overlap was retired -- for nearly two hours nothing
# wrote a snapshot, and binary-bot/signals.py reads this file to decide
# both what a trade is worth and whether a pair clears the floor. It was
# scoring EURUSD at a remembered 91% while the broker paid 75%.
PAYOUTS = os.path.join(HERE, "state", "qx_payouts.jsonl")
# Every deliberate skip, with its reason. Without this the miss-watcher
# cannot tell "the mirror chose not to" from "the mirror failed to", and a
# filter that skips on purpose would page as a fault every time.
SKIPS = os.path.join(HERE, "state", "qx_mirror_skips.jsonl")


def log_skip(t, reason):
    try:
        with open(SKIPS, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": int(time.time() * 1000),
                                 "asset": t.get("symbol"),
                                 "direction": str(t.get("direction", "")).upper(),
                                 "decided_at": t.get("decided_at"),
                                 "reason": reason}) + chr(10))
    except OSError:
        pass
BAR_SECONDS = int(getattr(QX_CFG, "bar_seconds", 60))
STAKE = float(getattr(QX_CFG, "stake", 1.0))
# Place at the signal or not at all. The paper bot already refuses anything
# more than 3s after its bar closed; this allows the mirror up to 6s in
# total, which covers subscribing and confirming a few signals that fire
# in the same second, and nothing older. Was 20s until 2026-10-07, when a
# freshly started second laptop placed a trade on a minute-old signal.
MAX_LAG_S = float(getattr(QX_CFG, "mirror_max_lag_s", 6.0))



def mirror_lateness_s(t, now_ms):
    """Seconds between the signal's bar close and placing it now.

    Uses what the paper bot recorded -- how late it was at open, judged on
    the broker's clock as well as the laptop's -- plus the time since then
    on this same machine's clock, so an error in the laptop clock cancels
    out. Trades written before those fields existed fall back to comparing
    with the bar close directly."""
    if t.get("opened_local_ms") is not None and t.get("late_ms") is not None:
        return (t["late_ms"] + (now_ms - t["opened_local_ms"])) / 1000.0
    return (now_ms - (t.get("decided_at") or 0)) / 1000.0

# DAILY PROFIT TARGET (user's rule, 2026-10-06). Once today's REALISED
# Quotex profit reaches this share of the day's starting balance, stop
# placing for the rest of the UTC day. Realised = closed trades only; a
# trade still open cannot be counted, which is how it was backtested
# (rules_test.py: green days 6/14 -> 10/14, total +77 -> +35 stakes).
# No daily LOSS stop: in the same test it lowered total profit AND made the
# worst day worse, because bad starts usually recovered later in the day.
# The paper bot keeps every signal, so the cost of the cap stays visible.
DAILY_TP_PCT = None      # OFF by user decision 2026-10-06; set 5.0 to enable
DAILY_F = os.path.join(HERE, "state", "qx_daily.json")


def today_realised(day):
    """Net profit of Quotex trades that CLOSED on this UTC day."""
    seen, total = set(), 0.0
    try:
        with open(LOG_TRADES, encoding="utf-8") as fh:
            for line in fh:
                try:
                    t = json.loads(line)
                except ValueError:
                    continue
                if t.get("event") != "close" or t.get("id") in seen:
                    continue
                ts = t.get("closeTimestamp") or 0
                if time.strftime("%Y-%m-%d", time.gmtime(ts)) != day:
                    continue
                seen.add(t.get("id"))
                total += float(t.get("profit") or 0)
    except OSError:
        pass
    return total


def today_loss_streak(day):
    """Consecutive-loss streak among trades that CLOSED on this UTC day."""
    rows = []
    seen = set()
    try:
        with open(LOG_TRADES, encoding="utf-8") as fh:
            for line in fh:
                try:
                    t = json.loads(line)
                except ValueError:
                    continue
                if t.get("event") != "close":
                    continue
                tid = t.get("id")
                if tid in seen:
                    continue
                ts = t.get("closeTimestamp") or 0
                if time.strftime("%Y-%m-%d", time.gmtime(ts)) != day:
                    continue
                seen.add(tid)
                rows.append((ts, float(t.get("profit") or 0.0)))
    except OSError:
        return 0
    rows.sort(key=lambda x: x[0])
    streak = 0
    for _ts, p in rows:
        if p < 0:
            streak += 1
        elif p > 0:
            streak = 0
    return streak


def day_start_balance(day, balance_now, realised):
    """Balance at the start of the UTC day, fixed once and kept on disk so
    a mid-day restart does not move the target. Never seen today: back it
    out of the current balance minus what has already been realised."""
    try:
        with open(DAILY_F, encoding="utf-8") as fh:
            d = json.load(fh)
        if d.get("day") == day and d.get("start"):
            return float(d["start"])
    except (OSError, ValueError):
        pass
    if balance_now is None:
        return None
    start = float(balance_now) - realised
    try:
        with open(DAILY_F, "w", encoding="utf-8") as fh:
            json.dump({"day": day, "start": round(start, 2)}, fh)
    except OSError:
        pass
    return start


def write_payouts(q):
    """Append a snapshot in the format qx_payout_log.py --report reads."""
    assets = [(a, v.get("pay"), bool(v.get("open")), v.get("type"))
              for a, v in q.payouts.items()]
    if not assets:
        return
    try:
        with open(PAYOUTS, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": int(time.time() * 1000),
                                 "assets": assets}) + chr(10))
    except OSError:
        pass


def load_seen():
    try:
        with open(SEEN_F, encoding="utf-8") as fh:
            return set(json.load(fh))
    except (OSError, ValueError):
        return set()


def save_seen(seen):
    try:
        with open(SEEN_F, "w", encoding="utf-8") as fh:
            json.dump(sorted(seen)[-4000:], fh)
    except OSError:
        pass


def read_open():
    try:
        with open(OPEN_F, encoding="utf-8") as fh:
            rows = json.load(fh)
    except (OSError, ValueError):
        return []
    return rows if isinstance(rows, list) else []


def main():
    dry = "--dry" in sys.argv
    logtee.install(os.path.join(HERE, "state", "qx_mirror.log"),
                   "QX Mirror (places what the paper bot opens)")
    hb = logtee.Heartbeat(os.path.join(HERE, "state", "heartbeat_mirror"))
    if not debugger():
        print("no debuggable Chrome. Run qx_chrome.py first.")
        return

    print("Quotex mirror -- places what the paper bot opens")
    print(f"  source   {OPEN_F}")
    print(f"  filter   real pairs only, payout >= {MIN_PAYOUT}%")
    print(f"  stake    ${STAKE}   expiry matched to the paper trade")
    print(f"  {'DRY RUN' if dry else 'LIVE on demo'}\n")

    q = Quotex()
    try:
        for _ in range(30):
            time.sleep(2)
            q.drain()
            if q.payouts:
                break
        demo, label = q.is_demo()
        print(f"  account: {label}   balance: {q.balance}")
        if not demo:
            print("  REFUSING: not a confirmed demo account.")
            return

        # Risk limits (demo-only safety). Seed from today's on-disk realised P&L so
        # a mid-day restart cannot reset the caps.
        day = time.strftime("%Y-%m-%d", time.gmtime())
        rs = RiskState(day=day,
                       daily_realised=today_realised(day),
                       consecutive_losses=today_loss_streak(day))
        limits = RiskLimits(
            daily_loss_limit=getattr(RISK_CFG, "daily_loss_limit", None),
            max_consecutive_losses=getattr(RISK_CFG, "max_consecutive_losses", None),
            min_balance=getattr(RISK_CFG, "min_balance", None),
            max_open_trades=int(getattr(QX_CFG, "max_open_trades", 3)),
        )

        def _on_close(d):
            try:
                rs.on_close(float(d.get("profit") or 0.0), d.get("closeTimestamp"))
            except Exception:
                pass

        q.on_order_close = _on_close

        write_payouts(q)
        qual = {a for a, _p in qxpayouts.qualifying(MIN_PAYOUT)}
        off, nobs, _d = qxpayouts.calibration()
        goff, gq, _gn = (qxpayouts.gate_calibration()
                         if hasattr(qxpayouts, "gate_calibration")
                         else (off, 0.5, nobs))
        print(f"  calibration: table {off:+.1f} pts (median) from {nobs} fills")
        print(f"               gate  {goff:+.1f} pts (q={gq:.2f}) for trade/no-trade")
        print(f"  {len(qual)} real pairs GRANTING >= {MIN_PAYOUT}%: "
              f"{', '.join(sorted(qual))}\n", flush=True)

        seen = load_seen()
        subscribed = set()
        last_payout_check = time.time()
        placed = skipped = 0
        daily = {"t": 0.0, "day": None, "hit": False, "msg": ""}

        while True:
            hb.beat()
            q.drain()
            if time.time() - last_payout_check > 120:
                last_payout_check = time.time()
                write_payouts(q)
                qual = {a for a, _p in qxpayouts.qualifying(MIN_PAYOUT)}

            for t in read_open():
                key = f"{t.get('symbol')}@{t.get('decided_at')}"
                if key in seen:
                    continue
                seen.add(key)
                sym = t.get("symbol")
                direction = str(t.get("direction", "")).lower()
                if direction not in ("call", "put"):
                    continue
                lag = mirror_lateness_s(t, time.time() * 1000)
                stamp = time.strftime("%H:%M:%S")
                if lag > MAX_LAG_S:
                    print(f"{stamp} SKIP  {sym:8s} {direction.upper():4s} "
                          f"-- {lag:.1f}s after the signal (limit "
                          f"{MAX_LAG_S}s), not the bar that was "
                          f"recorded", flush=True)
                    log_skip(t, f"stale {lag:.0f}s")
                    skipped += 1
                    continue

                ok, why = check_can_place(state=rs, limits=limits,
                                          balance=q.balance,
                                          open_trades=len(q.open_orders))
                if not ok:
                    print(f"{stamp} SKIP  {sym:8s} {direction.upper():4s} "
                          f"-- risk: {why}", flush=True)
                    log_skip(t, f"risk: {why}")
                    skipped += 1
                    continue

                # Daily profit target: re-checked every 30s, not per signal.
                if DAILY_TP_PCT and time.time() - daily["t"] > 30:
                    daily["t"] = time.time()
                    day = time.strftime("%Y-%m-%d", time.gmtime())
                    real = today_realised(day)
                    start = day_start_balance(day, q.balance, real)
                    goal = (start or 0) * DAILY_TP_PCT / 100.0
                    hit = bool(start) and real >= goal
                    if hit and not daily["hit"]:
                        print(f"{stamp} DAILY TARGET reached: +${real:.2f} "
                              f">= {DAILY_TP_PCT:g}% of ${start:.2f}. "
                              f"No more Quotex trades today (UTC).",
                              flush=True)
                    daily.update({"day": day, "hit": hit,
                                  "msg": f"daily +{DAILY_TP_PCT:g}% reached "
                                         f"(+${real:.2f})"})
                if daily["hit"]:
                    print(f"{stamp} SKIP  {sym:8s} {direction.upper():4s} "
                          f"-- {daily['msg']}", flush=True)
                    log_skip(t, daily["msg"])
                    skipped += 1
                    continue
                # Zone signals trade like any other signal. The tag only
                # labels them in the signal log for later analysis.
                tag = "on_zone" if t.get("on_zone") else None
                table = (q.payouts.get(sym) or {}).get("pay")
                pay = qxpayouts.granted_pct(sym)
                gate_pay = (qxpayouts.granted_pct_gate(sym)
                            if hasattr(qxpayouts, "granted_pct_gate")
                            else pay)
                if not qxpayouts.tradeable(sym, MIN_PAYOUT):
                    print(f"{stamp} SKIP  {sym:8s} {direction.upper():4s} "
                          f"-- grants ~{gate_pay}% (est {pay}%, table {table}%), "
                          f"below the {MIN_PAYOUT}% floor", flush=True)
                    log_skip(t, f"payout {gate_pay}% below {MIN_PAYOUT}%")
                    skipped += 1
                    continue
                secs = int(t.get("expiry_bars") or 1) * BAR_SECONDS
                # Subscribe before EVERY order, not once per symbol.
                # Subscribing once looked sufficient and was not: on
                # 5 October the first order on each pair filled and every
                # later one on that pair was silently dropped -- GBPJPY
                # 1 of 5, EURJPY 1 of 5, AUDJPY 1 of 4 -- while the socket
                # send still returned ok. qx_fire.py, which re-subscribed
                # each time, placed 11 of 11. instruments/update is cheap;
                # a silently discarded order is not.
                try:
                    q.subscribe(sym)
                except Exception as exc:
                    print(f"{stamp} SKIP  {sym:8s} {direction.upper():4s} "
                          f"-- subscribe failed ({exc!r})", flush=True)
                    log_skip(t, f"subscribe failed: {exc!r}")
                    skipped += 1
                    continue
                subscribed.add(sym)
                if dry:
                    print(f"{stamp} WOULD {sym:8s} {direction.upper():4s} "
                          f"{secs}s  pay {pay}%  rsi {t.get('rsi')}",
                          flush=True)
                    continue
                before = set(q.open_orders)
                try:
                    res = q.order(sym, direction, rsi=t.get("rsi"), tag=tag,
                                  expiry=secs, stake=STAKE,
                                  meta={"strategy_id": t.get("strategy_id"),
                                        "strategy_version": t.get("strategy_version"),
                                        "put_only": t.get("put_only")})
                except Exception as exc:
                    print(f"{stamp} FAIL  {sym:8s} {direction.upper():4s} "
                          f"-- order failed ({exc!r})", flush=True)
                    log_skip(t, f"order failed: {exc!r}")
                    skipped += 1
                    continue
                ok = bool(res and res.get("ok"))
                # "ok" only means the frame left the browser. Wait for the
                # broker to echo an open order, because the whole failure
                # above was orders that were sent and never existed.
                confirmed = False
                for _ in range(10):
                    time.sleep(0.5)
                    q.drain()
                    if set(q.open_orders) - before:
                        confirmed = True
                        break
                if not confirmed:
                    print(f"{stamp} NOFILL {sym:8s} {direction.upper():4s} "
                          f"-- sent, broker never confirmed it", flush=True)
                placed += confirmed
                print(f"{stamp} {'PLACE' if ok else 'FAIL '} {sym:8s} "
                      f"{direction.upper():4s} {secs}s  pay {pay}%  "
                      f"rsi {t.get('rsi')}  lag {lag:.1f}s"
                      f"{'' if ok else '  ' + str(res)}", flush=True)
                save_seen(seen)
            time.sleep(0.4)
    except KeyboardInterrupt:
        print(f"\n  stopped. placed {placed}, skipped {skipped}.")
    finally:
        q.drain()
        q.close()


if __name__ == "__main__":
    main()
