"""Tests for the supervisor's decisions. No real process is started.

    python test_supervisor.py
"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import supervisor as S                                    # noqa: E402

FAILED = []


def check(name, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"        want {want!r}\n        got  {got!r}")
        FAILED.append(name)


class FakeProc:
    def __init__(self, pid=1234, running=True):
        self.pid, self.running = pid, running

    def is_running(self):
        return self.running

    def status(self):
        return "running"

    def children(self, recursive=True):
        return []

    def kill(self):
        self.running = False

    def wait(self, timeout=None):
        return 0

    def create_time(self):
        return time.time() - 100


def touch(path, age):
    with open(path, "w") as f:
        f.write("x")
    t = time.time() - age
    os.utime(path, (t, t))


def make_bot(tmp, stale=60, grace=30):
    return S.Bot("mirror", "qx_mirror.py", tmp,
                 os.path.join(tmp, "hb"), stale=stale, grace=grace)


def main():
    tmp = tempfile.mkdtemp()
    now = time.time()
    print("\nBot.check")
    b = make_bot(tmp)
    check("never started -> crashed", b.check(now), "crashed")

    b.proc = FakeProc()
    b.grace_until = now + 10
    check("running inside start-up grace -> wait", b.check(now), "wait")

    b.grace_until = now - 1
    touch(b.hb_path, 5)
    check("running, fresh heartbeat -> ok", b.check(now), "ok")

    touch(b.hb_path, 120)
    check("running, stale heartbeat -> HUNG", b.check(now), "hung")

    os.remove(b.hb_path)
    check("running past grace, no heartbeat at all -> HUNG",
          b.check(now), "hung")

    b.proc.running = False
    check("process gone -> crashed", b.check(now), "crashed")

    print("\nbackoff")
    b = make_bot(tmp)
    check("first restart is immediate", b.backoff(now), (0, 0))
    b.restarts = [now - 5, now - 60]
    check("two recent restarts -> 30s", b.backoff(now)[0], 30)
    b.restarts = [now - 5000]
    check("old restarts are forgotten", b.backoff(now), (0, 0))
    b.restarts = [now - i for i in range(10)]
    check("capped at 5 minutes", b.backoff(now)[0], 300)

    print("\nSupervisor.tend (start is stubbed)")
    sup = S.Supervisor.__new__(S.Supervisor)
    sup.alerts = {}
    sup.log = lambda m: None
    started = []

    def fake_start(self, t):
        self.proc = FakeProc(pid=900 + len(started))
        self.grace_until = t + self.grace
        self.state = "starting"
        started.append(t)
        return self.proc.pid

    S.Bot.start = fake_start
    b = make_bot(tmp)
    sup.tend(b, now)
    check("a bot never started is started at once", len(started), 1)

    b.proc.running = False                    # it crashes
    sup.tend(b, now + 1)
    check("first crash waits 10s", (len(started), b.next_try - (now + 1)),
          (1, 10))
    sup.tend(b, now + 5)
    check("...still waiting at +5s", len(started), 1)
    sup.tend(b, now + 12)
    check("...restarted at +12s", len(started), 2)

    b.grace_until = now                       # past grace
    touch(b.hb_path, 500)                     # heartbeat stale
    sup.tend(b, now + 20)
    check("a hung bot is killed and counted", (b.proc, len(b.restarts)),
          (None, 2))

    print("\nplanned restarts do not count as failures")
    b = make_bot(tmp)
    b.proc = FakeProc()
    sup.restart(b, now, "after sleep")
    check("restart after sleep is not counted", len(b.restarts), 0)
    sup.restart(b, now, "crash", count=True)
    check("a counted restart is counted", len(b.restarts), 1)

    print("\ntrading session (12:00-21:00 UTC, opens 15 min early, closes 20 late)")
    import calendar
    def at(y, mo, d, h, mi):
        return calendar.timegm((y, mo, d, h, mi, 0))
    # 2026-10-05 is a Monday, 10-09 Friday, 10-10 Saturday
    check("Mon 11:44 closed", S.in_session(at(2026, 10, 5, 11, 44)), False)
    check("Mon 11:45 open", S.in_session(at(2026, 10, 5, 11, 45)), True)
    check("Mon 17:00 open", S.in_session(at(2026, 10, 5, 17, 0)), True)
    check("Mon 21:19 still open (last trades settling)",
          S.in_session(at(2026, 10, 5, 21, 19)), True)
    check("Mon 21:20 closed", S.in_session(at(2026, 10, 5, 21, 20)), False)
    check("Sat 14:00 closed (weekend)", S.in_session(at(2026, 10, 10, 14, 0)),
          False)
    check("Sun 14:00 closed (weekend)", S.in_session(at(2026, 10, 11, 14, 0)),
          False)
    check("Mon 03:00 -> next start Mon 11:45",
          S.next_open(at(2026, 10, 5, 3, 0)), at(2026, 10, 5, 11, 45))
    check("Mon 22:00 -> next start Tue 11:45",
          S.next_open(at(2026, 10, 5, 22, 0)), at(2026, 10, 6, 11, 45))
    check("Fri 22:00 -> next start Mon 11:45, skipping the weekend",
          S.next_open(at(2026, 10, 9, 22, 0)), at(2026, 10, 12, 11, 45))

    print()
    if FAILED:
        print(f"{len(FAILED)} FAILED")
        sys.exit(1)
    print("all pass")


if __name__ == "__main__":
    main()


def test_supervisor_regression():
    global FAILED
    FAILED[:] = []
    main()
