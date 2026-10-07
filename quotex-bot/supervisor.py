"""One process that keeps every part of the trading setup running.

    supervisor.bat          (double-click, or start from Explorer)

What it watches, every 5 seconds:

  paper    binary-bot/run.py      the paper bot + dashboard
  mirror   quotex-bot/qx_mirror   places trades on Quotex
  watch    quotex-bot/qx_watch    reports missed trades
  chrome   the Quotex browser on port 9223, and whether it is logged in
  mt5      the MetaTrader 5 terminal

A bot is restarted when it EXITS or when it HANGS. Hanging is the failure
that cost the most time on this project -- a process alive, printing
nothing, trading nothing -- so each bot touches a heartbeat file from
inside its main loop and a stale heartbeat counts as dead.

Waking from sleep is detected from a jump in the clock. The Quotex socket
does not survive a laptop nap, so the mirror is restarted after every wake.

Only one copy of each bot may run. Two mirrors would drive the same Quotex
page and reload it under each other, so any extra copy -- or one of the old
start/mirror/watch .bat loops that would spawn one -- is closed.

Anything a restart cannot fix (Quotex logged out, a bot that keeps
crashing) raises a Windows notification, at most once per half hour each.

Bots run in their own console windows. If the supervisor itself restarts,
it adopts the bots that are already running instead of restarting them.
"""
import json
import os
import subprocess
import sys
import time

import psutil

import logtee
import qx_chrome

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BINARY = os.path.join(ROOT, "binary-bot")
STATE = os.path.join(HERE, "state")
HEALTH_F = os.path.join(STATE, "health.json")
LOCK_F = os.path.join(STATE, "supervisor.pid")
PY = sys.executable
CREATE_NEW_CONSOLE = 0x00000010

TICK = 5                  # seconds between checks while trading
IDLE_TICK = 20            # ...and while outside the session
WAKE_GAP = 30             # a tick this much later than planned = was asleep

# TRADING SESSION. Everything runs only around the bot's own trading hours,
# read from binary-bot/signals.py so the two can never disagree. Outside it
# the bots and the Quotex Chrome are closed; the supervisor stays, quietly,
# to start them again. Weekends are skipped: forex is closed and Quotex has
# no real pairs open. MetaTrader 5 is left alone outside the session.
#   LEAD  start early enough for Chrome to load and the mirror to attach
#   TAIL  stay late enough for the last 5-minute trades to settle and for
#         the watcher's LOST check (15 min grace) to cover them
sys.path.insert(0, BINARY)
from signals import TRADE_FROM_HOUR, TRADE_TO_HOUR      # noqa: E402
SESSION_LEAD_MIN = 15
SESSION_TAIL_MIN = 20


def session_bounds(day_start):
    """(open, close) epoch seconds of the session on the UTC day starting at
    day_start, or None on a weekend."""
    wd = time.gmtime(day_start).tm_wday          # Mon=0 .. Sun=6
    if wd >= 5:
        return None
    return (day_start + TRADE_FROM_HOUR * 3600 - SESSION_LEAD_MIN * 60,
            day_start + TRADE_TO_HOUR * 3600 + SESSION_TAIL_MIN * 60)


def in_session(now):
    day = now - now % 86400
    b = session_bounds(day)
    return bool(b) and b[0] <= now < b[1]


def next_open(now):
    day = now - now % 86400
    for k in range(0, 8):
        b = session_bounds(day + k * 86400)
        if b and b[0] > now:
            return b[0]
    return None
NOTIFY_EVERY = 30 * 60    # same alert at most this often
BACKOFF = [0, 10, 30, 60, 120, 300]
CRASHLOOP = 4             # restarts in CRASH_WINDOW -> tell the user
CRASH_WINDOW = 20 * 60
MT5_DEFAULT = r"C:\Program Files\MetaTrader 5\terminal64.exe"

# Old launchers. Each one loops and would start a second copy of a bot.
LEGACY_BATS = ("start.bat", "mirror.bat", "watch.bat", "overlap.bat",
               "payoutlog.bat")
# Retired scripts that must never run alongside the mirror: both reload the
# Quotex page, which kills the mirror's socket.
FORBIDDEN = ("qx_overlap.py", "qx_payout_log.py")


class Bot:
    def __init__(self, name, script, cwd, heartbeat, stale, grace):
        self.name, self.script, self.cwd = name, script, cwd
        self.hb_path = heartbeat
        self.stale, self.grace = stale, grace
        self.proc = None            # psutil.Process
        self.started = 0.0
        self.grace_until = 0.0
        self.restarts = []          # timestamps
        self.next_try = 0.0
        self.state = "stopped"

    # -- inspection ---------------------------------------------------
    def alive(self):
        try:
            return (self.proc is not None and self.proc.is_running()
                    and self.proc.status() != psutil.STATUS_ZOMBIE)
        except psutil.Error:
            return False

    def hb_age(self, now):
        try:
            return now - os.path.getmtime(self.hb_path)
        except OSError:
            return None

    def check(self, now):
        """What should happen to this bot right now?

        ok       running and its heartbeat is fresh
        wait     running, inside its start-up grace period
        crashed  not running
        hung     running, past grace, heartbeat stale or missing
        """
        if not self.alive():
            return "crashed"
        age = self.hb_age(now)
        fresh = (age is not None and age <= self.stale
                 and os.path.getmtime(self.hb_path) >= self.started - 1)
        if fresh:
            return "ok"
        if now < self.grace_until:
            return "wait"
        return "hung"

    def backoff(self, now):
        recent = [t for t in self.restarts if now - t < CRASH_WINDOW]
        return BACKOFF[min(len(recent), len(BACKOFF) - 1)], len(recent)

    # -- control ------------------------------------------------------
    def start(self, now):
        p = subprocess.Popen([PY, "-u", self.script], cwd=self.cwd,
                             creationflags=CREATE_NEW_CONSOLE)
        self.proc = psutil.Process(p.pid)
        self.started = now
        self.grace_until = now + self.grace
        self.state = "starting"
        return p.pid

    def adopt(self, proc, now):
        self.proc = proc
        self.started = proc.create_time()
        self.grace_until = now + min(self.grace, 60)
        self.state = "adopted"

    def kill(self):
        if self.proc is None:
            return
        kill_tree(self.proc)
        self.proc = None


def kill_tree(proc):
    """Kill a process and its children (Playwright leaves a node.exe)."""
    try:
        kids = proc.children(recursive=True)
    except psutil.Error:
        kids = []
    for p in kids + [proc]:
        try:
            p.kill()
        except psutil.Error:
            pass
    try:
        psutil.wait_procs(kids + [proc], timeout=5)
    except Exception:
        pass                    # a kill that cannot be confirmed must not
                                # take the supervisor down with it


def cmdline(p):
    try:
        return " ".join(p.cmdline())
    except psutil.Error:
        return ""


def notify(title, message):
    """Windows balloon notification, without blocking the supervisor."""
    t = title.replace("'", "''")
    m = message.replace("'", "''")
    ps = ("Add-Type -AssemblyName System.Windows.Forms;"
          "Add-Type -AssemblyName System.Drawing;"
          "$n=New-Object System.Windows.Forms.NotifyIcon;"
          "$n.Icon=[System.Drawing.SystemIcons]::Warning;"
          "$n.Visible=$true;"
          f"$n.ShowBalloonTip(15000,'{t}','{m}',"
          "[System.Windows.Forms.ToolTipIcon]::Warning);"
          "Start-Sleep -Seconds 16;$n.Dispose()")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle",
                          "Hidden", "-Command", ps],
                         creationflags=0x08000000)       # no window
    except OSError:
        pass


class Supervisor:
    def __init__(self):
        self.bots = [
            Bot("paper", "run.py", BINARY,
                os.path.join(BINARY, "state", "heartbeat_paper"),
                stale=180, grace=150),
            Bot("mirror", "qx_mirror.py", HERE,
                os.path.join(STATE, "heartbeat_mirror"),
                stale=150, grace=300),
            Bot("watch", "qx_watch.py", HERE,
                os.path.join(STATE, "heartbeat_watch"),
                stale=120, grace=60),
        ]
        self.by = {b.name: b for b in self.bots}
        self.alerts = {}
        self.chrome_fail = 0
        self.chrome_state = "?"
        self.mt5_state = "?"
        self.clock_state = "?"
        self.last_clock = 0.0
        self.mt5_path = None
        self.last_tick = time.time()
        self.last_scan = 0.0
        self.last_chrome = 0.0
        self.last_mt5 = 0.0
        self.last_status = 0.0

    # -- helpers ----------------------------------------------------------
    def log(self, msg):
        print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)

    def alert(self, key, title, msg):
        now = time.time()
        if now - self.alerts.get(key, 0) < NOTIFY_EVERY:
            return
        self.alerts[key] = now
        self.log(f"ALERT {title}: {msg}")
        notify(title, msg)

    def owned_pids(self):
        out = {os.getpid()}
        for b in self.bots:
            if b.proc is not None:
                out.add(b.proc.pid)
                try:
                    out.update(c.pid for c in b.proc.children(recursive=True))
                except psutil.Error:
                    pass
        return out

    # -- duplicates and legacy launchers -----------------------------------
    def scan(self, now, adopt=False):
        """Close old .bat loops, forbidden scripts and extra bot copies.
        With adopt=True (start-up), take over one healthy copy of each bot
        instead of killing it."""
        owned = self.owned_pids()
        found = {b.name: [] for b in self.bots}
        for p in psutil.process_iter(["pid", "name"]):
            if p.pid in owned:
                continue
            name = (p.info.get("name") or "").lower()
            cl = cmdline(p)
            if name == "cmd.exe" and any(b in cl for b in LEGACY_BATS):
                self.log(f"closing old launcher window: {cl[-60:]}")
                kill_tree_parent_only(p)
                continue
            if not name.startswith("python"):
                continue
            if any(f in cl for f in FORBIDDEN):
                self.log(f"closing forbidden script: {cl[-60:]}")
                kill_tree(p)
                continue
            for b in self.bots:
                if b.script in cl and "supervisor" not in cl:
                    found[b.name].append(p)
        for b in self.bots:
            procs = sorted(found[b.name], key=lambda x: x.create_time())
            if not procs:
                continue
            if adopt and b.proc is None:
                keep = procs[-1]
                age = b.hb_age(now)
                if age is not None and age < b.stale:
                    b.adopt(keep, now)
                    self.log(f"{b.name}: adopted running pid {keep.pid}")
                    procs = procs[:-1]
            for p in procs:
                self.log(f"{b.name}: closing extra copy pid {p.pid}")
                kill_tree(p)

    # -- chrome / quotex ------------------------------------------------------
    def check_chrome(self, now):
        v = qx_chrome.debugger()
        if not v:
            self.chrome_fail += 1
            self.chrome_state = "DOWN"
            if self.chrome_fail >= 2:
                self.log("chrome: not answering on port 9223, relaunching")
                qx_chrome.launch()
                self.chrome_fail = 0
                self.restart(self.by["mirror"], now, "chrome relaunched")
            return
        self.chrome_fail = 0
        tabs = qx_chrome.tabs()
        qx = [t for t in tabs if "market-qx" in (t.get("url") or "")]
        titles = " | ".join(t.get("title") or "" for t in qx)
        if any("Demo trading" in (t.get("title") or "") for t in qx):
            self.chrome_state = "ok, demo"
        elif any("Live trading" in (t.get("title") or "") for t in qx):
            self.chrome_state = "LIVE ACCOUNT"
            self.alert("live", "Quotex is on the LIVE account",
                       "The mirror refuses to trade. Switch Quotex back to "
                       "the demo account.")
        elif qx:
            self.chrome_state = "LOGGED OUT?"
            self.alert("login", "Quotex needs you to log in",
                       "Log in to the DEMO account in the Quotex Chrome "
                       f"window. Page: {titles[:60]}")
        else:
            self.chrome_state = "no Quotex tab"

    def check_clock(self, now):
        """The paper bot compares this PC's clock with the broker's and
        writes the result. A wrong clock cannot make it trade late any more,
        but it does shift the session times and blocks trades if the clock
        runs ahead, so the user is told to fix it."""
        try:
            with open(os.path.join(BINARY, "state", "clock.json"),
                      encoding="utf-8") as f:
                c = json.load(f)
        except (OSError, ValueError):
            self.clock_state = "?"
            return
        if now - c.get("updated", 0) > 300:
            self.clock_state = "?"
            return
        skew = c.get("skew_ms", 0) / 1000.0
        self.clock_state = f"{skew:+.1f}s"
        if c.get("bad"):
            way = "ahead of" if skew > 0 else "behind"
            self.alert("clock", "This PC's clock is wrong",
                       f"It is {abs(skew):.0f}s {way} the broker. Open "
                       "Settings > Time & language > Date & time and click "
                       "Sync now.")

    def check_mt5(self, now):
        running = [p for p in psutil.process_iter(["name", "exe"])
                   if (p.info.get("name") or "").lower() == "terminal64.exe"]
        if running:
            self.mt5_state = "ok"
            self.mt5_path = running[0].info.get("exe") or self.mt5_path
            return
        self.mt5_state = "DOWN"
        path = self.mt5_path or MT5_DEFAULT
        if os.path.exists(path):
            self.log("mt5: terminal not running, starting it")
            subprocess.Popen([path])
        self.alert("mt5", "MetaTrader 5 was not running",
                   "Restarted it. Check it is logged in to the demo account.")

    # -- bots -------------------------------------------------------------------
    def restart(self, b, now, why, count=False):
        """Planned restart (after sleep, after Chrome came back). These do
        not count towards the crash-loop alert: a laptop that naps four
        times is not a bot that keeps failing."""
        if b.proc is not None:
            self.log(f"{b.name}: restarting ({why})")
            b.kill()
        if count:
            b.restarts.append(now)
        b.next_try = now               # restart immediately
        b.state = "stopped"

    def tend(self, b, now):
        status = b.check(now)
        if status in ("ok", "wait"):
            b.state = "ok" if status == "ok" else "starting"
            return
        if status == "hung" and b.proc is not None:
            age = b.hb_age(now)
            self.log(f"{b.name}: HUNG, no heartbeat for "
                     f"{'ever' if age is None else f'{age:.0f}s'}")
            b.kill()
            b.restarts.append(now)
        elif status == "crashed" and b.proc is not None:
            self.log(f"{b.name}: exited")
            b.proc = None
            b.restarts.append(now)
        delay, recent = b.backoff(now)
        if b.next_try < now and b.state != "waiting":
            b.next_try = now + delay
            b.state = "waiting"
            if delay:
                self.log(f"{b.name}: restarting in {delay}s "
                         f"({recent} restarts in 20 min)")
        if recent >= CRASHLOOP:
            log = {"paper": r"binary-bot\state\bot.log",
                   "mirror": r"quotex-bot\state\qx_mirror.log",
                   "watch": r"quotex-bot\state\qx_watch.log"}[b.name]
            self.alert(f"loop-{b.name}", f"{b.name} keeps failing",
                       f"{recent} restarts in 20 minutes. See {log}")
        if now >= b.next_try:
            pid = b.start(now)
            self.log(f"{b.name}: started pid {pid}")

    def woke(self, now, gap):
        self.log(f"WOKE UP after ~{gap:.0f}s asleep. Restarting the mirror "
                 f"(the Quotex socket does not survive sleep).")
        for b in self.bots:
            b.grace_until = max(b.grace_until, now + 120)
        self.restart(self.by["mirror"], now, "after sleep")

    def write_health(self, now):
        h = {"updated": int(now), "chrome": self.chrome_state,
             "mt5": self.mt5_state, "bots": {}}
        for b in self.bots:
            age = b.hb_age(now)
            h["bots"][b.name] = {
                "state": b.state, "pid": b.proc.pid if b.proc else None,
                "heartbeat_age_s": None if age is None else round(age),
                "restarts_20min": b.backoff(now)[1]}
        try:
            with open(HEALTH_F, "w", encoding="utf-8") as f:
                json.dump(h, f, indent=1)
        except OSError:
            pass
        return h

    def status_line(self, h):
        parts = []
        for name, s in h["bots"].items():
            hb = s["heartbeat_age_s"]
            parts.append(f"{name} {s['state']}"
                         f"{'' if hb is None else f' ({hb}s)'}")
        parts.append(f"chrome {h['chrome']}")
        parts.append(f"mt5 {h['mt5']}")
        parts.append(f"clock {self.clock_state}")
        self.log("status: " + " | ".join(parts))

    # -- main loop ------------------------------------------------------------
    def close_session(self, now):
        """Session over: stop every bot, then close the Quotex Chrome."""
        self.log("SESSION OVER. Closing the bots and the Quotex Chrome.")
        for b in self.bots:
            if b.proc is not None:
                self.log(f"{b.name}: stopping for the night")
                b.kill()
            b.state = "off"
            b.next_try = 0.0
            b.restarts = []
        close_chrome(self.log)
        self.chrome_state = "closed (off-session)"

    def open_session(self, now):
        self.log("SESSION OPENING. Starting MetaTrader, Chrome and the bots.")
        for b in self.bots:
            b.state = "stopped"
            b.next_try = 0.0
        self.check_mt5(now)
        if not qx_chrome.debugger():
            self.log("chrome: starting")
            qx_chrome.launch()
        self.check_chrome(now)
        self.scan(now, adopt=True)

    def run(self):
        now = time.time()
        self.log("supervisor starting")
        self.active = in_session(now)
        if self.active:
            self.open_session(now)
        else:
            self.scan(now, adopt=True)          # adopt, then close below
            self.close_session(now)
        self.last_off_note = 0.0
        tick = TICK if self.active else IDLE_TICK
        self.last_tick = time.time()
        while True:
            time.sleep(tick)
            now = time.time()
            gap = now - self.last_tick
            self.last_tick = now
            want = in_session(now)

            if want and not self.active:
                self.active = True
                self.open_session(now)
            elif not want and self.active:
                self.active = False
                self.close_session(now)

            if not self.active:
                tick = IDLE_TICK
                nxt = next_open(now)
                if now - self.last_off_note > 1800:
                    self.last_off_note = now
                    self.log("outside the trading session. Next start "
                             f"{time.strftime('%a %H:%M UTC', time.gmtime(nxt))}"
                             f" ({time.strftime('%H:%M', time.gmtime(nxt + 5 * 3600))}"
                             " Pakistan)" if nxt else "outside the session")
                self.write_off_health(now, nxt)
                continue

            tick = TICK
            if gap > tick + WAKE_GAP:
                self.woke(now, gap)
            if now - self.last_mt5 > 30:
                self.last_mt5 = now
                self.check_mt5(now)
            if now - self.last_chrome > 15:
                self.last_chrome = now
                self.check_chrome(now)
            if now - self.last_clock > 60:
                self.last_clock = now
                self.check_clock(now)
            for b in self.bots:
                if b.name == "mirror" and self.chrome_state == "DOWN":
                    continue
                self.tend(b, now)
            if now - self.last_scan > 60:
                self.last_scan = now
                self.scan(now)
            h = self.write_health(now)
            if now - self.last_status > 60:
                self.last_status = now
                self.status_line(h)

    def write_off_health(self, now, nxt):
        h = {"updated": int(now), "session": "off",
             "next_open_utc": time.strftime("%Y-%m-%d %H:%M",
                                            time.gmtime(nxt)) if nxt else None,
             "chrome": self.chrome_state, "mt5": "not watched off-session",
             "bots": {b.name: {"state": "off", "pid": None,
                               "heartbeat_age_s": None, "restarts_20min": 0}
                      for b in self.bots}}
        try:
            with open(HEALTH_F, "w", encoding="utf-8") as f:
                json.dump(h, f, indent=1)
        except OSError:
            pass


def close_chrome(log):
    """Close the Quotex Chrome gracefully, so it saves its session and the
    login survives to tomorrow. Force it only if it will not close."""
    if not qx_chrome.debugger():
        return
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            br = p.chromium.connect_over_cdp(
                f"http://127.0.0.1:{qx_chrome.PORT}")
            try:
                br.new_browser_cdp_session().send("Browser.close")
            except Exception:
                pass                      # the connection drops as it closes
    except Exception as e:
        log(f"chrome: graceful close failed ({e!r})")
    for _ in range(20):
        if not qx_chrome.debugger():
            log("chrome: closed")
            return
        time.sleep(0.5)
    port = f"--remote-debugging-port={qx_chrome.PORT}"
    for pr in psutil.process_iter(["name"]):
        if (pr.info.get("name") or "").lower() == "chrome.exe"                 and port in cmdline(pr):
            kill_tree(pr)
    log("chrome: did not close on request, ended it")


def kill_tree_parent_only(p):
    """Close a .bat loop window without touching what it launched: the bot
    it started is dealt with separately (adopted or closed)."""
    try:
        p.kill()
    except psutil.Error:
        pass


ALREADY_RUNNING = 3              # exit code supervisor.bat stops looping on


def single_instance():
    try:
        with open(LOCK_F, encoding="utf-8") as f:
            pid = int(f.read().strip())
        p = psutil.Process(pid)
        if p.is_running() and "supervisor.py" in cmdline(p):
            print(f"supervisor already running (pid {pid}). Exiting.")
            return False
    except (OSError, ValueError, psutil.Error):
        pass
    with open(LOCK_F, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))
    return True


def main():
    os.makedirs(STATE, exist_ok=True)
    logtee.install(os.path.join(STATE, "supervisor.log"),
                   "SUPERVISOR - keeps the trading bots running")
    if not single_instance():
        sys.exit(ALREADY_RUNNING)
    Supervisor().run()


if __name__ == "__main__":
    main()
