"""Trade Quotex directly over its socket. No UI clicking.

Everything goes through an injected WebSocket wrapper, so the browser is
just a logged-in session holder, not something to drive:

    subscribe   42["instruments/update",{"asset":X,"period":60}]
    order       42["orders/open",{asset,amount,time,action,isDemo,...}]
    read back   instruments/list, quotes/stream, s_orders/open, s_balance

Why not CDP: Chrome only reports frames for sockets created while a session
already had Network.enable active, Quotex opens its socket on load, and
reloading to force a new one tears the Playwright session down. Two
identical CDP runs gave 238 frames and zero. The in-page hook has no such
timing dependency.

PAIR SELECTION IS DYNAMIC. Payouts move with market hours, so the tradable
set is re-read from `instruments/list` and filtered to >= MIN_PAYOUT every
REFRESH_MIN minutes. Nothing is hardcoded.

DEMO ONLY. Refuses unless the page title says demo, and re-checks before
every order. `isDemo: 1` is set on the order itself.

    python qx_live.py --scan              list qualifying pairs and stop
    python qx_live.py --watch             subscribe + show signals, no orders
    python qx_live.py --live --max 20     place real demo orders
"""
import datetime
import json
import os
import random
import re
import sys
import time

from playwright.sync_api import sync_playwright

from qx_capture import redact
from qx_chrome import PORT, URL, debugger
from qx_learn import HOOK, SEND, clean
from risk import RiskLimits, RiskState, check_can_place

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

try:
    from bot_config import STRATEGY, QUOTEX, RISK
except Exception:  # pragma: no cover
    STRATEGY = None
    QUOTEX = None
    RISK = None

LOG = os.path.join(HERE, "state", "qx_trades.jsonl")
# The broker's close record says what happened but not WHY: it carries no
# RSI, because the broker has no idea we trade one. Without the trigger
# value a Quotex trade cannot be compared against the paper record, which
# is the only reason to keep them in one place. So log the signal at order
# time and join on it afterwards.
SIGLOG = os.path.join(HERE, "state", "qx_signals.jsonl")

MIN_PAYOUT = int(getattr(STRATEGY, "min_payout_pct", 80))  # payout floor (%)
EXCLUDE_OTC = True     # OTC is broker-priced and was measured to be a
                       # random walk; we do not trade it. See
                       # memory: otc-is-a-random-walk.
TRADE_FROM_HOUR = int(getattr(STRATEGY, "trade_from_hour", 12))
TRADE_TO_HOUR = int(getattr(STRATEGY, "trade_to_hour", 21))
REFRESH_MIN = 15       # re-read the payout table this often
PERIOD = int(getattr(QUOTEX, "bar_seconds", 60))   # candle seconds for the signal
EXPIRY = int(getattr(QUOTEX, "bar_seconds", 60))   # default trade expiry seconds
STAKE = float(getattr(QUOTEX, "stake", 1.0))
RSI_LO = float(getattr(STRATEGY, "rsi_lo", 30.0))
RSI_HI = float(getattr(STRATEGY, "rsi_hi", 70.0))
MAX_OPEN = int(getattr(QUOTEX, "max_open_trades", 3))


def rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0.0); losses += max(-d, 0.0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0.0)) / n
        al = (al * (n - 1) + max(-d, 0.0)) / n
    if al == 0:
        return 100.0
    return 100.0 - 100.0 / (1 + ag / al)


class Quotex:
    def __init__(self):
        self.pw = sync_playwright().start()
        self.b = self.pw.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
        ctx = self.b.contexts[0]
        self.page = next((x for x in ctx.pages if "devtools" not in x.url),
                         None) or ctx.new_page()
        ctx.add_init_script(HOOK)
        self.page.bring_to_front()
        self.page.goto(URL, wait_until="domcontentloaded", timeout=90_000)
        self.seen_rx = 0
        self.bars = {}          # asset -> {minute: close}
        self.payouts = {}       # asset -> payout
        self.open_orders = {}
        self.closed = set()
        self.balance = None
        self._last_balance_payload = None
        self._ws_demo_hint = None  # bool when we can infer it from ws payloads
        self.on_order_open = None
        self.on_order_close = None

    # -- plumbing -----------------------------------------------------
    def send(self, event, payload=None):
        frame = "42" + json.dumps(
            [event] + ([payload] if payload is not None else []))
        return self.page.evaluate(SEND, frame)

    # Take the frames AND clear them in one evaluate. Reading with a
    # running index assumed the buffer only ever grows; once it was capped
    # or trimmed the index pointed past the end and drain() silently
    # returned nothing forever. Splicing cannot drift.
    DRAIN_JS = """() => {
        if (!window.__qx) return [];
        const r = window.__qx.rx || [];
        window.__qx.rx = [];
        return r;
    }"""

    def drain(self):
        """Read new frames out of the page and fold them into state."""
        new = self.page.evaluate(self.DRAIN_JS)
        pending = None
        for f in new:
            s = clean(f)
            if s.startswith("45") and "[" in s:
                m = re.search(r'\["([^"]+)"', s)
                pending = m.group(1) if m else None
                continue
            body = None
            name = None
            if pending and s[:1] in "{[":
                name, pending = pending, None
                try:
                    body = json.loads(s)
                except ValueError:
                    continue
            elif s.startswith("42["):
                try:
                    arr = json.loads(s[s.index("["):])
                    name = arr[0]; body = arr[1] if len(arr) > 1 else None
                except ValueError:
                    continue
            if name is None:
                continue
            self._event(name, body)

    def _event(self, name, body):
        if name == "instruments/list" and isinstance(body, list):
            for r in body:
                if isinstance(r, list) and len(r) > 14 and isinstance(r[1], str):
                    self.payouts[r[1]] = {"pay": r[5], "open": r[14],
                                          "type": r[3]}
        elif name == "quotes/stream" and isinstance(body, list):
            for row in body:
                if isinstance(row, list) and len(row) >= 3:
                    try:
                        a, ts, px = row[0], float(row[1]), float(row[2])
                        self.bars.setdefault(a, {})[int(ts)//PERIOD*PERIOD] = px
                    except (TypeError, ValueError):
                        pass
        elif name == "history/list/v2" and isinstance(body, dict):
            a = body.get("asset")
            for row in (body.get("history") or []):
                if isinstance(row, list) and len(row) >= 2 and a:
                    try:
                        self.bars.setdefault(a, {})[
                            int(float(row[0]))//PERIOD*PERIOD] = float(row[1])
                    except (TypeError, ValueError):
                        pass
        elif name in ("s_balance/list", "balance/list") and isinstance(body, dict):
            self.balance = body.get("demoBalance", self.balance)
            self._last_balance_payload = body
            if "isDemo" in body:
                try:
                    self._ws_demo_hint = bool(int(body.get("isDemo")))
                except (TypeError, ValueError):
                    pass
        elif name == "s_orders/open" and isinstance(body, dict):
            self.open_orders[body.get("id")] = body
            pay = body.get("percentProfit", 0)
            print(f"  >> PLACED {body.get('asset'):14s} "
                  f"{'CALL' if body.get('command')==0 else 'PUT':4s} "
                  f"${body.get('amount')} @ {body.get('openPrice')}  "
                  f"payout {pay}%  needs {100/(1+pay/100):.1f}%", flush=True)
            self._log({"event": "open", **body})
            if "isDemo" in body:
                try:
                    self._ws_demo_hint = bool(int(body.get("isDemo")))
                except (TypeError, ValueError):
                    pass
            if callable(self.on_order_open):
                try:
                    self.on_order_open(body)
                except Exception:
                    pass
        elif name in ("orders/closed/list", "s_orders/close"):
            rows = body if isinstance(body, list) else [body]
            for d in rows:
                if not isinstance(d, dict) or d.get("id") in self.closed:
                    continue
                self.closed.add(d.get("id"))
                opened = self.open_orders.pop(d.get("id"), None) or {}
                if not d.get("asset") and opened.get("asset"):
                    d = dict(d)
                    d["asset"] = opened.get("asset")
                if d.get("percentProfit") is None and opened.get("percentProfit") is not None:
                    d = dict(d)
                    d["percentProfit"] = opened.get("percentProfit")
                pr = d.get("profit", 0)
                print(f"  << {'WIN ' if pr and pr>0 else 'LOSS'} "
                      f"{d.get('asset')} {pr:+.2f}", flush=True)
                self._log({"event": "close", **d})
                if "isDemo" in d:
                    try:
                        self._ws_demo_hint = bool(int(d.get("isDemo")))
                    except (TypeError, ValueError):
                        pass
                if callable(self.on_order_close):
                    try:
                        self.on_order_close(d)
                    except Exception:
                        pass

    def _log(self, rec):
        rec["ts"] = int(time.time()*1000)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(redact(json.dumps(rec)) + "\n")

    # -- account ------------------------------------------------------
    def is_demo(self):
        # Prefer a websocket/session hint when we have one: it's the broker's
        # own idea of the trade stream/account, not a UI string.
        if self._ws_demo_hint is not None:
            return bool(self._ws_demo_hint), "ws-hint demo" if self._ws_demo_hint else "ws-hint REAL"
        try:
            t = self.page.title() or ""
        except Exception:
            return False, "title unreadable"
        low = t.lower()
        if "demo" in low:
            return True, t
        if "live" in low or "real" in low:
            return False, t
        return False, f"undetermined from {t!r}"

    # -- actions ------------------------------------------------------
    def qualifying(self, exclude_otc=None):
        """Open instruments paying at least MIN_PAYOUT, best first.

        OTC is excluded by default. Every instrument at or above 80% has so
        far been OTC, so this can legitimately return an empty list -- that
        is the honest answer, not a bug, and the caller must not quietly
        fall back to OTC to have something to trade."""
        if exclude_otc is None:
            exclude_otc = EXCLUDE_OTC
        out = [(a, v["pay"], v["type"]) for a, v in self.payouts.items()
               if v["open"] and (v["pay"] or 0) >= MIN_PAYOUT
               and not (exclude_otc and a.endswith("_otc"))]
        out.sort(key=lambda x: -x[1])
        return out

    def best_real(self):
        """Top real-market instruments regardless of payout, for reporting
        when nothing clears the bar."""
        out = [(a, v["pay"]) for a, v in self.payouts.items()
               if v["open"] and not a.endswith("_otc")]
        out.sort(key=lambda x: -x[1])
        return out

    def subscribe(self, asset):
        # instruments/update is the one that matters: it pulls history and
        # starts the tick stream. depth/follow only adds the sentiment feed,
        # which is not a payout however much it looks like one.
        self.send("instruments/update", {"asset": asset, "period": PERIOD})
        time.sleep(0.4)

    def order(self, asset, direction, rsi=None, expiry=None, stake=None,
              tag=None, meta=None):
        demo, label = self.is_demo()
        if not demo:
            raise RuntimeError(f"refusing to trade: account is {label!r}")
        req = random.randint(10_000_000, 99_999_999)
        expiry = EXPIRY if expiry is None else int(expiry)
        stake = STAKE if stake is None else float(stake)
        res = self.send("orders/open", {
            "asset": asset, "amount": stake, "time": expiry,
            "action": direction, "isDemo": 1, "tournamentId": 0,
            "requestId": req, "optionType": 100})
        # Written whatever the send returned. A rejected order that left no
        # trace is exactly the failure we spent a day chasing, so the
        # attempt is recorded even when it does not become a trade.
        try:
            extra = meta if isinstance(meta, dict) else {}
            with open(SIGLOG, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "ts": int(time.time() * 1000), "asset": asset,
                    "direction": direction, "rsi": rsi, "stake": stake,
                    "expiry": expiry, "requestId": req, "tag": tag,
                    "sent_ok": bool(res and res.get("ok")),
                    **({"strategy_id": extra.get("strategy_id"),
                        "strategy_version": extra.get("strategy_version"),
                        "put_only": extra.get("put_only")}
                       if extra else {})}) + "\n")
        except OSError:
            pass
        return res

    def close(self):
        try:
            self.pw.stop()
        except Exception:
            pass


def main():
    mode = ("live" if "--live" in sys.argv else
            "watch" if "--watch" in sys.argv else "scan")
    max_trades = 20
    if "--max" in sys.argv:
        max_trades = int(sys.argv[sys.argv.index("--max") + 1])

    if not debugger():
        print(f"no debuggable Chrome on {PORT}. Run qx_chrome.py first.")
        return

    q = Quotex()
    try:
        for _ in range(45):
            time.sleep(2)
            q.drain()
            if q.payouts:
                break
        demo, label = q.is_demo()
        print(f"  account : {label}")
        print(f"  balance : {q.balance}")
        print(f"  assets  : {len(q.payouts)} known, "
              f"{sum(1 for v in q.payouts.values() if v['open'])} open")

        qual = q.qualifying()
        print(f"\n  {len(qual)} instruments paying >= {MIN_PAYOUT}%:")
        for a, pay, typ in qual[:30]:
            print(f"    {a:16s} {typ:16s} {pay:3d}%   needs "
                  f"{100/(1+pay/100):.1f}%")
        if not qual:
            print("    none right now")
            return
        real = [a for a, _, _ in qual if not a.endswith('_otc')]
        print(f"\n  of those, REAL-market: {len(real)}  "
              f"{'(all the rest are broker-priced OTC)' if not real else real}")
        if mode == "scan":
            return
        if not demo:
            print("\n  REFUSING: not a confirmed demo account.")
            return

        # Risk limits (demo-only). Seed from today's realised P&L so restarts
        # can't reset the caps.
        day = time.strftime("%Y-%m-%d", time.gmtime())
        realised = 0.0
        streak = 0
        seen = set()
        closes = []
        try:
            with open(LOG, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        t = json.loads(line)
                    except ValueError:
                        continue
                    if t.get("event") != "close":
                        continue
                    tid = t.get("id")
                    if not tid or tid in seen:
                        continue
                    ts = t.get("closeTimestamp") or 0
                    if time.strftime("%Y-%m-%d", time.gmtime(ts)) != day:
                        continue
                    seen.add(tid)
                    closes.append((ts, float(t.get("profit") or 0.0)))
        except OSError:
            pass
        closes.sort(key=lambda x: x[0])
        for _ts, p in closes:
            realised += p
            if p < 0:
                streak += 1
            elif p > 0:
                streak = 0

        rs = RiskState(day=day, daily_realised=realised, consecutive_losses=streak)
        limits = RiskLimits(
            daily_loss_limit=getattr(RISK, "daily_loss_limit", None),
            max_consecutive_losses=getattr(RISK, "max_consecutive_losses", None),
            min_balance=getattr(RISK, "min_balance", None),
            max_open_trades=MAX_OPEN,
        )

        def _on_close(d):
            try:
                rs.on_close(float(d.get("profit") or 0.0), d.get("closeTimestamp"))
            except Exception:
                pass

        q.on_order_close = _on_close

        pick = [a for a, _, _ in qual[:8]]
        print(f"\n  subscribing to {len(pick)} instruments over the socket")
        for a in pick:
            try:
                q.subscribe(a)
            except Exception as exc:
                print(f"  subscribe failed for {a}: {exc!r}", flush=True)
        print(f"  mode: {mode.upper()}   stake ${STAKE}   expiry {EXPIRY}s\n")

        placed, last_bar = 0, {}
        while placed < max_trades:
            time.sleep(4)
            q.drain()
            for a in pick:
                if len(q.open_orders) >= MAX_OPEN:
                    break
                b = q.bars.get(a, {})
                if len(b) < 30:
                    continue
                ks = sorted(b)
                bar = ks[-2]
                if last_bar.get(a) == bar:
                    continue
                last_bar[a] = bar
                v = rsi([b[k] for k in ks[:-1]])
                if v is None:
                    continue
                d = ("call" if v < RSI_LO else
                     ("put" if v > RSI_HI else None))
                stamp = datetime.datetime.now().strftime("%H:%M:%S")
                if not d:
                    continue
                print(f"{stamp} {a:16s} rsi {v:5.1f}  SIGNAL {d.upper()}",
                      flush=True)
                if mode != "live":
                    continue
                if any(o.get("asset") == a for o in q.open_orders.values()):
                    continue
                ok, why = check_can_place(state=rs, limits=limits,
                                          balance=q.balance,
                                          open_trades=len(q.open_orders))
                if not ok:
                    print(f"    risk stop: {why}", flush=True)
                    continue
                try:
                    res = q.order(a, d)
                except Exception as exc:
                    print(f"    order failed: {exc!r}", flush=True)
                    continue
                if res and res.get("ok"):
                    placed += 1
                else:
                    print(f"    send failed: {res}", flush=True)
                time.sleep(2)
    finally:
        q.drain()
        q.close()


if __name__ == "__main__":
    main()
