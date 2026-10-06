"""Read-only screenshot of the live Quotex page. No reload, no order."""
from playwright.sync_api import sync_playwright
from qx_chrome import PORT
import os
out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state", "qx_now.png")
with sync_playwright() as p:
    b = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
    ctx = b.contexts[0]
    page = next((x for x in ctx.pages if "devtools" not in x.url), None)
    page.screenshot(path=out)
    print("saved", out)
