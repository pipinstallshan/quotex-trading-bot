"""Start the paper simulator and its dashboard together.

    python run.py

Then open http://localhost:8766

Everything printed here is also appended to state/bot.log with a UTC
timestamp on every line. The first time this died there was no record of
why, which made the cause unknowable. That will not happen again.
"""
import datetime
import os
import sys
import threading
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "state", "bot.log")


class Tee:
    """Write to the console and to the log file, stamping each new line."""

    def __init__(self, stream, fh):
        self.stream, self.fh, self.fresh = stream, fh, True

    def write(self, data):
        self.stream.write(data)
        for part in data.splitlines(keepends=True):
            if self.fresh and part.strip():
                ts = datetime.datetime.now(datetime.timezone.utc)
                self.fh.write(f"{ts:%Y-%m-%d %H:%M:%S} ")
            self.fh.write(part)
            self.fresh = part.endswith("\n")
        self.fh.flush()

    def flush(self):
        self.stream.flush()
        self.fh.flush()

    def isatty(self):
        return getattr(self.stream, "isatty", lambda: False)()


def run_paper():
    """The simulator loop. If it ever stops, say so loudly -- a silent
    daemon-thread death would leave the dashboard serving stale numbers
    that look live."""
    import paper
    try:
        paper.main()
        print("!! PAPER LOOP RETURNED - no trades are being tracked any "
              "more. The dashboard below is now FROZEN history.", flush=True)
    except BaseException:
        print("!! PAPER LOOP CRASHED - dashboard is now FROZEN history:",
              flush=True)
        traceback.print_exc()


def main():
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    fh = open(LOG, "a", encoding="utf-8", buffering=1)
    sys.stdout = Tee(sys.stdout, fh)
    sys.stderr = Tee(sys.stderr, fh)

    started = datetime.datetime.now(datetime.timezone.utc)
    print(f"\n===== start {started:%Y-%m-%d %H:%M:%S} UTC "
          f"(pid {os.getpid()}) =====")

    import logging
    # The dashboard polls once a second. Its access log would bury the
    # actual trades under ~86k lines a day, so only its errors are kept.
    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    import dashboard
    threading.Thread(target=run_paper, daemon=True).start()
    print(f"dashboard: http://localhost:{dashboard.PORT}")
    print(f"log:       {LOG}\n")
    try:
        dashboard.app.run(port=dashboard.PORT, use_reloader=False)
    finally:
        print(f"===== dashboard stopped "
              f"{datetime.datetime.now(datetime.timezone.utc):%H:%M:%S} "
              f"UTC =====", flush=True)


if __name__ == "__main__":
    main()
