"""Attach, drain, and log closed deals. Nothing is ordered.

Placing a trade and then disconnecting loses the result: the close arrives
up to a minute later and only a connected socket records it. The broker
replays its closed-deals history on connect, so this picks up what was
missed as well as what is still to settle.
"""
import sys
import time

from qx_chrome import debugger
from qx_live import Quotex


def main():
    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 120
    if not debugger():
        print("no debuggable Chrome.")
        return
    q = Quotex()
    try:
        end = time.time() + secs
        while time.time() < end:
            time.sleep(3)
            q.drain()
        print(f"\nstill open: {len(q.open_orders)}")
    finally:
        q.drain()
        q.close()


if __name__ == "__main__":
    main()
