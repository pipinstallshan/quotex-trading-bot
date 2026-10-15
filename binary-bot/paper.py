"""Paper simulator: runs the signal engine forward on live prices, settles
every trade against the broker's real price at expiry, and records nothing
it cannot verify.

No orders are placed anywhere. This exists to answer one question with real
forward data instead of a backtest: does RSI-fade actually hit the ~56% it
needs, going forward, on prices nobody has hindsight over?

How a paper trade works here:
  1. a CLOSED candle produces a signal (CALL or PUT) and an expiry time
  2. the trade is written to state/open.json immediately, with the decision
     price taken from that closed candle. It can never be revised afterwards.
  3. at expiry the broker's price is read again and the trade is settled
     WIN / LOSS / TIE, then appended to state/trades.jsonl

Payout is applied at settlement so the running P&L is realistic. It is a
config value because it is the single most important number in binary
options: at 57% accuracy an 80% payout makes money and a 75% payout does not.
"""
import datetime as dt
import json
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

try:
    from bot_config import PAPER as PAPER_CFG, EXPERIMENT, strategy_fingerprint
except Exception:  # pragma: no cover
    PAPER_CFG = None
    EXPERIMENT = None
    strategy_fingerprint = None

# Read-only MetaTrader feed: prices, candles, symbol lookup, no orders.
from mt5feed import MT5Feed as MT5Mirror      # noqa: E402
from signals import (RsiFade, WATCHLIST, payout_for,   # noqa: E402
                     hurdle_for, rsi, hour_open, payout_open,
                     zone_distance, on_zone, ZONE_LOOKBACK, ZONE_ATR,
                     signal_lateness_ms, MAX_ENTRY_LATE_MS,
                     TRADE_FROM_HOUR, TRADE_TO_HOUR)

STATE = os.path.join(HERE, "state")
OPEN_F = os.path.join(STATE, "open.json")
TRADES_F = os.path.join(STATE, "trades.jsonl")
SUMMARY_F = os.path.join(STATE, "summary.json")

# 80% on a win, 100% on a loss. Breakeven is 1/1.80 = 55.56%.
PAYOUT = 0.80
STAKE = float(PAPER_CFG.stake) if PAPER_CFG is not None else 10.0
POLL_SECONDS = float(PAPER_CFG.poll_seconds) if PAPER_CFG is not None else 1
                       # is a real cost, so poll every second

# A signal is decided on a candle's CLOSE, but you cannot be filled at that
# price -- you are filled at whatever the market is when the order lands.
# The simulator records BOTH: the theoretical close and the live price at
# detection, then settles on the live one. The difference between them is
# the cost of latency, and it is reported rather than quietly ignored.
SETTLE_ON_LIVE_ENTRY = (bool(PAPER_CFG.settle_on_live_entry)
                        if PAPER_CFG is not None else True)


def utc(ms):
    return dt.datetime.utcfromtimestamp(ms / 1000)


# Bar length per timeframe, in ms. Authoritative -- see the note where
# next_due is set for why measuring it from a candle is unsafe.
TF_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
         "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000}

SESSIONS = [("Asian", 0, 7), ("London", 7, 12), ("Overlap", 12, 16),
            ("NY", 16, 21), ("Late", 21, 24)]


def session_of(hour):
    """Coarse label for a UTC hour. Used for reporting only -- the bot
    trades every hour and lets the data decide which ones are worth it."""
    for name, a, b in SESSIONS:
        if a <= hour < b:
            return name
    return "Late"


def load_open():
    try:
        with open(OPEN_F, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save_open(rows):
    """Write open.json atomically. On Windows os.replace fails with Access
    is denied while another process -- the Quotex mirror tails this file
    several times a second -- has it open for reading. That collision used
    to throw a full traceback into the run window every few minutes. Retry
    briefly; the reader holds the file for a millisecond or two."""
    tmp = OPEN_F + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=1)
    for attempt in range(20):
        try:
            os.replace(tmp, OPEN_F)
            return
        except PermissionError:
            time.sleep(0.02 * (attempt + 1))
    os.replace(tmp, OPEN_F)      # still failing after ~4s: let it raise


HEARTBEAT_F = os.path.join(STATE, "heartbeat_paper")


def heartbeat():
    """Touched once per loop pass. The supervisor restarts the bot when this
    goes stale, which catches a HUNG process -- alive, printing nothing,
    trading nothing -- not just a crashed one."""
    try:
        with open(HEARTBEAT_F, "w", encoding="utf-8") as f:
            f.write(str(int(time.time())))
    except OSError:
        pass


def append_trade(t):
    with open(TRADES_F, "a", encoding="utf-8") as f:
        f.write(json.dumps(t) + "\n")


def archive_state(reason):
    """Move the current history into state/archive/ instead of deleting it.

    History is the only thing this project produces that cannot be
    regenerated -- a backtest can always be re-run, a settled forward trade
    cannot. So nothing here ever deletes trades.jsonl; when the watchlist or
    payout changes it gets stamped and moved aside."""
    if not os.path.exists(TRADES_F):
        return None
    arch = os.path.join(STATE, "archive")
    os.makedirs(arch, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = os.path.join(arch, f"trades_{stamp}_{reason}.jsonl")
    os.replace(TRADES_F, dest)
    return dest


def all_trades():
    try:
        with open(TRADES_F, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]
    except OSError:
        return []


def stats(trades):
    settled = [t for t in trades if t["result"] in ("WIN", "LOSS")]
    if not settled:
        return None
    wins = [t for t in settled if t["result"] == "WIN"]
    acc = len(wins) / len(settled)
    pays = [t.get("payout") for t in settled
            if isinstance(t.get("payout"), (int, float)) and t.get("payout")]
    avg_pay = (sum(pays) / len(pays)) if pays else PAYOUT
    breakeven = 1 / (1 + avg_pay)
    return {"settled": len(settled), "wins": len(wins), "accuracy": acc,
            "pnl": sum(t["pnl"] for t in settled),
            "breakeven_needed": breakeven, "edge": acc - breakeven,
            "ties": len(trades) - len(settled),
            "avg_payout": avg_pay}


def write_summary(trades, open_trades, watching=None):
    s = stats(trades) or {}
    by = {}
    for t in trades:
        if t["result"] not in ("WIN", "LOSS"):
            continue
        k = t["key"]
        b = by.setdefault(k, {"n": 0, "w": 0, "pnl": 0.0})
        b["n"] += 1
        b["w"] += 1 if t["result"] == "WIN" else 0
        b["pnl"] += t["pnl"]
    for b in by.values():
        b["accuracy"] = b["w"] / b["n"] if b["n"] else 0
    # the comparison the whole test exists for: does the pair that survived
    # both halves hold up, while the regime-dependent ones fade?
    tiers = {}
    for t in trades:
        if t["result"] not in ("WIN", "LOSS"):
            continue
        k = t.get("tier", "unknown")
        b = tiers.setdefault(k, {"n": 0, "w": 0, "pnl": 0.0})
        b["n"] += 1
        b["w"] += 1 if t["result"] == "WIN" else 0
        b["pnl"] += t["pnl"]
    for b in tiers.values():
        b["accuracy"] = b["w"] / b["n"] if b["n"] else 0
    # --- when does this actually make money? ---
    # Sliced by the UTC hour the trade was DECIDED, plus coarser sessions.
    # Nothing is filtered by hour: the bot trades around the clock and this
    # measures which hours earn their place. Bucket counts are reported so
    # a thin hour cannot masquerade as a finding.
    hours, sessions = {}, {}
    for t in trades:
        if t["result"] not in ("WIN", "LOSS"):
            continue
        h = utc(t["decided_at"]).hour
        for bucket, k in ((hours, str(h)), (sessions, session_of(h))):
            b = bucket.setdefault(k, {"n": 0, "w": 0, "pnl": 0.0})
            b["n"] += 1
            b["w"] += 1 if t["result"] == "WIN" else 0
            b["pnl"] += t["pnl"]
    for bucket in (hours, sessions):
        for b in bucket.values():
            b["accuracy"] = b["w"] / b["n"] if b["n"] else 0

    # what latency is costing: how often the delay between candle close
    # and actual fill turned a winner into a loser, or vice versa
    lag = {"n": 0, "flipped": 0, "avg_lag_ms": 0, "ideal_wins": 0,
           "real_wins": 0}
    lags = []
    for t in trades:
        if t["result"] not in ("WIN", "LOSS"):
            continue
        # only trades recorded WITH latency fields can be compared. Older
        # records have no ideal_result, and counting them as losses would
        # invent a latency cost that was never measured.
        if "ideal_result" not in t:
            continue
        lag["n"] += 1
        lag["flipped"] += 1 if t.get("lag_flipped") else 0
        lag["ideal_wins"] += 1 if t["ideal_result"] == "WIN" else 0
        lag["real_wins"] += 1 if t["result"] == "WIN" else 0
        if t.get("detect_lag_ms") is not None:
            lags.append(t["detect_lag_ms"])
    if lags:
        lag["avg_lag_ms"] = round(sum(lags) / len(lags))
        lag["max_lag_ms"] = max(lags)
    if lag["n"]:
        lag["ideal_accuracy"] = lag["ideal_wins"] / lag["n"]
        lag["real_accuracy"] = lag["real_wins"] / lag["n"]
        lag["cost"] = lag["ideal_accuracy"] - lag["real_accuracy"]

    payout = (s.get("avg_payout") if isinstance(s.get("avg_payout"), (int, float))
              else PAYOUT)
    out = {"updated": int(time.time() * 1000), "payout": payout,
           "stake": STAKE, "overall": s, "by_market": by,
           "by_tier": tiers, "by_hour": hours, "by_session": sessions,
           "latency": lag, "open": open_trades,
           # a heartbeat plus the live RSI of everything watched, so an
           # idle dashboard is visibly different from a dead one
           "watching": watching or []}
    tmp = SUMMARY_F + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    # On Windows os.replace fails outright if the dashboard happens to have
    # the file open for reading, and at a 1s poll that collision is common.
    # Retry briefly; a summary is a view of the history, never the record
    # itself, so skipping one write loses nothing.
    for attempt in range(6):
        try:
            os.replace(tmp, SUMMARY_F)
            break
        except PermissionError:
            time.sleep(0.05 * (attempt + 1))
    return s


def settle_due(m, open_trades):
    """Settle every trade whose expiry has passed. Returns the ones still
    open. A trade that cannot be settled yet (no data) is kept, never
    guessed at."""
    still = []
    for t in open_trades:
        if time.time() * 1000 < t["expiry_at"]:
            still.append(t)
            continue
        c = m.candles(t["symbol"], n=12, timeframe=t["timeframe"])
        if not c:
            still.append(t)
            continue
        bar = next((x for x in c if x["close_time"] >= t["expiry_at"]), None)
        if bar is None:
            still.append(t)
            continue
        settle = bar["close"]
        # settle on what we could actually have been filled at
        basis = (t.get("entry_price") if SETTLE_ON_LIVE_ENTRY
                 else t["decision_price"]) or t["decision_price"]
        move = settle - basis
        if move == 0:
            result, pnl = "TIE", 0.0
        elif (move > 0) == (t["direction"] == "CALL"):
            pay = t.get("payout")
            if not isinstance(pay, (int, float)) or not pay:
                pay = payout_for(t["symbol"])
            result, pnl = "WIN", STAKE * float(pay)
        else:
            result, pnl = "LOSS", -STAKE
        rec = dict(t)
        # what the same trade would have returned at an instant fill on the
        # candle close -- the difference is what latency actually costs
        ideal_move = settle - t["decision_price"]
        ideal_win = (ideal_move != 0 and
                     (ideal_move > 0) == (t["direction"] == "CALL"))
        pay = rec.get("payout")
        if not isinstance(pay, (int, float)) or not pay:
            pay = payout_for(t["symbol"])
        rec.update({"settle_price": settle, "settled_at": bar["close_time"],
                    "move": move, "result": result, "pnl": pnl,
                    # payout is fixed at OPEN in real trading; keep that value
                    # for both P&L and the reported hurdle.
                    "payout": float(pay),
                    "hurdle": (1.0 / (1.0 + float(pay))) if pay else hurdle_for(t["symbol"]),
                    "stake": STAKE,
                    "settled_on": basis,
                    "ideal_result": "WIN" if ideal_win else "LOSS",
                    "lag_flipped": (("WIN" if ideal_win else "LOSS")
                                    != result)})
        append_trade(rec)
        flip = "  <- LAG FLIPPED IT" if rec["lag_flipped"] else ""
        print(f"{utc(bar['close_time']):%H:%M:%S} SETTLE {t['symbol']:7s} "
              f"{t['direction']:4s} {basis:.5f} -> {settle:.5f}  "
              f"{result:4s} {pnl:+6.2f}  "
              f"(lag {t.get('detect_lag_ms', 0)}ms){flip}")
    return still


class ClockCheck:
    """Compare this laptop's clock with the broker's.

    Every 15s read a EURUSD tick. now - tick_time is never below the true
    clock error and is close to it whenever the tick is fresh, so the
    smallest value over two minutes estimates the error. Over 5 seconds
    either way is reported here and in state/clock.json, where the
    supervisor raises a Windows notification. Trading stays safe either
    way, because entry lateness already takes the later of both clocks.
    """
    EVERY_S, WINDOW_S, LIMIT_MS = 15, 120, 5000

    def __init__(self):
        self.samples, self.last, self.warned = [], 0.0, 0.0

    def sample(self, m):
        now = time.time()
        if now - self.last < self.EVERY_S:
            return
        self.last = now
        try:
            bk = m.book("EURUSD")
        except Exception:
            bk = None
        if not bk or not bk.get("tick_msc"):
            return
        self.samples.append((now, now * 1000 - bk["tick_msc"]))
        self.samples = [x for x in self.samples
                        if now - x[0] <= self.WINDOW_S]
        skew = min(v for _, v in self.samples)
        bad = abs(skew) > self.LIMIT_MS
        try:
            with open(os.path.join(STATE, "clock.json"), "w",
                      encoding="utf-8") as f:
                json.dump({"updated": int(now), "skew_ms": int(skew),
                           "bad": bad}, f)
        except OSError:
            pass
        if bad and now - self.warned > 300:
            self.warned = now
            way = "AHEAD of" if skew > 0 else "BEHIND"
            print(f"  !! this PC's clock is {abs(skew)/1000:.0f}s {way} the "
                  f"broker. Fix it: Settings > Time & language > Sync now.",
                  flush=True)


def main():
    os.makedirs(STATE, exist_ok=True)
    m = MT5Mirror()
    if not m.connect():
        print(f"broker not connected: {m.reason}")
        return
    strat_id = (strategy_fingerprint() if strategy_fingerprint else None)
    put_only = bool(EXPERIMENT and getattr(EXPERIMENT, "put_only", False))
    strat_ver = (getattr(EXPERIMENT, "strategy_version", None)
                 if EXPERIMENT is not None else None)

    # In experiment mode, avoid silently mixing incompatible rules in one file.
    if put_only and strat_id:
        meta_f = os.path.join(STATE, "strategy.json")
        prior = None
        try:
            with open(meta_f, encoding="utf-8") as fh:
                prior = json.load(fh)
        except (OSError, ValueError):
            prior = None
        if prior and prior.get("strategy_id") and prior.get("strategy_id") != strat_id:
            archived = archive_state("strategy_change")
            save_open([])
            print(f"strategy changed ({prior.get('strategy_id')} -> {strat_id}); "
                  f"archived history to {archived}", flush=True)
        try:
            with open(meta_f, "w", encoding="utf-8") as fh:
                json.dump({"strategy_id": strat_id,
                           "strategy_version": strat_ver,
                           "put_only": True,
                           "updated_ms": int(time.time() * 1000)}, fh, indent=1)
        except OSError:
            pass
    strategies = [(w, RsiFade(expiry_bars=w["expiry_bars"]))
                  for w in WATCHLIST]
    print(f"paper simulator - {len(strategies)} market/expiry combos, "
          f"stake ${STAKE:.0f} (flat), "
          f"payout varies per instrument/hour (paper uses per-trade payout), "
          f"fallback {PAYOUT:.0%}")
    for w, _ in strategies:
        print(f"  {w.get('tier','?'):17s} {w['symbol']:7s} "
              f"{w['timeframe']:3s} expiry {w['expiry_bars']} bars "
              f"(screened train {w.get('train',0):.1%} / "
              f"test {w.get('test',0):.1%})")
    print(f"trading hours: {TRADE_FROM_HOUR:02d}:00-{TRADE_TO_HOUR:02d}:00 "
          f"UTC only ({TRADE_TO_HOUR - TRADE_FROM_HOUR}h open, "
          f"{24 - (TRADE_TO_HOUR - TRADE_FROM_HOUR)}h closed)")
    print("NO orders are placed anywhere. Settling on broker prices.\n")
    if put_only:
        print(f"PUT-ONLY mode enabled. strategy_id={strat_id} version={strat_ver}\n",
              flush=True)

    open_trades = load_open()
    if open_trades:
        print(f"resumed {len(open_trades)} open paper trades\n")
    last_seen = {}
    next_due = {}        # key -> ms timestamp the next bar closes
    last_watch = {}      # key -> last computed watch row, for idle loops
    last_report = 0
    errs = 0

    started_ms = time.time() * 1000
    clock = ClockCheck()
    while True:
        loop_start = time.time()
        heartbeat()
        clock.sample(m)
        try:
            open_trades = settle_due(m, open_trades)

            watching = []
            now_s = time.time()
            for w, strat in strategies:
                key = f"{w['symbol']}/{w['timeframe']}/{w['expiry_bars']}"
                # only reach for candles when the next bar is actually due.
                # between closes there is nothing to decide, so hammering
                # the terminal adds latency instead of removing it.
                due = next_due.get(key)
                if due is not None and now_s * 1000 < due:
                    watching.append(last_watch.get(key) or
                                    {"key": key, "tier": w.get("tier", "?"),
                                     "rsi": None, "state": "waiting"})
                    continue
                c = m.candles(w["symbol"], n=strat.min_candles + 20,
                              timeframe=w["timeframe"])
                if not c:
                    watching.append({"key": key, "tier": w.get("tier", "?"),
                                     "rsi": None, "state": "no data"})
                    continue
                # The next bar closes one bar-length later. Take that
                # length from the TIMEFRAME, never by measuring the last
                # candle: the first bar after a weekend spans the gap, so
                # close_time - open_time comes back as ~2 days, next_due is
                # set two days out, and the pair is silently skipped for a
                # whole trading session. That cost every trade on Monday
                # 2026-09-21 -- the bot sat alive and idle for 24 hours
                # with no error, and only a restart cleared it.
                _bar_ms = TF_MS.get(w["timeframe"])
                if _bar_ms is None:
                    _bar_ms = max(60_000, min(
                        c[-1]["close_time"] - c[-1]["open_time"], 3_600_000))
                next_due[key] = c[-1]["close_time"] + _bar_ms
                # A bar that closed long ago means the feed is behind (or we
                # just came back from a gap); do not wait on a stale clock.
                if now_s * 1000 - c[-1]["close_time"] > 3 * _bar_ms:
                    next_due[key] = 0
                _cl = [x["close"] for x in c]
                _r = rsi(_cl[-70:])
                _w = {
                    "key": key, "tier": w.get("tier", "?"),
                    "rsi": round(_r, 1) if _r is not None else None,
                    "bar_closed": c[-1]["close_time"],
                    "state": ("CALL zone" if _r is not None and _r < 30 else
                              ("PUT zone" if _r is not None and _r > 70
                               else "waiting"))}
                last_watch[key] = _w
                watching.append(_w)
                newest = c[-1]["close_time"]
                if last_seen.get(key) == newest:
                    continue                      # no new closed candle
                last_seen[key] = newest
                if any(o["key"] == key for o in open_trades):
                    continue                      # one at a time per combo
                sig = strat.signal(c)
                if not sig:
                    continue
                if put_only and sig.get("direction") != "PUT":
                    continue
                # 21:00-07:00 UTC is closed -- see the note in signals.py.
                # Gated on the hour the signal was DECIDED, which is the
                # hour every analysis buckets by, so the filter and the
                # reporting agree.
                if not hour_open(utc(sig["decided_at"]).hour):
                    continue
                # Only simulate what could actually have been placed on
                # Quotex at this moment. The payout table moves through the
                # session -- the same pair pays 57% at 02:00 UTC and 91% at
                # 12:00 -- so an instrument drops out when its return falls
                # below the floor rather than being scored at a rate that
                # was not on offer.
                if not payout_open(w["symbol"]):
                    continue
                # Act at the bar close or not at all (signals.py, ENTRY
                # TIMING). A bar that closed before this process started was
                # never watched live, so it is never traded: that is how a
                # freshly started bot used to buy a minute-old signal.
                bar_close = c[-1]["close_time"]
                if bar_close < started_ms:
                    print(f"{utc(bar_close):%H:%M:%S} SKIP   "
                          f"{w['symbol']:7s} {sig['direction']:4s} -- bar "
                          f"closed before the bot started, not a live signal",
                          flush=True)
                    continue
                bk = m.book(w["symbol"])
                now_ms = int(time.time() * 1000)
                late_ms = signal_lateness_ms(
                    now_ms, bar_close, (bk or {}).get("tick_msc"))
                if late_ms > MAX_ENTRY_LATE_MS:
                    print(f"{utc(bar_close):%H:%M:%S} SKIP   "
                          f"{w['symbol']:7s} {sig['direction']:4s} -- "
                          f"{late_ms/1000:.1f}s after the bar closed "
                          f"(limit {MAX_ENTRY_LATE_MS/1000:.0f}s), "
                          f"only trades at the signal", flush=True)
                    continue
                if bk:
                    # Enter on the BID, because settlement uses a candle
                    # close and MT5 builds candles from BID prices
                    # (measured: close - bid = 0.00 on every pair, while
                    # mid - close = +0.4 to +0.65 pips, i.e. half the
                    # spread). Entering at the mid and settling on a
                    # bid-based close builds a permanent -half-spread into
                    # every trade: it starved CALL to 29% and gifted PUT
                    # 77% across 235 trades, which looked like a strategy
                    # result and was pure accounting.
                    live = bk["bid"]
                    spread = bk["ask"] - bk["bid"]
                    mid = (bk["bid"] + bk["ask"]) / 2.0
                else:
                    live = sig["decision_price"]
                    spread = None
                    mid = sig["decision_price"]
                lag_ms = now_ms - sig["decided_at"]
                # Where the signal sits relative to the prior 4-hour zone.
                # Recorded on EVERY trade; only the Quotex mirror acts on
                # it, so trades it skips stay in this record and the filter
                # can be judged on them. A failed fetch records None, which
                # the mirror treats as "no filter", never as a skip.
                zone_d = None
                try:
                    zc = m.candles(w["symbol"],
                                   n=ZONE_LOOKBACK + ZONE_ATR + 30,
                                   timeframe=w["timeframe"])
                    zone_d = zone_distance(zc, sig["direction"],
                                           sig["decided_at"], _bar_ms)
                except Exception:
                    zone_d = None
                sig.update({"key": key, "symbol": w["symbol"],
                            "timeframe": w["timeframe"],
                            "expiry_bars": w["expiry_bars"],
                            "tier": w.get("tier", "unknown"),
                            "entry_price": live,
                            "detect_lag_ms": lag_ms,
                            "quoted_spread": spread,
                            "quoted_mid": mid,
                            "fill_model": "bid_matches_candle_basis",
                            "slippage": live - sig["decision_price"],
                            "zone_d": zone_d,
                            "on_zone": on_zone(zone_d),
                            # payout offered at OPEN time (fixed for a real order)
                            "payout": payout_for(w["symbol"]),
                            "hurdle": hurdle_for(w["symbol"]),
                            # for the mirror: how late at open (broker-safe)
                            # and when, on THIS machine's clock, it opened
                            "late_ms": int(late_ms),
                            "opened_local_ms": now_ms,
                            "strategy_id": strat_id,
                            "strategy_version": strat_ver,
                            "put_only": put_only})
                open_trades.append(sig)
                print(f"{utc(sig['decided_at']):%H:%M:%S} OPEN   "
                      f"{w['symbol']:7s} {sig['direction']:4s} @ "
                      f"{sig['decision_price']:.5f}  rsi {sig['rsi']:5.1f}  "
                      f"expires {utc(sig['expiry_at']):%H:%M:%S}"
                      f"{'  ON ZONE' if sig['on_zone'] else ''}")

            save_open(open_trades)
            s = write_summary(all_trades(), open_trades, watching)
            if s and time.time() - last_report > 900:
                last_report = time.time()
                print(f"  --- {s['settled']} settled | accuracy "
                      f"{s['accuracy']:.1%} (need "
                      f"{s['breakeven_needed']:.1%}) | P&L ${s['pnl']:+.2f} "
                      f"| {len(open_trades)} open")
            errs = 0
        except Exception as e:
            errs += 1
            traceback.print_exc()
            print(f"loop error #{errs} (skipped, nothing faked): {e!r}",
                  flush=True)
            # A dead terminal link would otherwise spin silently forever.
            # Reconnect rather than keep polling a socket that is gone.
            if errs in (5, 25, 125):
                print(f"  {errs} consecutive errors - reconnecting broker",
                      flush=True)
                try:
                    m.connect()
                except Exception as ce:
                    print(f"  reconnect failed: {ce!r}", flush=True)
        # Sleep until just BEFORE the next bar closes, then poll tightly
        # through the close.
        #
        # A flat one-second sleep discovers a closed bar half a second late
        # on average, which is exactly what the record showed: median 564ms,
        # mean 716ms. But next_due already holds the precise millisecond each
        # bar closes, so waiting on the clock instead of guessing costs
        # nothing and removes most of the delay. Tight polling is confined to
        # the ~400ms window around a close, so the terminal is not hammered
        # the rest of the time.
        now_ms = time.time() * 1000
        pending = [d for d in next_due.values() if d > now_ms]
        if pending:
            gap_ms = min(pending) - now_ms
            if gap_ms <= 400:
                nap = 0.04                       # through the close
            else:
                nap = min((gap_ms - 250) / 1000.0, POLL_SECONDS)
        else:
            # nothing scheduled (startup, or a pair with no data yet)
            nap = 0.2
        elapsed = time.time() - loop_start
        time.sleep(max(0.02, nap - elapsed))


if __name__ == "__main__":
    main()
