"""Open (or re-attach to) the persistent Quotex Chrome profile.

One browser profile, kept forever in state/qx_profile, with the DevTools
port open so everything else in this project can attach to the SAME logged
in session instead of asking for a login again.

  * NEVER the user's everyday Chrome profile. That would mean closing their
    browser, and it is not ours to drive. This profile is ours; theirs is
    untouched and can stay open alongside it.
  * Port 9223, deliberately not 9222, so it cannot collide with anything
    left over from the Pocket Option work.
  * Idempotent. If a debuggable Chrome is already up on the port it attaches
    and reports the session state rather than launching a second one, which
    would fail anyway -- Chrome refuses a debug port on a profile already in
    use.

    python qx_chrome.py            open it (or report on the running one)
    python qx_chrome.py --status   report only, never launch
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(HERE, "state", "qx_profile")
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PORT = 9223
# The qxbroker.com entry point stopped resolving (ERR_NAME_NOT_RESOLVED);
# market-qx.trade is the live domain. /demo-trade lands on the demo account
# directly, which the demo guard wants anyway.
URL = "https://market-qx.trade/en/demo-trade"


def debugger(port=PORT):
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/json/version", timeout=3) as r:
            return json.load(r)
    except Exception:
        return None


def tabs(port=PORT):
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/json/list", timeout=4) as r:
            return [t for t in json.load(r) if t.get("type") == "page"]
    except Exception:
        return []


def launch():
    if not os.path.exists(CHROME):
        print(f"  Chrome not found at {CHROME}")
        return None
    os.makedirs(PROFILE, exist_ok=True)
    # A lock left by a Chrome that was killed stops the next launch dead.
    for junk in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
        try:
            os.remove(os.path.join(PROFILE, junk))
        except OSError:
            pass
    subprocess.Popen(
        [CHROME,
         f"--remote-debugging-port={PORT}",
         f"--user-data-dir={PROFILE}",
         "--start-maximized",
         "--disable-blink-features=AutomationControlled",
         "--no-first-run",
         "--no-default-browser-check",
         URL],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(45):
        v = debugger()
        if v:
            return v
        time.sleep(1)
    return None


def report():
    v = debugger()
    if not v:
        print("  no debuggable Chrome on the port")
        return False
    print(f"  browser : {v.get('Browser')}")
    print(f"  profile : {PROFILE}")
    print(f"  port    : {PORT}")
    pages = tabs()
    print(f"  tabs    : {len(pages)}")
    for t in pages:
        title = (t.get("title") or "")[:52]
        print(f"    {t.get('url','')[:72]}")
        print(f"      {title!r}")
    joined = " ".join((t.get("url", "") + " " + (t.get("title") or ""))
                      for t in pages).lower()
    if "sign-in" in joined or "login" in joined:
        print("\n  -> sitting on the sign-in page, waiting for you to log in")
    elif "trade" in joined or "qxbroker" in joined:
        print("\n  -> on Quotex")
    return True


def main():
    status_only = "--status" in sys.argv
    print("Quotex persistent Chrome profile")
    if debugger():
        print("  already running, attaching\n")
        report()
        return
    if status_only:
        print("  not running (--status will not launch it)")
        return
    print(f"  launching Chrome on port {PORT}")
    print(f"  profile kept at {PROFILE}\n")
    v = launch()
    if not v:
        print("  FAILED to start a debuggable Chrome.")
        print("  If a Chrome is already using this profile, close that "
              "window and retry, or start it yourself with:")
        print(f'    "{CHROME}" --remote-debugging-port={PORT} '
              f'--user-data-dir="{PROFILE}" {URL}')
        return
    time.sleep(6)
    report()
    print("\n  LOG IN in that window. The session is stored in the profile\n"
          "  directory above, so it persists across restarts and every other\n"
          "  script in this project attaches to it instead of asking again.")


if __name__ == "__main__":
    main()
