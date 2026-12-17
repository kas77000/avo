#!/usr/bin/env python3
"""The three lists, and every rule of what is due.  Pure: the clock, the
file's time and the day's state are passed in.

    config/out.csv    Name,Folder,File,DelayMin,From,Until
    config/in.csv     Name,Folder,File,From,Until[,SaveTo]
    config/jobs.csv   Name,Command,Needs,NotBefore,Until

Times are HH:MM, the machine's clock (HKT).  {YYYYMMDD} in a file name is
the day.  See ../DESIGN.md.

    python schedule.py --self-test
"""

from __future__ import annotations

import csv
import datetime as dt
import re
from dataclasses import dataclass
from pathlib import Path


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Out:
    name: str
    folder: str
    file: str
    delay_min: int
    start: dt.time
    until: dt.time


@dataclass(frozen=True)
class In:
    name: str
    folder: str
    file: str
    start: dt.time | None      # None: on change ("*"), see on_change()
    until: dt.time | None
    save_to: str = ""


@dataclass(frozen=True)
class Job:
    name: str
    command: str
    needs: tuple
    not_before: dt.time
    until: dt.time


HEADERS = {
    "out": ["Name", "Folder", "File", "DelayMin", "From", "Until"],
    "in": ["Name", "Folder", "File", "From", "Until"],
    "jobs": ["Name", "Command", "Needs", "NotBefore", "Until"],
}


def _hhmm(value, where) -> dt.time:
    if not re.fullmatch(r"\d{2}:\d{2}", value or ""):
        raise ConfigError(f"{where}: '{value}' is not a time HH:MM")
    try:
        return dt.datetime.strptime(value, "%H:%M").time()
    except ValueError:
        raise ConfigError(f"{where}: '{value}' is not a time HH:MM")


def _rows(path: Path, header):
    if not path.is_file():
        raise ConfigError(f"{path} does not exist")
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        got = [h.strip() for h in (reader.fieldnames or [])]
        if got != header:
            raise ConfigError(f"{path.name}: header is {','.join(got)}, "
                              f"want {','.join(header)}")
        rows = [{k.strip(): (v or "").strip() for k, v in r.items()}
                for r in reader]
    rows = [r for r in rows if any(r.values())]
    names = [r["Name"] for r in rows]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise ConfigError(f"{path.name}: Name used twice: {', '.join(dup)}")
    if any(not n for n in names):
        raise ConfigError(f"{path.name}: a row has no Name")
    return rows


def load(config_dir, side="ab"):
    d = Path(config_dir)
    outs = []
    for r in _rows(d / "out.csv", HEADERS["out"]):
        where = f"out.csv {r['Name']}"
        if not r["DelayMin"].isdigit():
            raise ConfigError(f"{where}: DelayMin '{r['DelayMin']}' is not "
                              f"a whole number of minutes")
        outs.append(Out(r["Name"], r["Folder"], r["File"], int(r["DelayMin"]),
                        _hhmm(r["From"], where), _hhmm(r["Until"], where)))
    in_header = HEADERS["in"] + (["SaveTo"] if side == "ab" else [])
    ins = []
    for r in _rows(d / "in.csv", in_header):
        where = f"in.csv {r['Name']}"
        if (r["From"], r["Until"]) == ("*", "*"):
            start = until = None
        else:
            start, until = _hhmm(r["From"], where), _hhmm(r["Until"], where)
        ins.append(In(r["Name"], r["Folder"], r["File"], start, until,
                      r.get("SaveTo", "")))
    in_names = {i.name for i in ins}
    changing = {i.name for i in ins if on_change(i)}
    jobs = []
    for r in _rows(d / "jobs.csv", HEADERS["jobs"]):
        where = f"jobs.csv {r['Name']}"
        needs = tuple(n.strip() for n in r["Needs"].split("|") if n.strip())
        unknown = [n for n in needs if n not in in_names]
        if unknown:
            raise ConfigError(f"{where}: Needs {', '.join(unknown)}, not a "
                              f"Name of in.csv")
        waits = [n for n in needs if n in changing]
        if waits:
            raise ConfigError(f"{where}: Needs {', '.join(waits)}, a file "
                              f"fetched on change (*), which may not come "
                              f"today: leave it out of Needs")
        jobs.append(Job(r["Name"], r["Command"], needs,
                        _hhmm(r["NotBefore"], where),
                        _hhmm(r["Until"], where)))
    return outs, ins, jobs


def fill(pattern: str, day: dt.date) -> str:
    return pattern.replace("{YYYYMMDD}", f"{day:%Y%m%d}")


def at(day: dt.date, t: dt.time) -> dt.datetime:
    return dt.datetime.combine(day, t)


def workday(day: dt.date) -> bool:
    return day.weekday() < 5


def stamp(t: dt.datetime) -> str:
    return f"{t:%Y-%m-%d %H:%M:%S}"


# -- out ------------------------------------------------------------------

def out_due(row: Out, day, now, mtime, state):
    """The file's stamp when it should be sent now, else None: now in the
    window, the file modified in the window, DelayMin old, that version
    not sent yet."""
    if mtime is None:
        return None
    lo, hi = at(day, row.start), at(day, row.until)
    if not (lo <= now <= hi and lo <= mtime <= hi):
        return None
    if now - mtime < dt.timedelta(minutes=row.delay_min):
        return None
    s = stamp(mtime)
    return None if state.has("out", row.name, "sent", s) else s


def out_late(row: Out, day, now, state) -> bool:
    return (now > at(day, row.until)
            and not state.has("out", row.name, "sent")
            and not state.has("out", row.name, "alert", "late"))


# -- in -------------------------------------------------------------------

def on_change(row) -> bool:
    """From and Until both "*": a file that changes now and then (a list
    updated monthly, say).  Looked for on every tick, fetched whenever its
    time differs from the copy kept, never late."""
    return row.start is None


def in_check_due(row: In, day, now, state) -> bool:
    """Look for it from From, until it has arrived - after Until too, so
    a late file is still seen (and `now-in` mailed)."""
    if on_change(row):
        return True
    return now >= at(day, row.start) and not state.has("in", row.name,
                                                       "arrived")


def in_late(row: In, day, now, state) -> bool:
    if on_change(row):
        return False
    return (now > at(day, row.until)
            and not state.has("in", row.name, "arrived")
            and not state.has("in", row.name, "alert", "late"))


def now_in(row: In, state) -> bool:
    return (state.has("in", row.name, "alert", "late")
            and state.has("in", row.name, "arrived")
            and not state.has("in", row.name, "alert", "now-in"))


# -- jobs -----------------------------------------------------------------

def job_due(job: Job, day, now, state) -> bool:
    return (not state.has("job", job.name, "started")
            and at(day, job.not_before) <= now <= at(day, job.until)
            and all(state.has("in", n, "arrived") for n in job.needs))


def job_alert(job: Job, day, now, state):
    if (not state.has("job", job.name, "started") and now > at(day, job.until)
            and not state.has("job", job.name, "alert", "not-started")):
        return "not-started"
    code = state.last("job", job.name, "ended")
    if (code is not None and code != "0"
            and not state.has("job", job.name, "alert", "failed")):
        return "failed"
    return None


def self_test() -> int:
    import tempfile
    from state import DayState
    ok = True

    def check(name, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print(f"  {'ok  ' if good else 'FAIL'}  {name}"
              + ("" if good else f"   got {got!r}, want {want!r}"))

    day = dt.date(2026, 12, 16)
    T = lambda h, m, s=0: dt.datetime(2026, 12, 16, h, m, s)  # noqa: E731
    print("schedule --self-test\n\nthe lists")
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "out.csv").write_text(
            "Name,Folder,File,DelayMin,From,Until\n"
            "zip,C:/x,phase1-{YYYYMMDD}.zip,1,18:15,19:15\n", encoding="utf-8")
        (d / "in.csv").write_text(
            "Name,Folder,File,From,Until,SaveTo\n"
            "cc,sg,CrossCode.csv,06:00,07:00,C:/share\n", encoding="utf-8")
        (d / "jobs.csv").write_text(
            "Name,Command,Needs,NotBefore,Until\n"
            "luld_1,python x.py,cc,07:00,07:25\n", encoding="utf-8")
        outs, ins, jobs = load(d)
        check("one row of each", (len(outs), len(ins), len(jobs)), (1, 1, 1))
        check("a time is a time", outs[0].start, dt.time(18, 15))
        check("Needs is a tuple of in names", jobs[0].needs, ("cc",))
        check("SaveTo is read on AB", ins[0].save_to, "C:/share")
        (d / "jobs.csv").write_text(
            "Name,Command,Needs,NotBefore,Until\n"
            "luld_1,python x.py,nope,07:00,07:25\n", encoding="utf-8")
        try:
            load(d)
            got = "no error"
        except ConfigError as e:
            got = str(e)
        check("a Need that is not an in row is refused", got,
              "jobs.csv luld_1: Needs nope, not a Name of in.csv")
        (d / "jobs.csv").write_text(
            "Name,Command,Needs,NotBefore,Until\n"
            "luld_1,python x.py,cc,7:00,07:25\n", encoding="utf-8")
        try:
            load(d)
            got = "no error"
        except ConfigError as e:
            got = str(e)
        check("a time that is not HH:MM is refused", got,
              "jobs.csv luld_1: '7:00' is not a time HH:MM")

    print("\nnames and days")
    check("{YYYYMMDD} is the day", fill("phase1-{YYYYMMDD}.zip", day),
          "phase1-20261216.zip")
    check("Saturday is not a workday", workday(dt.date(2026, 12, 19)), False)

    print("\nout: delay, window, a rewritten file")
    row = Out("zip", "C:/x", "z.zip", 1, dt.time(18, 15), dt.time(19, 15))
    s = DayState(None, lambda: T(18, 50))
    check("not there: nothing", out_due(row, day, T(18, 50), None, s), None)
    check("younger than DelayMin: wait",
          out_due(row, day, T(18, 40, 30), T(18, 40), s), None)
    check("DelayMin old: send, with its stamp",
          out_due(row, day, T(18, 41), T(18, 40), s), "2026-12-16 18:40:00")
    check("modified before the window: not today's",
          out_due(row, day, T(18, 20), T(17, 0), s), None)
    s.add("out", "zip", "sent", "2026-12-16 18:40:00")
    check("that version sent: nothing",
          out_due(row, day, T(18, 50), T(18, 40), s), None)
    check("rewritten: sent again",
          out_due(row, day, T(18, 50), T(18, 45), s), "2026-12-16 18:45:00")
    check("sent once: never late", out_late(row, day, T(19, 30), s), False)
    s2 = DayState(None, lambda: T(19, 16))
    check("not sent by Until: late", out_late(row, day, T(19, 16), s2), True)
    s2.add("out", "zip", "alert", "late")
    check("late is said once", out_late(row, day, T(19, 17), s2), False)

    print("\nin: from From, late, and late but in after all")
    irow = In("luld_1", "C:/in", "limitUpDown.csv", dt.time(7, 35),
              dt.time(7, 50))
    s = DayState(None, lambda: T(7, 0))
    check("before From: not looked for", in_check_due(irow, day, T(7, 0), s),
          False)
    check("from From: looked for", in_check_due(irow, day, T(7, 36), s), True)
    check("after Until: still looked for",
          in_check_due(irow, day, T(9, 0), s), True)
    check("not in by Until: late", in_late(irow, day, T(7, 51), s), True)
    s.add("in", "luld_1", "alert", "late")
    s.add("in", "luld_1", "arrived", "2026-12-16 07:58:00")
    check("then in: now-in", now_in(irow, s), True)
    check("arrived: no longer looked for", in_check_due(irow, day, T(8, 0), s),
          False)

    print("\nin: on change (*)")
    crow = In("hkex_cas", "sg", "hk-hkex-cas.csv", None, None)
    s = DayState(None, lambda: T(0, 1))
    check("looked for at any time", in_check_due(crow, day, T(0, 1), s), True)
    s.add("in", "hkex_cas", "arrived", "x")
    check("and still after it came", in_check_due(crow, day, T(9, 0), s), True)
    check("never late", in_late(crow, day, T(23, 59),
                                DayState(None, lambda: T(0, 1))), False)
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "out.csv").write_text("Name,Folder,File,DelayMin,From,Until\n")
        (d / "in.csv").write_text(
            "Name,Folder,File,From,Until,SaveTo\n"
            "cc,sg,CrossCode.csv,06:00,07:00,C:/s\n"
            "cas,sg,hk-hkex-cas.csv,*,*,C:/s\n")
        (d / "jobs.csv").write_text("Name,Command,Needs,NotBefore,Until\n"
                                    "td,x,cc,07:00,07:30\n")
        _o, ins, _j = load(d)
        check("* * loads as on change",
              [on_change(i) for i in ins], [False, True])
        (d / "jobs.csv").write_text("Name,Command,Needs,NotBefore,Until\n"
                                    "td,x,cc|cas,07:00,07:30\n")
        try:
            load(d)
            got = "no error"
        except ConfigError as e:
            got = str(e).split(",")[0]
        check("a job may not wait on one", got, "jobs.csv td: Needs cas")

    print("\njobs: inputs, window, once, alerts")
    job = Job("luld_1", "x", ("cc",), dt.time(7, 0), dt.time(7, 25))
    s = DayState(None, lambda: T(7, 5))
    check("input missing: wait", job_due(job, day, T(7, 5), s), False)
    s.add("in", "cc", "arrived", "x")
    check("input in, in the window: start", job_due(job, day, T(7, 5), s),
          True)
    check("before NotBefore: wait", job_due(job, day, T(6, 59), s), False)
    free = Job("td_1", "x", (), dt.time(7, 0), dt.time(7, 25))
    e = DayState(None, lambda: T(7, 0))
    check("no Needs: starts at NotBefore, on the latest copies",
          (job_due(free, day, T(6, 59), e), job_due(free, day, T(7, 0), e)),
          (False, True))
    s.add("job", "luld_1", "started")
    check("started: not again", job_due(job, day, T(7, 6), s), False)
    check("running, no alert", job_alert(job, day, T(7, 6), s), None)
    s.add("job", "luld_1", "ended", 2)
    check("a non-zero exit: failed", job_alert(job, day, T(7, 7), s), "failed")
    s.add("job", "luld_1", "alert", "failed")
    check("said once", job_alert(job, day, T(7, 8), s), None)
    s = DayState(None, lambda: T(7, 26))
    check("never started by Until: not-started",
          job_alert(job, day, T(7, 26), s), "not-started")

    print("\n" + ("all checks passed" if ok else "SOME CHECKS FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    sys.exit(self_test() if "--self-test" in sys.argv else 0)
