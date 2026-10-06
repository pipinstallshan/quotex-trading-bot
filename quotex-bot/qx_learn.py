"""Learn the commands the Quotex client sends, by watching it work.

Trading without touching the UI needs the exact outbound frames: how the
client subscribes to an asset's price stream, how it changes expiry, how it
orders. `orders/open` is already known; the subscribe path is not.

Records BOTH directions from inside the page. CDP cannot be used for this:
Chrome only reports frames for sockets created while a session already had
Network.enable on, Quotex opens its socket on load, and reloading to force
a new one tears the Playwright session down. Two identical CDP runs gave
238 frames and zero. An injected WebSocket wrapper has no such timing.

    python qx_learn.py              watch 90s while YOU click around
    python qx_learn.py --drive      drive an asset switch automatically
"""
import json
import re
import sys
import time

from qx_capture import redact

from playwright.sync_api import sync_playwright

from qx_chrome import PORT, URL, debugger

# Wrap WebSocket before app code runs; log sent AND received.
HOOK = """
(() => {
  if (window.__qx) return;
  window.__qx = { sockets: [], rx: [], tx: [] };
  const Native = window.WebSocket;
  // Ring, not a ceiling. The original stopped appending at 6000 and
  // the page then went silent: orders still went OUT on a live socket,
  // but every reply -- fills, closes, errors -- was dropped on the
  // floor, so the bot could not tell an accepted order from a refused
  // one. Drop the OLDEST frame instead and never stop recording.
  const keep = (arr, v) => { arr.push(v); if (arr.length > 20000) arr.shift(); };
  window.WebSocket = new Proxy(Native, {
    construct(target, args) {
      const ws = new target(...args);
      window.__qx.sockets.push(ws);
      const origSend = ws.send.bind(ws);
      ws.send = function (d) {
        try {
          keep(window.__qx.tx,
               typeof d === 'string' ? d : '<binary ' + (d.byteLength||0) + '>');
        } catch (e) {}
        return origSend(d);
      };
      ws.addEventListener('message', ev => {
        try {
          const d = ev.data;
          if (typeof d === 'string') keep(window.__qx.rx, d);
          else if (d instanceof Blob)
            d.text().then(t => keep(window.__qx.rx, t)).catch(() => {});
          else if (d instanceof ArrayBuffer)
            keep(window.__qx.rx, new TextDecoder().decode(d));
        } catch (e) {}
      });
      return ws;
    }
  });
})();
"""

SEND = """
(payload) => {
  const s = (window.__qx && window.__qx.sockets || [])
      .filter(w => w.readyState === 1);
  if (!s.length) return {ok:false, reason:'no open socket'};
  s[s.length-1].send(payload);
  return {ok:true, n:s.length};
}
"""


def clean(s):
    """Strip the engine.io 0x04 marker AND any credential.

    The authorization frame carries a live session token in plain text:
        42["authorization",{"session":"<token>","isDemo":1,...}]
    Anyone holding that string holds the account. This file originally had
    no redaction and printed one to a terminal. Every path that renders a
    frame goes through here now.
    """
    s = (s or "").lstrip()
    while s and ord(s[0]) < 32:
        s = s[1:]
    return redact(s)


def main():
    drive = "--drive" in sys.argv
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
        page.goto(URL, wait_until="domcontentloaded", timeout=90_000)
        print(f"  page: {page.title()!r}")
        time.sleep(10)

        if drive:
            print("\n  driving an asset switch through the UI so the\n"
                  "  subscribe traffic it generates can be read off the wire")
            for sel in ("[class*='asset-select']", "button:has-text('(OTC)')",
                        "[class*='current-symbol']", "[class*='asset']"):
                try:
                    el = page.locator(sel).first
                    if el.count() and el.is_visible():
                        el.click(timeout=5000)
                        print(f"    opened picker via {sel!r}")
                        break
                except Exception:
                    continue
            time.sleep(3)
            for name in ("Ethereum", "ETH", "Solana", "XRP", "NZD/CAD"):
                try:
                    el = page.locator(f"text={name}").first
                    if el.count() and el.is_visible():
                        el.click(timeout=5000)
                        print(f"    picked {name}")
                        break
                except Exception:
                    continue
            time.sleep(8)
        else:
            print("\n  WATCHING for 90s -- switch assets / change expiry in\n"
                  "  the browser window now, so the commands get recorded.")
            time.sleep(90)

        tx = page.evaluate("() => (window.__qx && window.__qx.tx) || []")
        rx = page.evaluate("() => (window.__qx && window.__qx.rx) || []")

    print(f"\n  sent {len(tx)} frames, received {len(rx)}\n")
    print("  OUTBOUND (what the client asks for):")
    seen = set()
    for f in tx:
        s = clean(f)
        key = s[:48]
        if key in seen or len(s) < 3:
            continue
        seen.add(key)
        print(f"    {s[:220]}")

    names = {}
    for f in rx:
        s = clean(f)
        m = re.search(r'\["([^"]+)"', s)
        if m:
            names[m.group(1)] = names.get(m.group(1), 0) + 1
    print("\n  INBOUND event names:")
    for n, c in sorted(names.items(), key=lambda x: -x[1])[:16]:
        print(f"    {c:5d}  {n}")


if __name__ == "__main__":
    main()
