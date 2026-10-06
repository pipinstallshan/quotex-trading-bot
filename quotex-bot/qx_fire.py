"""Place one demo trade on EVERY real pair paying at or above 80%, now.

No RSI, no waiting for a setup. The point is to confirm the order path
works end to end on live qualifying instruments: select, subscribe, send
orders/open over the socket, and see the fill come back.

DEMO ONLY -- the account is re-checked before every single order.

    python qx_fire.py              one trade per qualifying pair
    python qx_fire.py --dir put    all PUT instead of alternating
"""
import sys
import time

from qx_chrome import debugger
from qx_live import MIN_PAYOUT, Quotex


def main():
    forced = None
    if "--dir" in sys.argv:
        forced = sys.argv[sys.argv.index("--dir") + 1].lower()

    if not debugger():
        print("no debuggable Chrome. Run qx_chrome.py first.")
        return

    q = Quotex()
    try:
        for _ in range(30):
            time.sleep(2)
            q.drain()
            if q.payouts:
                break
        demo, label = q.is_demo()
        print(f"account: {label}   balance: {q.balance}")
        if not demo:
            print("REFUSING: not a confirmed demo account.")
            return

        qual = q.qualifying()          # real only, >= MIN_PAYOUT, best first
        print(f"{len(qual)} real pairs at >= {MIN_PAYOUT}%\n")
        if not qual:
            print("nothing qualifies right now.")
            return

        for i, (asset, pay, _kind) in enumerate(qual):
            q.subscribe(asset)
            direction = forced or ("call" if i % 2 == 0 else "put")
            res = q.order(asset, direction)
            ok = bool(res and res.get("ok"))
            print(f"  {asset:10s} {pay:3d}%  {direction.upper():4s}  "
                  f"{'sent' if ok else 'FAILED ' + str(res)}", flush=True)
            time.sleep(1.5)
            q.drain()

        print("\nwaiting for fills...")
        for _ in range(20):
            time.sleep(3)
            q.drain()
            if len(q.open_orders) >= len(qual):
                break
        print(f"open orders confirmed by the broker: {len(q.open_orders)}")
        for oid, o in q.open_orders.items():
            print(f"  {o.get('asset'):10s} {o.get('amount')}  "
                  f"pay {o.get('percentProfit')}%  id {str(oid)[:8]}")
    finally:
        q.drain()
        q.close()


if __name__ == "__main__":
    main()
