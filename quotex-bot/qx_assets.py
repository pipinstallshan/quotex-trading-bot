"""Pull Quotex's full tradable-asset list from its own feed.

The UI only shows what is currently open, so outside market hours Quotex
looks like an OTC-only broker. The backend knows better: the table it
pushes on connect carries every instrument with an open/closed flag.

Why this records inside the page instead of over CDP
----------------------------------------------------
Chrome's Network domain only reports frames for sockets created while a
CDP session already had Network.enable active. Quotex opens its socket on
load, so attaching afterwards sees nothing -- and reloading to force a new
socket tears the Playwright session down with it. Chasing that produced a
run showing 238 frames and an identical run showing zero.

So the recorder goes INTO the page: an init script wraps WebSocket before
any app code runs and pushes every received frame into `window.__qxlog`.
Reloading is then required rather than fatal, and the frames are read back
afterwards with a single evaluate. No session timing to get wrong.

    python qx_assets.py
    python qx_assets.py --check EURNOK,XAUUSD,BTCUSD

Writes state/qx_assets_YYYYMMDD.json
"""
import datetime
import json
import os
import re
import sys
import time

from playwright.sync_api import sync_playwright

from qx_chrome import PORT, PROFILE, URL, debugger

HERE = os.path.dirname(os.path.abspath(__file__))

# Wrap WebSocket before app code runs and keep every inbound frame.
HOOK = """
(() => {
  if (window.__qxlog) return;
  window.__qxlog = [];
  const Native = window.WebSocket;
  window.WebSocket = new Proxy(Native, {
    construct(target, args) {
      const ws = new target(...args);
      ws.addEventListener('message', ev => {
        try {
          const d = ev.data;
          if (typeof d === 'string') {
            if (window.__qxlog.length < 4000) window.__qxlog.push(d);
          } else if (d instanceof Blob) {
            d.text().then(t => {
              if (window.__qxlog.length < 4000) window.__qxlog.push(t);
            }).catch(() => {});
          } else if (d instanceof ArrayBuffer) {
            try {
              const t = new TextDecoder().decode(d);
              if (window.__qxlog.length < 4000) window.__qxlog.push(t);
            } catch (e) {}
          }
        } catch (e) {}
      });
      return ws;
    }
  });
})();
"""


def normalise(sym):
    s = (sym or "").upper()
    return s.replace("_OTC", "").replace("-OTC", "").replace("/", "")


def stitch(frames):
    """Socket.IO: 45x-["name",{placeholder}] then the body in the NEXT
    frame. 42["name",payload] carries its body inline."""
    out, pending = [], None
    for f in frames:
        # Body frames arrive with a leading 0x04 -- engine.io's binary
        # attachment marker. Stripping it is the difference between
        # decoding one event and decoding all of them.
        s = (f or "").lstrip()
        while s and ord(s[0]) < 32:
            s = s[1:]
        if s.startswith("45") and "[" in s:
            m = re.search(r'\["([^"]+)"', s)
            pending = m.group(1) if m else None
            continue
        if pending and s[:1] in "{[":
            try:
                out.append((pending, json.loads(s)))
            except ValueError:
                pass
            pending = None
            continue
        if s.startswith("42[") :
            try:
                arr = json.loads(s[s.index("["):])
                if arr and isinstance(arr[0], str):
                    out.append((arr[0], arr[1] if len(arr) > 1 else None))
            except ValueError:
                pass
    return out


def main():
    want = None
    if "--check" in sys.argv:
        want = {normalise(x) for x in
                sys.argv[sys.argv.index("--check") + 1].split(",")}
    if not debugger():
        print(f"no debuggable Chrome on {PORT}. Run qx_chrome.py first.")
        return

    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
        ctx = b.contexts[0]
        page = next((x for x in ctx.pages if "devtools" not in x.url),
                    None) or ctx.new_page()
        ctx.add_init_script(HOOK)
        page.bring_to_front()
        print("  reloading so the hook is in place before the socket opens")
        page.goto(URL, wait_until="domcontentloaded", timeout=90_000)
        title = page.title()
        print(f"  page: {title!r}")

        frames = []
        for _ in range(40):
            time.sleep(2)
            try:
                frames = page.evaluate("() => window.__qxlog || []")
            except Exception:
                continue
            if len(frames) > 60:
                break
        print(f"  captured {len(frames)} frames in-page\n")

    events = stitch(frames)
    names = {}
    for n, _ in events:
        names[n] = names.get(n, 0) + 1
    print(f"  events: {dict(sorted(names.items(), key=lambda x: -x[1])[:12])}\n")

    big = [(n, b) for n, b in events
           if isinstance(b, list) and len(b) > 20]
    if not big:
        print("  no asset table in this capture.")
        print("  events present were:", list(names))
        return
    name, rows = max(big, key=lambda r: len(r[1]))
    print(f"  asset table arrived as {name!r}: {len(rows)} entries\n")

    day = datetime.datetime.now().strftime("%Y%m%d")
    out = os.path.join(HERE, "state", f"qx_assets_{day}.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"event": name, "rows": rows}, fh)
    print(f"  raw table saved to {out}\n")

    assets = []
    for r in rows:
        if isinstance(r, list):
            sym = next((x for x in r[:4] if isinstance(x, str)), None)
            op = next((x for x in r if isinstance(x, bool)), None)
            if sym:
                assets.append({"symbol": sym, "open": op, "raw": r[:8]})
        elif isinstance(r, dict):
            sym = r.get("symbol") or r.get("ticker") or r.get("name")
            if sym:
                assets.append({"symbol": sym,
                               "open": r.get("is_open", r.get("open")),
                               "raw": {k: r[k] for k in list(r)[:8]}})

    otc = [a for a in assets if "otc" in (a["symbol"] or "").lower()]
    live = [a for a in assets if "otc" not in (a["symbol"] or "").lower()]
    print(f"  {len(assets)} assets: {len(live)} non-OTC, {len(otc)} OTC")
    print(f"  currently open: {sum(1 for a in assets if a['open'])}\n")
    print("  NON-OTC (the real-market list):")
    for a in sorted(live, key=lambda x: x["symbol"]):
        print(f"    {a['symbol']:18s} open={a['open']}")

    if want:
        print(f"\n  CHECKING our diversifiers:")
        for w in sorted(want):
            hits = [a["symbol"] for a in assets if normalise(a["symbol"]) == w]
            print(f"    {w:10s} "
                  f"{'FOUND  ' + ', '.join(hits[:4]) if hits else 'NOT LISTED'}")


if __name__ == "__main__":
    main()
