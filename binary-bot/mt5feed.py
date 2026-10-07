"""Read-only MetaTrader 5 price feed for the paper bot.

Prices, candles and symbol lookup. Nothing here can place, modify or close
an order: the paper bot only reads the market and settles its trades on
the broker's own candle closes.

These four methods were taken unchanged from an earlier project's broker
adapter, which also traded. Only the read-only part is kept, so this repo
carries no order-placing MetaTrader code.

Connecting: if mt5_credentials.json sits next to this file it is used
(see mt5_credentials.example.json); otherwise the feed attaches to whatever
account the running MT5 terminal is logged into. Either way it refuses a
non-demo account, since this whole project is demo only.
"""
import json
import os
import time

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

# Our symbol -> the broker's base name. Exness adds a suffix (EURUSD ->
# EURUSDm), which resolve() finds by search, so most symbols need no entry.
SYMBOL_MAP = {"XAUUSD": "XAUUSD", "XAGUSD": "XAGUSD"}

CREDS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "mt5_credentials.json")

TF = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800,
      "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400}


class MT5Feed:
    def __init__(self):
        self.enabled = False
        self.reason = "not connected yet"
        self.account = None
        self._symbols = {}    # our symbol -> broker symbol (or None)

    def connect(self):
        if mt5 is None:
            self.reason = "MetaTrader5 package not installed (pip install MetaTrader5)"
            return False
        kwargs = {}
        try:
            with open(CREDS_PATH, encoding="utf-8") as f:
                creds = json.load(f)
            if creds.get("login"):
                kwargs = {"login": int(creds["login"]),
                          "password": str(creds.get("password", "")),
                          "server": str(creds.get("server", ""))}
        except OSError:
            pass                      # no file: attach to the open terminal
        except ValueError:
            self.reason = "mt5_credentials.json is not valid JSON"
            return False
        if not mt5.initialize(**kwargs):
            self.reason = f"MT5 connect failed: {mt5.last_error()}"
            return False
        info = mt5.account_info()
        if info is None:
            self.reason = f"MT5 has no logged-in account: {mt5.last_error()}"
            mt5.shutdown()
            return False
        if info.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
            self.reason = (f"account {info.login}@{info.server} is NOT a demo "
                           f"account -- refusing (demo-only project)")
            mt5.shutdown()
            return False
        self.enabled = True
        self.account = f"{info.login} @ {info.server}"
        self.reason = f"reading prices from DEMO {self.account}"
        return True

    def _tick(self, name, tries=5):
        """Select a symbol and wait for a real quote to stream. Freshly
        selected symbols can take a moment; we retry, never guess."""
        for _ in range(tries):
            if mt5.symbol_select(name, True):
                t = mt5.symbol_info_tick(name)
                if t and t.ask > 0 and t.bid > 0:
                    return t
            time.sleep(0.4)
        return None

    def resolve(self, our_symbol):
        """Find the broker's name for our symbol; cache the answer. Try the
        exact name first, then matches ordered shortest-first (EURUSDm beats
        EURUSDmicro), and require a live quote before accepting one."""
        if our_symbol in self._symbols:
            return self._symbols[our_symbol]
        base = SYMBOL_MAP.get(our_symbol, our_symbol)
        candidates = []
        if mt5.symbol_info(base) is not None:
            candidates.append(base)
        hits = sorted((s.name for s in mt5.symbols_get(f"{base}*") or []),
                      key=len)
        candidates += [h for h in hits if h not in candidates]
        found = None
        for name in candidates:
            if self._tick(name):
                found = name
                break
        self._symbols[our_symbol] = found
        return found

    def book(self, our_symbol):
        """Live bid/ask plus the tick's timestamp (server clock)."""
        if not self.enabled:
            return None
        sym = self.resolve(our_symbol)
        if not sym:
            return None
        t = self._tick(sym, tries=2)
        if not t:
            return None
        # tick_msc is the broker's own clock, in ms. The bot uses it to judge
        # how late a signal is without trusting the laptop's clock.
        return {"bid": t.bid, "ask": t.ask, "tick_time": t.time,
                "tick_msc": int(getattr(t, "time_msc", 0) or t.time * 1000)}

    def candles(self, our_symbol, n=120, timeframe="1h"):
        """Candles from the broker, oldest first. The most recent bar is
        dropped because it may still be forming -- decisions are made on
        CLOSED candles only."""
        if not self.enabled:
            return None
        sym = self.resolve(our_symbol)
        if not sym:
            return None
        tf_map = {"1d": mt5.TIMEFRAME_D1, "5m": mt5.TIMEFRAME_M5,
                  "1m": mt5.TIMEFRAME_M1, "4h": mt5.TIMEFRAME_H4,
                  "2h": mt5.TIMEFRAME_H2, "1h": mt5.TIMEFRAME_H1,
                  "30m": mt5.TIMEFRAME_M30, "15m": mt5.TIMEFRAME_M15}
        tf, tf_s = tf_map[timeframe], TF[timeframe]
        info = mt5.symbol_info(sym)
        rates = mt5.copy_rates_from_pos(sym, tf, 0, n)
        if rates is None or len(rates) < 2 or info is None:
            return None
        out = [{
            "open_time": int(r["time"]) * 1000,
            "open": float(r["open"]), "high": float(r["high"]),
            "low": float(r["low"]), "close": float(r["close"]),
            "volume": float(r["tick_volume"]),
            "spread_usd": int(r["spread"]) * info.point,
            "close_time": (int(r["time"]) + tf_s) * 1000,
        } for r in rates]
        out.pop()  # last bar may still be forming
        return out
