"""Binary-option signal engine.

One rule, chosen because it was the only thing that cleared the payout
hurdle out of sample: fade RSI(14) extremes on short horizons.

    RSI < 30  -> CALL  (expect price higher at expiry)
    RSI > 70  -> PUT   (expect price lower at expiry)
    otherwise -> no trade

Why this and nothing else: a binary trade pays P on a win and takes 1.0 on
a loss, so breakeven accuracy is 1/(1+P) -- 55.6% at an 80% payout, 52.1%
at 92%. There is no "let winners run"; the payout is capped. Out-of-sample
testing on 2026 data put this rule at 56-58% on EURUSD and GBPUSD with
3-15 minute expiries, and at 51-53% on gold, which is why gold is excluded.

Everything here is deliberately simple and inspectable. The point of this
module is to generate a signal and a timestamp -- nothing about it should
require trust.
"""
import datetime as dt
import os
import sys

try:
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, ROOT)
    from bot_config import STRATEGY
except Exception:  # pragma: no cover
    STRATEGY = None


def rsi_series(closes, period=14):
    """Wilder's RSI for every bar. Returns a list aligned to `closes`,
    with None where there is not enough history yet."""
    out = [None] * len(closes)
    if len(closes) < period + 1:
        return out
    gain = loss = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        gain += max(d, 0.0)
        loss += max(-d, 0.0)
    ag, al = gain / period, loss / period
    out[period] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(period + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (period - 1) + max(d, 0.0)) / period
        al = (al * (period - 1) + max(-d, 0.0)) / period
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def rsi(closes, period=14):
    s = rsi_series(closes, period)
    return s[-1] if s else None


class RsiFade:
    """The live rule. Evaluated on CLOSED candles only."""

    name = "rsi_fade"

    def __init__(self, period=14, lo=30.0, hi=70.0, expiry_bars=5):
        # Default ctor args are kept for readability, but when untouched we
        # source them from the central config so paper, mirror and analysis
        # cannot drift.
        if STRATEGY is not None:
            if period == 14:
                period = STRATEGY.rsi_period
            if lo == 30.0:
                lo = STRATEGY.rsi_lo
            if hi == 70.0:
                hi = STRATEGY.rsi_hi
        self.period = period
        self.lo = lo
        self.hi = hi
        self.expiry_bars = expiry_bars
        self.min_candles = period * 5 + 10

    def signal(self, candles):
        """Returns a dict describing the trade, or None for no trade.

        The dict carries everything needed to audit the decision later:
        the RSI that triggered it, the price at decision time, and when the
        option would expire.
        """
        if len(candles) < self.min_candles:
            return None
        closes = [c["close"] for c in candles]
        r = rsi(closes[-(self.period * 5):], self.period)
        if r is None:
            return None
        if r < self.lo:
            direction = "CALL"
        elif r > self.hi:
            direction = "PUT"
        else:
            return None
        last = candles[-1]
        bar_ms = last["close_time"] - last["open_time"]
        return {
            "direction": direction,
            "rsi": round(r, 2),
            "decided_at": last["close_time"],
            "decision_price": last["close"],
            "expiry_at": last["close_time"] + self.expiry_bars * bar_ms,
            "expiry_bars": self.expiry_bars,
        }


# ---------------------------------------------------------------- watchlist
# Screened 26 pairs x 3 setups = 78 combinations on 2026 data, split 65/35.
#
# The result that matters: only ONE combination cleared the 55.6% hurdle in
# BOTH halves. Twelve cleared the test half only -- and almost always with
# test well ABOVE train (USDCHF went 50.3% -> 57.4%). That shape is not an
# edge revealing itself; it is the recent period being unusually
# mean-reverting, which lifts every pair at once.
#
# So the watchlist carries a tier on every entry:
#   "validated"        cleared both halves -- a real candidate
#   "regime_dependent" cleared the recent half only -- kept so that forward
#                      results tell us whether the mean-reverting regime
#                      persists or ends. Expect these to collapse first.
#
# Nothing here is evidence of profit. It is a list of things being measured.

# PAYOUT = 80%. A win returns 0.80, a loss costs 1.00, so breakeven
# accuracy is 1/1.80 = 55.56%. That is 3.47 points harder than the 92% this
# was previously scored at, and the difference is not cosmetic: the whole
# record ran 53.76%, which clears 52.08% and fails 55.56%.
PAYOUT = STRATEGY.payout_fallback if STRATEGY is not None else 0.80
HURDLE = 1.0 / (1.0 + PAYOUT)


# Quotex pays per instrument and per hour, not a flat rate. Scoring every
# trade at a fixed 0.80 understated EURJPY by eleven points of payout and
# three points of required accuracy. If the live table is readable, use it;
# if it is stale or missing, fall back to the configured PAYOUT rather than
# guessing, and say so by returning the fallback consistently.
try:
    import qxpayouts
except ImportError:
    qxpayouts = None


def payout_for(symbol):
    if qxpayouts is not None:
        # Granted, not table: a 5-minute contract pays ~3 points more than
        # the table shows, and scoring at the table understated every win.
        pct = (qxpayouts.granted_pct_gate(symbol)
               if hasattr(qxpayouts, "granted_pct_gate")
               else qxpayouts.granted_pct(symbol))
        if pct:
            return pct / 100.0
    return PAYOUT


def hurdle_for(symbol):
    return 1.0 / (1.0 + payout_for(symbol))


def payout_open(symbol):
    """Is this instrument worth simulating right now?

    The record only means something if every row could actually have been
    placed on Quotex. That rules out two things a flat watchlist cannot:
    instruments Quotex lists only as OTC, and instruments whose payout has
    dropped below the floor for this part of the session. Both would
    otherwise be scored at an 80% that was never on offer.

    With no payout table at all this returns True, so the simulator still
    runs on the configured PAYOUT instead of falling silent.
    """
    if qxpayouts is None:
        return True
    if not qxpayouts.payouts():
        return True
    floor = STRATEGY.min_payout_pct if STRATEGY is not None else qxpayouts.MIN_PAYOUT_PCT
    return qxpayouts.tradeable(symbol, floor=floor)

# --- SUPPORT / RESISTANCE ZONE ----------------------------------------
# Measured 2026-10-05 (sr_test.py, 4,079 trades, every one aligned to its
# bar): signals that fire RIGHT ON a prior zone are the worst trades this
# strategy takes -- 47.4% with a 60-bar zone, 43.8% with a 240-bar zone,
# below 50% in all four halves. Price that has fallen onto a prior low
# tends to push through it rather than bounce, so the fade loses. Breaking
# THROUGH the zone did not hurt (54.2% vs 50.9%).
#
# On the current setup (22 pairs, 12-21 UTC, 90% payout) skipping on-zone
# signals took 2,027 trades to 1,919, accuracy 54.76% -> 55.34%, P&L
# +$820 -> +$988, better in both halves. The 108 skipped won 44.4%.
#
# Recorded on every trade (zone_d, on_zone) for analysis only. Nothing acts
# on it: zone signals are traded like any other. Skipping them (2026-10-05)
# and reversing them (2026-10-06) were both tried and removed.
ZONE_LOOKBACK = STRATEGY.zone_lookback if STRATEGY is not None else 240
ZONE_SKIP = STRATEGY.zone_skip if STRATEGY is not None else 5
ZONE_ATR = STRATEGY.zone_atr if STRATEGY is not None else 14
ZONE_BAND = STRATEGY.zone_band if STRATEGY is not None else 0.25


def zone_distance(candles, direction, decided_at, bar_ms=60_000,
                  lookback=ZONE_LOOKBACK, skip=ZONE_SKIP, atr_n=ZONE_ATR):
    """Distance from the signal close to the prior zone, in ATRs.

    CALL: (close - lowest low)  / ATR    PUT: (highest high - close) / ATR
    > 0 zone not reached yet, ~0 on the zone, < 0 broke through it.

    The signal bar is FOUND by its open time (decided_at - bar_ms), never
    assumed to be the last candle, because the candle list can lag or
    lead by a bar. None when that bar or enough history is missing --
    an unknown distance must not be invented, and the mirror treats None
    as 'no filter' rather than as a skip.
    """
    if not candles or direction not in ("CALL", "PUT"):
        return None
    want = int(decided_at) - int(bar_ms)
    i = None
    for k in range(len(candles) - 1, -1, -1):
        if candles[k].get("open_time") == want:
            i = k
            break
    if i is None or i - lookback < atr_n + 1 or i - skip <= i - lookback:
        return None
    tr = []
    for k in range(i - atr_n + 1, i + 1):
        h, lo, pc = (candles[k]["high"], candles[k]["low"],
                     candles[k - 1]["close"])
        tr.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    atr_v = sum(tr) / atr_n
    if atr_v <= 0:
        return None
    window = candles[i - lookback:i - skip]
    close = candles[i]["close"]
    if direction == "CALL":
        d = (close - min(c["low"] for c in window)) / atr_v
    else:
        d = (max(c["high"] for c in window) - close) / atr_v
    return round(d, 4)


def on_zone(d):
    """True when a signal fired on the zone. None (unknown) is never on it."""
    return d is not None and -ZONE_BAND <= d < ZONE_BAND



# --- TRADING HOURS ---------------------------------------------------
# 12:00-16:00 UTC -- the London/New York OVERLAP only.
# In Pakistan time that is 5:00 PM to 9:00 PM.
#
# Measured at the real 80% payout (breakeven 55.56%) over 1,966 trades:
#
#     Overlap 12-16    778   58.87%   z +1.85   +$464   130/day
#     NY      16-21   1188   54.97%   z -0.41   -$126   198/day
#     both            1966   56.51%   z +0.85   +$338   328/day
#
# New York is below breakeven at 80%, so including it DILUTES the signal:
# the blend drops from 58.87% to 56.51%. Cutting it improves accuracy, P&L
# and -- unusually -- time to significance, because adding trades with a
# negative edge makes the estimate worse, not better. Overlap alone needs
# ~911 trades for z=2, roughly 7 trading days at 130/day.
#
# Worst single hour was 16:00 UTC (9 PM Pakistan) at z -2.53, -$418 on its
# own. That is the New York open, when a mean-reversion rule gets run over
# by the volatility spike. Dropping NY removes it.
#
# Still found by LOOKING at this data. It has to hold forward to count.
# 2026-10-05: widened from 12-16 to 12-21 UTC to cover the New York
# session as well as the overlap. In Pakistan time, 5pm to 2am.
#
# NY was cut in September on the whole-signal numbers, where it looked
# slightly worse than the overlap (54.15% vs 54.77%). Restricting to
# strong signals (RSI 6+ beyond the threshold) inverts that, and more
# importantly inverts which one SURVIVES a train/test split:
#
#     Overlap 12-16   195 trades   69.2% train -> 52.3% test
#     NY      16-21   192 trades   57.5% train -> 58.7% test
#
# The overlap's edge decayed to the hurdle; NY's held. That is the
# signature worth trading, so both are open rather than swapping one for
# the other -- NY is the better of two weak results, not a proven one.
#
# Asian (00-07) and Late (21-24) stay shut: 36% and 35.7%, and real pairs
# pay a median 35% at 02:00 UTC, which loses at any plausible win rate.
#
# The payout gate does the real protecting here. We have never sampled
# Quotex payouts between 16:00 and 21:00, so if NY pays badly, payout_open
# simply refuses those hours and nothing is placed. Widening the window
# costs nothing it does not earn.
TRADE_FROM_HOUR = STRATEGY.trade_from_hour if STRATEGY is not None else 12
TRADE_TO_HOUR = STRATEGY.trade_to_hour if STRATEGY is not None else 21


def hour_open(utc_hour):
    """True if the bot should take a signal decided in this UTC hour."""
    return TRADE_FROM_HOUR <= utc_hour < TRADE_TO_HOUR


# --- WATCHLIST -------------------------------------------------------
#
# Membership is now decided by ONE rule: Quotex offers it as a real,
# non-OTC instrument, and MetaTrader can price it. Nothing else.
#
# The previous list was assembled for statistical power and had drifted
# badly away from what could actually be traded. Nine of its 29 entries --
# CADCHF, NZDUSD, NZDJPY, NZDCHF, NZDCAD, AUDNZD, BTCUSD, ETHUSD, USDZAR --
# exist on Quotex ONLY as OTC, and OTC was measured to be a random walk.
# Roughly a third of the record was therefore accumulating on instruments
# that could never be traded on the terms being simulated. Meanwhile GBPJPY
# was being paid 84% and was not in the list at all.
#
# The 8 stock indices Quotex lists (FTSE 100, Nikkei 225, CAC 40, ...) are
# absent because this Exness account cannot price them, so there is no
# settlement source. Gold and silver are in.
#
# Whether a listed instrument is actually traded at any moment is a
# separate question, answered by payout_open() against the live payout
# table: at 02:00 UTC these same pairs pay 30-57% and nothing qualifies.
# 25 pairs, chosen for SPREAD and liquidity, not for past performance.
# The point is statistical power, not stock-picking: the open question is
# whether the active hours carry a real edge, and at +1.56 points that
# needs ~4,000 trades. Five pairs would take 117 days to answer it; this
# many takes about 23. Picking pairs on past results is what made 59 OTC
# pairs look selectable when the bottom five went on to beat the top ten.
#
# All 1m bars with a 5-bar expiry -- the setup that produces the most
# signals per day, which is again about power.
WATCHLIST = list(getattr(STRATEGY, "watchlist", ())) if STRATEGY is not None else [
    {"symbol": "AUDCAD", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "AUDCHF", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "AUDJPY", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "AUDUSD", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "CADJPY", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "CHFJPY", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "EURAUD", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "EURCAD", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "EURCHF", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "EURGBP", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "EURJPY", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "EURUSD", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "GBPAUD", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "GBPCAD", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "GBPCHF", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "GBPJPY", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "GBPUSD", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "USDCAD", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "USDCHF", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "USDJPY", "timeframe": "1m", "expiry_bars": 5,
     "tier": "major"},
    {"symbol": "XAGUSD", "timeframe": "1m", "expiry_bars": 5,
     "tier": "metal"},
    {"symbol": "XAUUSD", "timeframe": "1m", "expiry_bars": 5,
     "tier": "metal"},
]

# --- ENTRY TIMING -------------------------------------------------------
# A trade is placed at the moment its bar closes, or not at all.
#
# Until 2026-10-07 a signal was accepted up to one whole bar (60s) late, and
# on startup the bot acted on the last bar that had ALREADY closed. Started
# at 12:03 on a second laptop, it bought USDJPY at 12:03:03 on the bar that
# closed at 12:02:00 (RSI 26.5) -- the 12:03 bar's RSI was 38.5, no signal.
# Normal detection is 15-300ms, so 3 seconds is generous for a live signal
# and rules out anything stale.
#
# Lateness is measured on two clocks and the LATER wins: the laptop's, and
# the broker's own tick time. A laptop whose clock runs behind would
# otherwise make an old signal look fresh and let it through.
MAX_ENTRY_LATE_MS = STRATEGY.max_entry_late_ms if STRATEGY is not None else 3000


def signal_lateness_ms(now_ms, bar_close_ms, tick_msc=None):
    """How late acting now would be, in ms, by the less forgiving clock."""
    local = now_ms - bar_close_ms
    broker = (tick_msc - bar_close_ms) if tick_msc else 0
    return max(local, broker, 0)
