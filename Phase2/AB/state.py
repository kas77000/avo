#!/usr/bin/env python3
"""Today's events, one CSV line each, and the lock that keeps two ticks
from running at once.

    state/20261216.csv
    time,kind,name,event,detail
    18:41:02,out,zip,sent,2026-12-16 18:40:11

A tick reads today's file to know what is done.  It is plain text: delete
a line and the tick does that step again.

    python state.py --self-test
"""

from __future__ import annotations

import csv
import datetime as dt
import os
from pathlib import Path

FIELDS = ["time", "kind", "name", "event", "detail"]


class DayState:
    def __init__(self, path, clock=None):
        self.path = Path(path) if path else None
        self.clock = clock or dt.datetime.now
        self.rows = []
        if self.path and self.path.is_file():
            with self.path.open(newline="", encoding="utf-8") as fh:
                self.rows = [dict(r) for r in csv.DictReader(fh)]

    def add(self, kind, name, event, detail=""):
        row = {"time": f"{self.clock():%H:%M:%S}", "kind": kind,
               "name": name, "event": event, "detail": str(detail)}
        self.rows.append(row)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            new = not self.path.is_file() or self.path.stat().st_size == 0
            with self.path.open("a", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, FIELDS)
                if new:
                    w.writeheader()
                w.writerow(row)

    def has(self, kind, name, event, detail=None) -> bool:
        return any(r["kind"] == kind and r["name"] == name
                   and r["event"] == event
                   and (detail is None or r["detail"] == str(detail))
                   for r in self.rows)

    def last(self, kind, name, event):
        got = [r["detail"] for r in self.rows if r["kind"] == kind
               and r["name"] == name and r["event"] == event]
        return got[-1] if got else None


def day_state(state_dir, day, clock=None) -> DayState:
    return DayState(Path(state_dir) / f"{day:%Y%m%d}.csv", clock)


class Lock:
    """A file holding the owner's pid and start time.  One older than
    stale_min minutes is taken as left behind by a crash."""

    def __init__(self, path, clock=None, stale_min=30):
        self.path = Path(path)
        self.clock = clock or dt.datetime.now
        self.stale = dt.timedelta(minutes=stale_min)
        self.held = False

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_file():
            try:
                since = dt.datetime.strptime(
                    self.path.read_text(encoding="utf-8").split(",")[1].strip(),
                    "%Y-%m-%d %H:%M:%S")
            except (OSError, ValueError, IndexError):
                since = dt.datetime.min
            if self.clock() - since < self.stale:
                return False
        self.path.write_text(f"{os.getpid()},{self.clock():%Y-%m-%d %H:%M:%S}",
                             encoding="utf-8")
        self.held = True
        return True

    def release(self):
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.held = False


def self_test() -> int:
    import tempfile
    ok = True

    def check(name, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print(f"  {'ok  ' if good else 'FAIL'}  {name}"
              + ("" if good else f"   got {got!r}, want {want!r}"))

    now = dt.datetime(2026, 12, 16, 18, 41, 2)
    print("state --self-test\n\nthe day's events")
    with tempfile.TemporaryDirectory() as tmp:
        s = day_state(tmp, now.date(), lambda: now)
        s.add("out", "zip", "sent", "2026-12-16 18:40:11")
        check("the file is named for the day",
              (Path(tmp) / "20261216.csv").is_file(), True)
        again = day_state(tmp, now.date(), lambda: now)
        check("a second reader sees the event",
              again.has("out", "zip", "sent", "2026-12-16 18:40:11"), True)
        check("has() without a detail matches any",
              again.has("out", "zip", "sent"), True)
        check("another detail does not match",
              again.has("out", "zip", "sent", "other"), False)
        again.add("job", "luld_1", "ended", 3)
        again.add("job", "luld_1", "ended", 0)
        check("last() is the latest detail", again.last("job", "luld_1",
                                                         "ended"), "0")
        check("last() of nothing is None", again.last("in", "x", "arrived"),
              None)
        lines = (Path(tmp) / "20261216.csv").read_text().splitlines()
        check("one header, then a line per event",
              (lines[0], len(lines)), (",".join(FIELDS), 4))

    print("\nthe lock")
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "tick.lock"
        a = Lock(p, lambda: now)
        check("the first tick takes it", a.acquire(), True)
        check("a second tick does not",
              Lock(p, lambda: now + dt.timedelta(minutes=5)).acquire(), False)
        check("after 30 minutes it is taken as stale",
              Lock(p, lambda: now + dt.timedelta(minutes=31)).acquire(), True)
        b = Lock(p, lambda: now)
        p.unlink()
        b.acquire()
        b.release()
        check("release removes it", p.exists(), False)

    print("\n" + ("all checks passed" if ok else "SOME CHECKS FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    sys.exit(self_test() if "--self-test" in sys.argv else 0)
