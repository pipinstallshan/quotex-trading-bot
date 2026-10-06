"""Capture everything Quotex's front end says to its backend.

Attaches to the persistent profile over CDP and records BOTH channels:

    WebSocket   Network.webSocketCreated / FrameSent / FrameReceived
    HTTP/XHR    Network.requestWillBeSent / responseReceived, with bodies
                pulled via Network.getResponseBody

The goal is a protocol map good enough to call the backend directly --
switch an asset, read a payout, place a trade -- instead of clicking around
the page. So this records the raw exchange and interprets nothing; decoding
happens afterwards, offline, against a real recording rather than a guess.

Credentials are redacted BEFORE anything reaches disk. A trading session
token is the account: on the last project the auth frame carried a live
session id, the uid and the user's IP straight into a log file. Never again.

    python qx_capture.py              monitor until Ctrl+C
    python qx_capture.py --seconds 90 monitor for a fixed window

Everything lands in state/qx_frames/ as plain JSONL -- not gzip, because a
compressed stream killed mid-write is unreadable from that point on.
"""
import base64
import datetime
import json
import os
import re
import sys
import threading
import time
from collections import Counter

from playwright.sync_api import sync_playwright

from qx_chrome import PORT, PROFILE, debugger

HERE = os.path.dirname(os.path.abspath(__file__))
FRAME_DIR = os.path.join(HERE, "state", "qx_frames")

# The app's own backend. Analytics, fonts and CDNs are noise and are skipped
# so the recording stays readable.
APP_HOSTS = ("qxbroker.com", "market-qx.trade", "qx.", "quotex")
SKIP_HOSTS = ("google-analytics", "googletagmanager", "doubleclick",
              "facebook", "hotjar", "intercom", "sentry", "cloudflareinsights",
              "gstatic", "fonts.googleapis", "yandex", "criteo")

# Anything matching these never reaches disk.
SECRETS = [
    re.compile(r'("(?:session|token|access_token|refresh_token|auth|'
               r'authtoken|password|passwd|secret|api_?key)"\s*:\s*")'
               r'(?:\\.|[^"\\])*(")', re.I),
    re.compile(r'("ip(?:_address)?"\s*:\s*")[^"]*(")', re.I),
    # s_orders/open echoes the account holder's display name back. It is
    # not needed to decode anything and it identifies the user.
    re.compile(r'("(?:nickname|name|email|login|phone)"\s*:\s*")'
               r'(?:\\.|[^"\\])*(")', re.I),
    re.compile(r'((?:session|token|password|passwd)=)[^&;\s"]+', re.I),
]
SECRET_HEADERS = ("cookie", "set-cookie", "authorization", "x-auth-token",
                  "x-csrf-token", "x-token")


def redact(text):
    if not isinstance(text, str) or not text:
        return text
    if len(text) > 4_000_000:
        return text[:200] + " ...<oversized, truncated>"
    for pat in SECRETS:
        text = pat.sub(lambda m: (m.group(1) + "<REDACTED>" +
                                  (m.group(2) if m.lastindex and
                                   m.lastindex >= 2 else "")), text)
    return text


def clean_headers(h):
    out = {}
    for k, v in (h or {}).items():
        out[k] = "<REDACTED>" if k.lower() in SECRET_HEADERS else v
    return out


def interesting(url):
    u = (url or "").lower()
    if not u.startswith(("http", "ws")):
        return False
    if any(s in u for s in SKIP_HOSTS):
        return False
    return any(h in u for h in APP_HOSTS)


class Capture:
    """Records to state/qx_frames/<kind>_YYYYMMDD.jsonl, append-only."""

    def __init__(self, tag="session"):
        os.makedirs(FRAME_DIR, exist_ok=True)
        self.lock = threading.Lock()
        self.tag = tag
        self.files = {}
        self.counts = Counter()
        self.ws_events = Counter()
        self.http_paths = Counter()
        self.started = time.time()
        self.last_flush = 0.0

    def _fh(self, kind):
        day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d")
        key = (kind, day)
        if key not in self.files:
            for (k, d) in list(self.files):
                if k == kind:
                    self.files[(k, d)].close()
                    del self.files[(k, d)]
            path = os.path.join(FRAME_DIR, f"{kind}_{day}.jsonl")
            self.files[key] = open(path, "a", encoding="utf-8")
        return self.files[key]

    def write(self, kind, rec):
        rec["t"] = int(time.time() * 1000)
        rec["tag"] = self.tag
        with self.lock:
            self._fh(kind).write(json.dumps(rec, ensure_ascii=False) + "\n")
            self.counts[kind] += 1
            now = time.time()
            if now - self.last_flush > 2.0:
                for f in self.files.values():
                    f.flush()
                self.last_flush = now

    def close(self):
        with self.lock:
            for f in self.files.values():
                try:
                    f.flush()
                    f.close()
                except OSError:
                    pass
            self.files.clear()


def attach(page, cap, verbose=True):
    """Wire raw CDP listeners. Raw, not page.on(...), because Playwright's
    own events only fire for sockets it watched being created -- useless
    when attaching to a browser it did not launch."""
    cdp = page.context.new_cdp_session(page)
    cdp.send("Network.enable")
    socks = {}
    reqs = {}

    # ---- WebSocket -----------------------------------------------------
    def ws_created(p):
        url = p.get("url", "")
        socks[p.get("requestId")] = url
        if interesting(url):
            cap.write("ws", {"ev": "open", "url": url})
            if verbose:
                print(f"  ws open: {url[:80]}", flush=True)

    def ws_frame(direction):
        def handler(p):
            rid = p.get("requestId")
            url = socks.get(rid)
            if url is not None and not interesting(url):
                return
            resp = p.get("response") or {}
            data = resp.get("payloadData", "")
            binary = resp.get("opcode") == 2
            if binary:
                try:
                    raw = base64.b64decode(data)
                    try:
                        data = raw.decode("utf-8")
                        binary = False
                    except UnicodeDecodeError:
                        data = base64.b64encode(raw).decode("ascii")
                except Exception:
                    return
            cap.write("ws", {"ev": "frame", "dir": direction,
                             "url": url or f"rid:{rid}", "bin": binary,
                             "payload": redact(data)})
            name = ws_event_name(data) if not binary else "<binary>"
            if name:
                cap.ws_events[f"{direction} {name}"] += 1
        return handler

    cdp.on("Network.webSocketCreated", ws_created)
    cdp.on("Network.webSocketFrameReceived", ws_frame("in"))
    cdp.on("Network.webSocketFrameSent", ws_frame("out"))

    # ---- HTTP ----------------------------------------------------------
    def on_request(p):
        r = p.get("request") or {}
        url = r.get("url", "")
        if not interesting(url):
            return
        reqs[p.get("requestId")] = {
            "url": url, "method": r.get("method"),
            "headers": clean_headers(r.get("headers")),
            "body": redact(r.get("postData")),
            "type": p.get("type")}

    def on_response(p):
        rid = p.get("requestId")
        req = reqs.get(rid)
        if not req:
            return
        resp = p.get("response") or {}
        rec = {"ev": "http", **req, "status": resp.get("status"),
               "mime": resp.get("mimeType"),
               "resp_headers": clean_headers(resp.get("headers"))}
        # Bodies are only available briefly and only for some types.
        if req.get("type") in ("XHR", "Fetch"):
            try:
                body = cdp.send("Network.getResponseBody",
                                {"requestId": rid})
                txt = body.get("body", "")
                if body.get("base64Encoded"):
                    txt = "<base64 body omitted>"
                rec["resp_body"] = redact(txt[:200_000])
            except Exception as e:
                rec["resp_body_error"] = e.__class__.__name__
        cap.write("http", rec)
        path = (req.get("url") or "").split("?")[0]
        cap.http_paths[f"{req.get('method')} {path[:96]}"] += 1
        reqs.pop(rid, None)

    cdp.on("Network.requestWillBeSent", on_request)
    cdp.on("Network.responseReceived", on_response)
    return cdp


def ws_event_name(payload):
    """Best-effort event name, for the live tally only. Socket.IO frames
    look like 42["name",...]; plain JSON often carries an action field."""
    if not isinstance(payload, str):
        return None
    s = payload.lstrip()
    if s[:2] in ("42", "43") and "[" in s:
        try:
            arr = json.loads(s[s.index("["):])
            if isinstance(arr, list) and arr and isinstance(arr[0], str):
                return arr[0]
        except ValueError:
            return "<unparsed 42>"
    if s[:1] in "{[":
        try:
            o = json.loads(s)
            if isinstance(o, dict):
                for k in ("action", "event", "type", "cmd", "name"):
                    if isinstance(o.get(k), str):
                        return o[k]
                return "{" + ",".join(list(o)[:4]) + "}"
            if isinstance(o, list) and o and isinstance(o[0], str):
                return o[0]
        except ValueError:
            return None
    if s[:1].isdigit():
        return f"<engine.io {s[:2]}>"
    return None


def connect(tag="session", verbose=True):
    """Returns (playwright, browser, page, cap, cdp). Caller closes."""
    if not debugger():
        raise RuntimeError(
            f"no debuggable Chrome on port {PORT}. Run qx_chrome.py first.")
    pw = sync_playwright().start()
    browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
    page = None
    for c in browser.contexts:
        for pg in c.pages:
            if "devtools" in pg.url:
                continue
            page = pg
    if page is None:
        raise RuntimeError("no usable page open in that Chrome")
    cap = Capture(tag)
    cdp = attach(page, cap, verbose)
    return pw, browser, page, cap, cdp


def main():
    seconds = None
    if "--seconds" in sys.argv:
        seconds = int(sys.argv[sys.argv.index("--seconds") + 1])

    pw, browser, page, cap, cdp = connect("monitor")
    print(f"  attached to {page.url[:78]}")
    print(f"  recording to {FRAME_DIR}")
    print("  Use the page normally. Ctrl+C to stop.\n")
    try:
        end = time.time() + seconds if seconds else None
        last = 0
        while True:
            time.sleep(10)
            tot = sum(cap.counts.values())
            if tot != last:
                print(f"  [{int(time.time()-cap.started)}s] "
                      f"ws {cap.counts['ws']:,}  http {cap.counts['http']:,}",
                      flush=True)
            last = tot
            if end and time.time() > end:
                break
    except KeyboardInterrupt:
        print("\n  stopped.")
    finally:
        cap.close()
        pw.stop()

    print(f"\n  ws frames  : {cap.counts['ws']:,}")
    print(f"  http calls : {cap.counts['http']:,}")
    if cap.ws_events:
        print("\n  top websocket events:")
        for e, n in cap.ws_events.most_common(20):
            print(f"    {n:6d}  {e}")
    if cap.http_paths:
        print("\n  http endpoints touched:")
        for e, n in cap.http_paths.most_common(25):
            print(f"    {n:4d}  {e}")


if __name__ == "__main__":
    main()
