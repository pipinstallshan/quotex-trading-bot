"""Read-only look at the live page. No goto, no reload, no order."""
from playwright.sync_api import sync_playwright
from qx_chrome import PORT

with sync_playwright() as p:
    b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
    ctx = b.contexts[0]
    page = next((x for x in ctx.pages if "devtools" not in x.url), None)
    print("url:", page.url if page else None)
    st = page.evaluate("""() => {
      const q = window.__qx;
      if (!q) return {hooked:false};
      const open = (q.sockets||[]).filter(w=>w.readyState===1).length;
      return {hooked:true, rx:(q.rx||[]).length, tx:(q.tx||[]).length,
              sockets:(q.sockets||[]).length, openSockets:open,
              states:(q.sockets||[]).map(w=>w.readyState)};
    }""")
    print("hook state:", st)
