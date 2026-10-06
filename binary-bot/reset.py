"""Archive the current paper history and start a fresh record.

Use this when the watchlist or payout changes, so results from different
settings never get mixed. It NEVER deletes anything -- the old history is
stamped and moved into state/archive/.

    python reset.py "changed watchlist"
"""
import sys

import paper

reason = (sys.argv[1] if len(sys.argv) > 1 else "manual").replace(" ", "_")
dest = paper.archive_state(reason)
if dest:
    print(f"archived -> {dest}")
else:
    print("nothing to archive (no trade history yet)")
