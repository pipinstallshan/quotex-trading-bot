"""Console + log file for a long-running script, and a heartbeat.

Each bot prints to its own console window and appends the same lines,
UTC-stamped, to a UTF-8 log. That replaces wrapping python in PowerShell's
Tee-Object, which on Windows PowerShell 5.1 wrote UTF-16, mixed encodings
into one file, and dressed harmless stderr lines up as NativeCommandError.

The heartbeat is a small file touched from inside the main loop. The
supervisor restarts the script when it goes stale, which is how a HUNG
process -- alive, silent, doing nothing -- gets caught, not just a crashed
one.
"""
import datetime
import os
import sys
import time


class _Tee:
    def __init__(self, stream, fh):
        self.stream, self.fh, self.fresh = stream, fh, True

    def write(self, data):
        try:
            self.stream.write(data)
        except (OSError, ValueError):
            pass                       # console closed: keep logging
        for part in data.splitlines(keepends=True):
            if self.fresh and part.strip():
                ts = datetime.datetime.now(datetime.timezone.utc)
                self.fh.write(f"{ts:%Y-%m-%d %H:%M:%S} ")
            self.fh.write(part)
            self.fresh = part.endswith("\n")
        self.fh.flush()

    def flush(self):
        try:
            self.stream.flush()
        except (OSError, ValueError):
            pass
        self.fh.flush()


def install(log_path, title=None):
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    fh = open(log_path, "a", encoding="utf-8", errors="replace")
    sys.stdout = _Tee(sys.stdout, fh)
    sys.stderr = _Tee(sys.stderr, fh)
    if title and os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleTitleW(title)
        except Exception:
            pass
    print(f"===== start (pid {os.getpid()}) =====")


class Heartbeat:
    """Touch `path` at most once every `every` seconds."""

    def __init__(self, path, every=5.0):
        self.path, self.every, self.last = path, every, 0.0

    def beat(self, force=False):
        now = time.time()
        if not force and now - self.last < self.every:
            return
        self.last = now
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(str(int(now)))
        except OSError:
            pass
