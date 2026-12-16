# Phase2 AB (Python) Implementation Plan

> **Changed after this plan was executed (2026-12-16):** AB reaches its transfer server over SFTP first, with paramiko and the service account's password (`xfer.py`, `Sftp`), and curl second (`curl_xfer.py`, the code of Task 4 below), chosen by `XFER = "sftp" | "curl"`. Settings: `XFER`, `ACCOUNT`, `PASSWORD`, `SFTP_HOST`, `SFTP_PORT`, `SFTP_KNOWN_HOSTS`, `BASE_URL`, `CURL_EXE`.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `Phase2/AB/tick.py`, run every minute on AB, uploads the files AB sends to SG, downloads the files SG sends to AB, starts the jobs whose inputs are in, and mails an alert when anything is late or fails.

**Architecture:** One short script per minute (Windows Task Scheduler) reads three CSV lists (`out`, `in`, `jobs`) and today's state file, does what is due, records it, and exits. Every decision is a pure function of (row, day, now, state, file time), so it is tested with a frozen clock. curl is called through one injectable runner, replaced by a local fake server in the self-tests. The spec is `Phase2/DESIGN.md`.

**Tech Stack:** Python 3.13 standard library only (curl.exe as shipped with Windows 10+), no pytest: each module has `--self-test`, as in Phase1.

## Global Constraints

- The repository is PUBLIC. No host, account, password, port, folder name of the transfer server, or target ID in any committed file: they live in `local_settings.py` (gitignored). Examples use `transfer.example.invalid`, `CHANGEME`, `C:/path/to/...`.
- All times are the machine's clock, HKT, `HH:MM`. A file name may carry `{YYYYMMDD}`, today's date.
- Weekends (Saturday, Sunday) do nothing. Holidays are not known.
- The password is never on a command line: curl reads it with `-K -` from standard input.
- Log lines use Phase1's levels: `..` info, `ok` done, `!!` look at it, `XX` failure.
- Each module ends with `all checks passed` or `SOME CHECKS FAILED` under `--self-test` and exits 0 or 1.
- Commit after each task. Push only when every self-test passed (`fails=0; ... || fails=1; [ "$fails" = 0 ] && git push`), never in a `;` chain.

---

## File Structure

```
Phase2/AB/
  settings.py                 the settings and their defaults, strict (copied pattern from Phase1/AB/settings.py)
  local_settings.py.example   what to fill in
  logs.py                     copied verbatim from Phase1/AB/logs.py
  mailer.py                   copied verbatim from Phase1/AB/mailer.py
  state.py                    today's event file, and the tick lock
  schedule.py                 the three lists, and every rule of what is due (pure)
  xfer.py                     curl: upload, Last-Modified, download (one injectable runner)
  jobs.py                     start a job detached; run one and give its exit code
  tick.py                     the tick, --send, --try, --dry-run, --run-job
  config/out.csv, in.csv, jobs.csv   examples, placeholders only
  README.md                   install, Task Scheduler, the lists, the alerts
```

---

### Task 1: Scaffold: settings, logs, mailer

**Files:**
- Create: `Phase2/AB/settings.py`, `Phase2/AB/local_settings.py.example`
- Create (copy): `Phase2/AB/logs.py` from `Phase1/AB/logs.py`, `Phase2/AB/mailer.py` from `Phase1/AB/mailer.py`

**Interfaces:**
- Produces: `settings.load() -> dict`, `settings.require(cfg, *names)`, `settings.SettingError`; `logs.Log(path=None, stamps=True, clock=None)` with `.info/.ok/.warn/.fail/.kv/.close`; `mailer.send(subject, body, host, sender, to, attachments=())`.

- [ ] **Step 1: Copy the two helpers**

```bash
cp Phase1/AB/logs.py Phase2/AB/logs.py
cp Phase1/AB/mailer.py Phase2/AB/mailer.py
```

- [ ] **Step 2: Write `Phase2/AB/settings.py`**

```python
#!/usr/bin/env python3
"""Settings, from local_settings.py beside this file.

STRICT, as in Phase1: a name nothing here defines is an ERROR, so a typo
fails loudly instead of the files going nowhere.

    python settings.py --self-test
"""

from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).resolve().parent

DEFAULTS = {
    #  AB's web transfer server: https://host, no trailing slash.
    "BASE_URL": "",
    "ACCOUNT": "",
    "PASSWORD": "",
    #  The folder of the transfer server that uploads go to.  Found with
    #  `python tick.py --try FOLDER`.
    "UPLOAD_DIR": "",
    "CURL_EXE": "curl",
    #  The three lists, and where the day's state and logs go.
    "CONFIG_DIR": str(HERE / "config"),
    "STATE_DIR": str(HERE / "state"),
    "LOG_DIR": str(HERE / "logs"),
    #  The Python that runs jobs (`--run-job`).  Blank: this one.
    "PYTHON_EXE": "",
    "SMTP_HOST": "",
    "EMAIL_FROM": "",
    "EMAIL_TO": [],
}


class SettingError(Exception):
    pass


def merge(module) -> dict:
    out = dict(DEFAULTS)
    unknown = [n for n in dir(module)
               if not n.startswith("_") and n not in DEFAULTS]
    if unknown:
        raise SettingError(
            f"local_settings.py sets {', '.join(sorted(unknown))}, which no "
            f"script here defines.  Known settings are "
            f"{', '.join(sorted(DEFAULTS))}.")
    for name in DEFAULTS:
        if hasattr(module, name):
            out[name] = getattr(module, name)
    return out


def load() -> dict:
    try:
        import local_settings
    except ImportError:
        raise SettingError(
            "local_settings.py not found.  Copy local_settings.py.example "
            "beside it and fill it in.")
    return merge(local_settings)


def require(cfg: dict, *names) -> None:
    missing = [n for n in names if not str(cfg.get(n, "")).strip()]
    if missing:
        raise SettingError(
            f"{', '.join(missing)} not set in local_settings.py")


def self_test() -> int:
    import types
    ok = True

    def check(name, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print(f"  {'ok  ' if good else 'FAIL'}  {name}"
              + ("" if good else f"   got {got!r}, want {want!r}"))

    print("settings --self-test\n")
    m = types.SimpleNamespace(BASE_URL="https://x.invalid", UPLOAD_DIR="out")
    cfg = merge(m)
    check("a set name is taken", cfg["UPLOAD_DIR"], "out")
    check("an unset one keeps its default", cfg["CURL_EXE"], "curl")
    try:
        merge(types.SimpleNamespace(UPLAOD_DIR="out"))
        got = "no error"
    except SettingError as e:
        got = "UPLAOD_DIR" in str(e)
    check("a typo is an error that names it", got, True)
    try:
        require(cfg, "BASE_URL", "ACCOUNT")
        got = "no error"
    except SettingError as e:
        got = str(e)
    check("require names what is missing", got,
          "ACCOUNT not set in local_settings.py")
    print("\n" + ("all checks passed" if ok else "SOME CHECKS FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    sys.exit(self_test() if "--self-test" in sys.argv else 0)
```

- [ ] **Step 3: Write `Phase2/AB/local_settings.py.example`**

```python
#  Copy to local_settings.py and fill in.  local_settings.py is gitignored:
#  the repository is public, so nothing below ever goes into git.
#  STRICT: a name settings.py does not define is an error.

BASE_URL = "https://transfer.example.invalid"   # no trailing slash
ACCOUNT = "CHANGEME"
PASSWORD = "CHANGEME"
UPLOAD_DIR = "CHANGEME"          # found with: python tick.py --try FOLDER

#  Optional.
#  CURL_EXE = r"C:\Windows\System32\curl.exe"
#  STATE_DIR = r"C:\path\to\phase2\state"
#  LOG_DIR = r"C:\path\to\phase2\logs"
#  PYTHON_EXE = r"C:\path\to\python.exe"

SMTP_HOST = ""
EMAIL_FROM = ""
EMAIL_TO = []                     # a list: ["desk@example.invalid"]
```

- [ ] **Step 4: Run the self-tests**

Run: `cd Phase2/AB && python settings.py --self-test && python logs.py --self-test && python mailer.py --self-test`
Expected: three `all checks passed`.

- [ ] **Step 5: Commit**

```bash
git add Phase2/AB/settings.py Phase2/AB/local_settings.py.example Phase2/AB/logs.py Phase2/AB/mailer.py
git commit -m "feat(phase2-ab): settings, log and mailer"
```

---

### Task 2: state.py: today's events, and the lock

**Files:**
- Create: `Phase2/AB/state.py`

**Interfaces:**
- Produces:
  - `DayState(path: Path | None, clock)`: `.add(kind, name, event, detail="")`, `.has(kind, name, event, detail=None) -> bool`, `.last(kind, name, event) -> str | None`. `kind` is `out`, `in` or `job`. Events: `sent`, `send-failed`, `arrived`, `started`, `ended` (detail = exit code), `alert` (detail = `late`, `not-started`, `failed`, `now-in`).
  - `day_state(state_dir, day, clock) -> DayState`, the file `state_dir/YYYYMMDD.csv`.
  - `Lock(path: Path, clock, stale_min=30)`: `.acquire() -> bool`, `.release()`.

- [ ] **Step 1: Write the module with its self-test first (the tests fail until the class bodies exist)**

```python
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
```

- [ ] **Step 2: Run it**

Run: `cd Phase2/AB && python state.py --self-test`
Expected: `all checks passed`.

- [ ] **Step 3: Commit**

```bash
git add Phase2/AB/state.py
git commit -m "feat(phase2-ab): the day's state file and the tick lock"
```

---

### Task 3: schedule.py: the three lists and every rule

**Files:**
- Create: `Phase2/AB/schedule.py`

**Interfaces:**
- Consumes: `state.DayState` (`.has`, `.last`).
- Produces:
  - `Out(name, folder, file, delay_min: int, start: time, until: time)`
  - `In(name, folder, file, start: time, until: time, save_to: str)`
  - `Job(name, command, needs: tuple, not_before: time, until: time)`
  - `load(config_dir, side="ab") -> (list[Out], list[In], list[Job])`, raising `ConfigError`. On `side="ab"`, `in.csv` must have `SaveTo`; on `"nova"` it must not.
  - `fill(pattern, day) -> str`, `at(day, t) -> datetime`, `workday(day) -> bool`, `stamp(t: datetime) -> str` (`%Y-%m-%d %H:%M:%S`).
  - `out_due(row, day, now, mtime, state) -> str | None` (the stamp to send, or None)
  - `out_late(row, day, now, state) -> bool`
  - `in_check_due(row, day, now, state) -> bool`
  - `in_late(row, day, now, state) -> bool`
  - `now_in(row, state) -> bool`
  - `job_due(job, day, now, state) -> bool`
  - `job_alert(job, day, now, state) -> str | None` (`"not-started"`, `"failed"` or None)

- [ ] **Step 1: Write the module, its rules and self-test**

```python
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
    start: dt.time
    until: dt.time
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
        ins.append(In(r["Name"], r["Folder"], r["File"],
                      _hhmm(r["From"], where), _hhmm(r["Until"], where),
                      r.get("SaveTo", "")))
    in_names = {i.name for i in ins}
    jobs = []
    for r in _rows(d / "jobs.csv", HEADERS["jobs"]):
        where = f"jobs.csv {r['Name']}"
        needs = tuple(n.strip() for n in r["Needs"].split("|") if n.strip())
        unknown = [n for n in needs if n not in in_names]
        if unknown:
            raise ConfigError(f"{where}: Needs {', '.join(unknown)}, not a "
                              f"Name of in.csv")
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

def in_check_due(row: In, day, now, state) -> bool:
    """Look for it from From, until it has arrived - after Until too, so
    a late file is still seen (and `now-in` mailed)."""
    return now >= at(day, row.start) and not state.has("in", row.name,
                                                       "arrived")


def in_late(row: In, day, now, state) -> bool:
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

    print("\njobs: inputs, window, once, alerts")
    job = Job("luld_1", "x", ("cc",), dt.time(7, 0), dt.time(7, 25))
    s = DayState(None, lambda: T(7, 5))
    check("input missing: wait", job_due(job, day, T(7, 5), s), False)
    s.add("in", "cc", "arrived", "x")
    check("input in, in the window: start", job_due(job, day, T(7, 5), s),
          True)
    check("before NotBefore: wait", job_due(job, day, T(6, 59), s), False)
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
```

- [ ] **Step 2: Run it**

Run: `cd Phase2/AB && python schedule.py --self-test`
Expected: `all checks passed`.

- [ ] **Step 3: Commit**

```bash
git add Phase2/AB/schedule.py
git commit -m "feat(phase2-ab): the out, in and jobs lists, and what is due when"
```

---

### Task 4: xfer.py: curl, behind one runner

**Files:**
- Create: `Phase2/AB/xfer.py`

**Interfaces:**
- Produces:
  - `XferError(Exception)`
  - `Curl(cfg: dict, run=None)`; `run(args: list, stdin: str) -> (returncode, stdout, stderr)`
  - `Curl.url(folder, name) -> str`
  - `Curl.upload(local: Path, folder: str, name: str) -> None`
  - `Curl.last_modified(folder, name) -> (exists: bool, lm: datetime | None)`; lm is local (HKT), naive
  - `Curl.download(folder, name, dest: Path) -> None` (via `dest.part`, then renamed)
  - `FakeServer(root: Path, base: str, last_modified=True)`: a callable `run` for tests; `.calls` is the list of `(args, stdin)`.

- [ ] **Step 1: Write the module and its self-test**

```python
#!/usr/bin/env python3
"""curl against AB's web transfer server: upload, Last-Modified, download.

Every call goes through one runner, `run(args, stdin)`, so the self-tests
put a local folder behind it (FakeServer).  The password is never in the
arguments: curl reads `user = "account:password"` from its standard input
(`-K -`).  -f makes an HTTP error (404 among them) a non-zero exit, 22.

    python xfer.py --self-test
"""

from __future__ import annotations

import datetime as dt
import email.utils
import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote, unquote

CURL_HTTP_ERROR = 22


class XferError(Exception):
    pass


def _run(args, stdin):
    p = subprocess.run(args, input=stdin, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def _conf_value(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


class Curl:
    def __init__(self, cfg, run=None):
        self.exe = cfg.get("CURL_EXE") or "curl"
        self.base = cfg["BASE_URL"].rstrip("/")
        self.user = f"{cfg['ACCOUNT']}:{cfg['PASSWORD']}"
        self.run = run or _run

    def url(self, folder, name) -> str:
        path = "/".join(p for p in (folder.strip("/"), name) if p)
        return f"{self.base}/{quote(path, safe='/')}"

    def _call(self, *args):
        conf = f'user = "{_conf_value(self.user)}"\n'
        return self.run([self.exe, "-sS", "-f", "-K", "-", *args], conf)

    def upload(self, local, folder, name):
        rc, _out, err = self._call("-T", str(local), self.url(folder, name))
        if rc != 0:
            raise XferError(f"upload {name} to {folder}: curl exit {rc}: "
                            f"{err.strip()}")

    def last_modified(self, folder, name):
        rc, out, err = self._call("-I", self.url(folder, name))
        if rc == CURL_HTTP_ERROR:
            return False, None
        if rc != 0:
            raise XferError(f"ask for {folder}/{name}: curl exit {rc}: "
                            f"{err.strip()}")
        lm = None
        for line in out.splitlines():          # the last header block wins
            if line.lower().startswith("last-modified:"):
                try:
                    lm = (email.utils.parsedate_to_datetime(
                        line.split(":", 1)[1].strip())
                          .astimezone().replace(tzinfo=None))
                except (TypeError, ValueError):
                    lm = None
        return True, lm

    def download(self, folder, name, dest):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        rc, _out, err = self._call("-o", str(part), self.url(folder, name))
        if rc != 0:
            raise XferError(f"download {folder}/{name}: curl exit {rc}: "
                            f"{err.strip()}")
        os.replace(part, dest)


class FakeServer:
    """A folder playing the transfer server, for the self-tests."""

    def __init__(self, root, base, last_modified=True):
        self.root, self.base = Path(root), base.rstrip("/")
        self.last_modified = last_modified
        self.calls = []

    def _path(self, url):
        return self.root / unquote(url[len(self.base) + 1:])

    def __call__(self, args, stdin):
        self.calls.append((list(args), stdin))
        url = args[-1]
        target = self._path(url)
        if "-T" in args:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(args[args.index("-T") + 1], target)
            return 0, "", ""
        if not target.is_file():
            return CURL_HTTP_ERROR, "", "The requested URL returned error: 404"
        if "-I" in args:
            head = "HTTP/1.1 200 OK\r\n"
            if self.last_modified:
                head += "Last-Modified: " + email.utils.formatdate(
                    target.stat().st_mtime, usegmt=True) + "\r\n"
            return 0, head, ""
        if "-o" in args:
            shutil.copyfile(target, args[args.index("-o") + 1])
            return 0, "", ""
        return 2, "", "fake: unknown call"


def self_test() -> int:
    import tempfile
    ok = True

    def check(name, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print(f"  {'ok  ' if good else 'FAIL'}  {name}"
              + ("" if good else f"   got {got!r}, want {want!r}"))

    base = "https://transfer.example.invalid"
    cfg = {"BASE_URL": base + "/", "ACCOUNT": "svc", "PASSWORD": 'p"w\\1',
           "CURL_EXE": "curl"}
    print("xfer --self-test\n\nthe call")
    with tempfile.TemporaryDirectory() as tmp:
        srv = FakeServer(Path(tmp) / "server", base)
        c = Curl(cfg, srv)
        check("a URL quotes spaces, keeps slashes",
              c.url("/sg/in/", "a b.csv"), base + "/sg/in/a%20b.csv")
        local = Path(tmp) / "limitUpDown.csv"
        local.write_text("x\n")
        c.upload(local, "out", "limitUpDown.csv")
        args, stdin = srv.calls[-1]
        check("the password is not in the arguments",
              any("p\"w" in a for a in args), False)
        check("it is on stdin, escaped", stdin, 'user = "svc:p\\"w\\\\1"\n')
        check("-f, so an HTTP error is an exit code", "-f" in args, True)
        check("the upload is on the server",
              (Path(tmp) / "server/out/limitUpDown.csv").read_text(), "x\n")

        print("\nLast-Modified and download")
        exists, lm = c.last_modified("out", "limitUpDown.csv")
        mtime = dt.datetime.fromtimestamp(
            (Path(tmp) / "server/out/limitUpDown.csv").stat().st_mtime)
        check("there, with its time (to the second, local)",
              (exists, lm == mtime.replace(microsecond=0)), (True, True))
        check("missing: not there, no error",
              c.last_modified("out", "nope.csv"), (False, None))
        dest = Path(tmp) / "share" / "limitUpDown.csv"
        c.download("out", "limitUpDown.csv", dest)
        check("downloaded, no .part left",
              (dest.read_text(), dest.with_name(dest.name + ".part").exists()),
              ("x\n", False))
        try:
            c.download("out", "nope.csv", dest)
            got = "no error"
        except XferError as e:
            got = "curl exit 22" in str(e)
        check("a failed download is an XferError", got, True)
        nolm = Curl(cfg, FakeServer(Path(tmp) / "server", base,
                                    last_modified=False))
        check("a server without Last-Modified: there, no time",
              nolm.last_modified("out", "limitUpDown.csv"), (True, None))

    print("\n" + ("all checks passed" if ok else "SOME CHECKS FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    sys.exit(self_test() if "--self-test" in sys.argv else 0)
```

- [ ] **Step 2: Run it**

Run: `cd Phase2/AB && python xfer.py --self-test`
Expected: `all checks passed`.

- [ ] **Step 3: Commit**

```bash
git add Phase2/AB/xfer.py
git commit -m "feat(phase2-ab): curl upload, Last-Modified and download"
```

---

### Task 5: jobs.py: start detached, run one

**Files:**
- Create: `Phase2/AB/jobs.py`

**Interfaces:**
- Consumes: `schedule.Job`, `schedule.In`, `schedule.fill`.
- Produces:
  - `in_paths(ins, day) -> dict[str, str]`: in name -> its local file (`SaveTo/<file>` on AB).
  - `fill_command(command, paths) -> str`: `{in:<name>}` replaced; an unknown name raises `ValueError`.
  - `start(name, python_exe, tick_path, popen=subprocess.Popen) -> None`: launches `python tick.py --run-job <name>` detached.
  - `run(command, log_path, runner=subprocess.run) -> int`: runs the command in a shell, output appended to log_path, returns its exit code.

- [ ] **Step 1: Write the module and its self-test**

```python
#!/usr/bin/env python3
"""Jobs: start one detached, so a long job never holds up the next ticks,
and run one (what the detached `tick.py --run-job NAME` does).

    python jobs.py --self-test
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from schedule import fill

DETACHED = 0x00000008 | 0x00000200   # DETACHED_PROCESS | NEW_PROCESS_GROUP


def in_paths(ins, day) -> dict:
    return {i.name: str(Path(i.save_to or i.folder) / fill(i.file, day))
            for i in ins}


def fill_command(command: str, paths: dict) -> str:
    def one(m):
        name = m.group(1)
        if name not in paths:
            raise ValueError(f"{{in:{name}}}: no in row named {name}")
        return paths[name]
    return re.sub(r"\{in:([^}]+)\}", one, command)


def start(name, python_exe, tick_path, popen=subprocess.Popen):
    flags = DETACHED if sys.platform == "win32" else 0
    popen([python_exe or sys.executable, str(tick_path), "--run-job", name],
          creationflags=flags, stdin=subprocess.DEVNULL,
          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
          close_fds=True)


def run(command, log_path, runner=subprocess.run) -> int:
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(f"--- {command}\n")
        fh.flush()
        return runner(command, shell=True, stdout=fh,
                      stderr=subprocess.STDOUT).returncode


def self_test() -> int:
    import datetime as dt
    import tempfile
    from schedule import In
    ok = True

    def check(name, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print(f"  {'ok  ' if good else 'FAIL'}  {name}"
              + ("" if good else f"   got {got!r}, want {want!r}"))

    print("jobs --self-test\n\nthe command")
    day = dt.date(2026, 12, 16)
    ins = [In("zip", "sg", "phase1-{YYYYMMDD}.zip", dt.time(18, 15),
              dt.time(19, 30), "C:/share")]
    paths = in_paths(ins, day)
    check("an in row's path is SaveTo + the day's name", paths["zip"],
          str(Path("C:/share") / "phase1-20261216.zip"))
    check("{in:zip} is replaced", fill_command("run {in:zip} x", paths),
          f"run {paths['zip']} x")
    try:
        fill_command("run {in:nope}", paths)
        got = "no error"
    except ValueError as e:
        got = str(e)
    check("an unknown in name is refused", got,
          "{in:nope}: no in row named nope")

    print("\nstart and run")
    seen = {}
    start("luld_1", "py.exe", Path("C:/p2/tick.py"),
          popen=lambda args, **kw: seen.update(args=args, kw=kw))
    check("start launches tick.py --run-job NAME",
          seen["args"], ["py.exe", str(Path("C:/p2/tick.py")), "--run-job",
                         "luld_1"])
    check("with no window, nothing inherited",
          seen["kw"]["stdin"], subprocess.DEVNULL)
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "job.log"
        rc = run(f'"{sys.executable}" -c "import sys; print(7); sys.exit(3)"',
                 log)
        check("run returns the exit code", rc, 3)
        check("and keeps the output", "7" in log.read_text(), True)

    print("\n" + ("all checks passed" if ok else "SOME CHECKS FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(self_test() if "--self-test" in sys.argv else 0)
```

- [ ] **Step 2: Run it**

Run: `cd Phase2/AB && python jobs.py --self-test`
Expected: `all checks passed`.

- [ ] **Step 3: Commit**

```bash
git add Phase2/AB/jobs.py
git commit -m "feat(phase2-ab): start a job detached, run one with its exit code"
```

---

### Task 6: tick.py: the tick and its commands

**Files:**
- Create: `Phase2/AB/tick.py`

**Interfaces:**
- Consumes: everything above.
- Produces: the CLI
  - `python tick.py` (the tick), `--dry-run`, `--send NAME`, `--try FOLDER`, `--run-job NAME`, `--self-test`
  - `tick(cfg, now, curl, log, mail, popen, act=True) -> int` (testable core)
  - `send_one(cfg, row, day, curl, state, log) -> bool`
  - `run_job(cfg, name, now, log, runner) -> int`

Rules, in the order a tick applies them:
1. Not a workday: log `..  <day> is a <weekday>: nothing to do`, exit 0.
2. Take `STATE_DIR/tick.lock`; held: log `..  another tick is running` and exit 0. Always released at the end.
3. `out` rows: `out_due` -> upload to `UPLOAD_DIR` under the file's own name; `sent` with the stamp, or `send-failed` with the error and a `!!` line (the next tick retries). Then `out_late` -> alert `LATE out <name>`.
4. `in` rows: `in_check_due` -> `last_modified(Folder, file)`. Not there: nothing. With a time: arrived when time > From and its stamp differs from the copy's (`state.last(..., "arrived")`), then download to `SaveTo`. Without a time (the server sends none): download to `SaveTo/<file>.new`, and it has arrived when its content differs from `SaveTo/<file>` (or there is none): rename over; else delete the `.new`. `arrived` detail: the stamp, or `sha:<first 12 hex>`. Then `in_late` -> alert `LATE in <name>`; `now_in` -> alert `NOW IN <name>`.
5. `jobs` rows: `job_due` -> `jobs.start`, `started`. Then `job_alert` -> `JOB <name> NOT STARTED` or `JOB <name> FAILED (exit N)`.
6. An alert = `state.add(kind, name, "alert", what)`, a `!!` line, and a mail `[Phase2] AB <label>` with the detail as body. A mail that fails is one `!!  mail not sent: ...` line.
7. With `act=False` (`--dry-run`): HEAD requests are made (read only), nothing is uploaded, downloaded, started, recorded or mailed; each would-be action is a `..  would ...` line.

- [ ] **Step 1: Write `Phase2/AB/tick.py`**

```python
#!/usr/bin/env python3
"""The Phase2 tick on AB, run every minute by Task Scheduler.

    python tick.py                 the tick
    python tick.py --dry-run       what is due, doing nothing
    python tick.py --send NAME     send one out row now (a job's last step)
    python tick.py --try FOLDER    upload a test file to FOLDER and read it back
    python tick.py --run-job NAME  (started by the tick) run one job
    python tick.py --self-test

See ../DESIGN.md and README.md.  Exit status: 0 done (or nothing to do),
1 something failed, 2 a bad argument or setting.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import sys
import tempfile
from pathlib import Path

import jobs
import logs
import mailer
import schedule
import settings
from state import DayState, Lock, day_state
from xfer import Curl, XferError

HERE = Path(__file__).resolve().parent
SIDE = "AB"


def _mtime(path: Path):
    try:
        return dt.datetime.fromtimestamp(path.stat().st_mtime).replace(
            microsecond=0)
    except OSError:
        return None


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def _mailer(cfg, log):
    def mail(subject, body):
        if not (cfg.get("SMTP_HOST") and cfg.get("EMAIL_TO")):
            log.info(f"no mail: SMTP_HOST / EMAIL_TO not set ({subject})")
            return
        try:
            mailer.send(subject, body, cfg["SMTP_HOST"], cfg["EMAIL_FROM"],
                        cfg["EMAIL_TO"])
            log.ok(f"mail sent: {subject}")
        except Exception as e:                              # noqa: BLE001
            log.warn(f"mail not sent: {e}")
    return mail


def _alert(state, kind, name, what, label, body, log, mail, act):
    if not act:
        log.info(f"would alert: {label}")
        return
    state.add(kind, name, "alert", what)
    log.warn(label)
    mail(f"[Phase2] {SIDE} {label}", body)


def send_one(cfg, row, day, curl, state, log, force=False, now=None) -> bool:
    path = Path(row.folder) / schedule.fill(row.file, day)
    mt = _mtime(path)
    if mt is None:
        log.warn(f"out {row.name}: {path} does not exist")
        return False
    try:
        curl.upload(path, cfg["UPLOAD_DIR"], path.name)
    except XferError as e:
        state.add("out", row.name, "send-failed", str(e)[:200])
        log.warn(f"out {row.name}: {e}")
        return False
    state.add("out", row.name, "sent", schedule.stamp(mt))
    log.ok(f"sent {row.name}: {path.name} ({schedule.stamp(mt)})")
    return True


def _fetch(cfg, row, day, curl, state, log, act) -> bool:
    """True when a new copy arrived (and was saved)."""
    name = schedule.fill(row.file, day)
    exists, lm = curl.last_modified(row.folder, name)
    if not exists:
        return False
    dest = Path(row.save_to) / name
    if lm is not None:
        if lm <= schedule.at(day, row.start):
            return False
        s = schedule.stamp(lm)
        if state.last("in", row.name, "arrived") == s:
            return False
        if not act:
            log.info(f"would download {row.name}: {name} ({s})")
            return False
        curl.download(row.folder, name, dest)
        state.add("in", row.name, "arrived", s)
        log.ok(f"in {row.name}: {name} ({s}) -> {dest}")
        return True
    if not act:
        log.info(f"would download {row.name}: {name} (no Last-Modified)")
        return False
    new = dest.with_name(dest.name + ".new")
    curl.download(row.folder, name, new)
    if dest.is_file() and _sha(dest) == _sha(new):
        new.unlink()
        return False
    os.replace(new, dest)
    state.add("in", row.name, "arrived", "sha:" + _sha(dest))
    log.ok(f"in {row.name}: {name} (new content) -> {dest}")
    return True


def tick(cfg, now, curl, log, mail, popen=None, act=True) -> int:
    day = now.date()
    if not schedule.workday(day):
        log.info(f"{day} is a {day:%A}: nothing to do")
        return 0
    outs, ins, jobrows = schedule.load(cfg["CONFIG_DIR"], side="ab")
    state = (day_state(cfg["STATE_DIR"], day, lambda: now) if act
             else DayState(Path(cfg["STATE_DIR"]) / f"{day:%Y%m%d}.csv"))
    if not act:
        state.path = None              # a dry run records nothing
    failed = False

    for row in outs:
        path = Path(row.folder) / schedule.fill(row.file, day)
        if schedule.out_due(row, day, now, _mtime(path), state):
            if act:
                failed |= not send_one(cfg, row, day, curl, state, log)
            else:
                log.info(f"would send {row.name}: {path}")
        if schedule.out_late(row, day, now, state):
            _alert(state, "out", row.name, "late", f"LATE out {row.name}",
                   f"{path} was not sent by {row.until:%H:%M}.", log, mail,
                   act)

    for row in ins:
        if schedule.in_check_due(row, day, now, state):
            try:
                _fetch(cfg, row, day, curl, state, log, act)
            except XferError as e:
                log.warn(f"in {row.name}: {e}")
                failed = True
        if schedule.in_late(row, day, now, state):
            _alert(state, "in", row.name, "late", f"LATE in {row.name}",
                   f"{schedule.fill(row.file, day)} had not arrived in "
                   f"{row.folder} by {row.until:%H:%M}.", log, mail, act)
        if schedule.now_in(row, state):
            _alert(state, "in", row.name, "now-in", f"NOW IN {row.name}",
                   f"{schedule.fill(row.file, day)} arrived after all: "
                   f"{state.last('in', row.name, 'arrived')}.", log, mail,
                   act)

    for job in jobrows:
        if schedule.job_due(job, day, now, state):
            if act:
                jobs.start(job.name, cfg.get("PYTHON_EXE"), HERE / "tick.py",
                           **({"popen": popen} if popen else {}))
                state.add("job", job.name, "started")
                log.ok(f"started job {job.name}")
            else:
                log.info(f"would start job {job.name}")
        what = schedule.job_alert(job, day, now, state)
        if what == "not-started":
            _alert(state, "job", job.name, what,
                   f"JOB {job.name} NOT STARTED",
                   f"{job.name} had not started by {job.until:%H:%M}: "
                   f"waiting for {', '.join(job.needs) or 'nothing'}.",
                   log, mail, act)
        elif what == "failed":
            code = state.last("job", job.name, "ended")
            _alert(state, "job", job.name, what,
                   f"JOB {job.name} FAILED (exit {code})",
                   f"{job.command}\nended with exit {code}; its output is in "
                   f"{cfg['LOG_DIR']}.", log, mail, act)
    return 1 if failed else 0


def run_job(cfg, name, now, log, runner=None) -> int:
    day = now.date()
    _outs, ins, jobrows = schedule.load(cfg["CONFIG_DIR"], side="ab")
    job = next((j for j in jobrows if j.name == name), None)
    if job is None:
        log.fail(f"no job named {name} in jobs.csv")
        return 2
    command = jobs.fill_command(job.command, jobs.in_paths(ins, day))
    out = Path(cfg["LOG_DIR"]) / f"phase2-job-{name}-{day:%Y%m%d}.log"
    rc = jobs.run(command, out, **({"runner": runner} if runner else {}))
    day_state(cfg["STATE_DIR"], day, dt.datetime.now).add("job", name,
                                                          "ended", rc)
    return rc


def try_folder(cfg, folder, curl, log) -> int:
    now = dt.datetime.now()
    name = f"phase2-try-{now:%Y%m%d-%H%M%S}.txt"
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / name
        local.write_text(f"Phase2 --try from AB at {now:%Y-%m-%d %H:%M:%S}\n",
                         encoding="utf-8")
        try:
            curl.upload(local, folder, name)
            log.ok(f"uploaded {name} to {folder}")
            exists, lm = curl.last_modified(folder, name)
            log.kv("on the server", "yes" if exists else "NO")
            log.kv("Last-Modified", lm or "none: the download watchdog "
                   "will compare contents")
            back = Path(tmp) / "back.txt"
            curl.download(folder, name, back)
            same = back.read_bytes() == local.read_bytes()
            (log.ok if same else log.warn)(
                f"read back {'the same' if same else 'DIFFERENT'}")
        except XferError as e:
            log.fail(str(e))
            return 1
    log.info(f"now check that {name} reaches SG")
    return 0


def main(argv) -> int:
    if "--self-test" in argv:
        return self_test()
    try:
        cfg = settings.load()
        settings.require(cfg, "BASE_URL", "ACCOUNT", "PASSWORD")
    except settings.SettingError as e:
        print(f"XX  {e}", file=sys.stderr)
        return 2
    now = dt.datetime.now().replace(microsecond=0)
    log = logs.Log(Path(cfg["LOG_DIR"]) / f"phase2-{now:%Y%m%d}.log")
    curl = Curl(cfg)
    try:
        if "--try" in argv:
            return try_folder(cfg, argv[argv.index("--try") + 1], curl, log)
        if "--run-job" in argv:
            return run_job(cfg, argv[argv.index("--run-job") + 1], now, log)
        if "--send" in argv:
            settings.require(cfg, "UPLOAD_DIR")
            name = argv[argv.index("--send") + 1]
            outs, _i, _j = schedule.load(cfg["CONFIG_DIR"], side="ab")
            row = next((o for o in outs if o.name == name), None)
            if row is None:
                log.fail(f"no out row named {name}")
                return 2
            st = day_state(cfg["STATE_DIR"], now.date(), lambda: now)
            return 0 if send_one(cfg, row, now.date(), curl, st, log) else 1
        settings.require(cfg, "UPLOAD_DIR")
        act = "--dry-run" not in argv
        lock = Lock(Path(cfg["STATE_DIR"]) / "tick.lock")
        if act and not lock.acquire():
            log.info("another tick is running")
            return 0
        try:
            return tick(cfg, now, curl, log, _mailer(cfg, log), act=act)
        finally:
            lock.release()
    except (schedule.ConfigError, settings.SettingError, IndexError) as e:
        log.fail(str(e) or "an option is missing its value")
        return 2
    finally:
        log.close()


def self_test() -> int:
    from xfer import FakeServer
    ok = True

    def check(name, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print(f"  {'ok  ' if good else 'FAIL'}  {name}"
              + ("" if good else f"   got {got!r}, want {want!r}"))

    base = "https://transfer.example.invalid"
    print("tick --self-test\n\na day, end to end, on a fake server")
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "config").mkdir()
        (t / "export").mkdir()
        (t / "config/out.csv").write_text(
            "Name,Folder,File,DelayMin,From,Until\n"
            f"zip,{t / 'export'},phase1-{{YYYYMMDD}}.zip,1,18:15,19:15\n",
            encoding="utf-8")
        (t / "config/in.csv").write_text(
            "Name,Folder,File,From,Until,SaveTo\n"
            f"cc,sg,CrossCode.csv,06:00,07:00,{t / 'share'}\n",
            encoding="utf-8")
        (t / "config/jobs.csv").write_text(
            "Name,Command,Needs,NotBefore,Until\n"
            "luld_1,python x.py {in:cc},cc,06:30,07:25\n", encoding="utf-8")
        cfg = dict(settings.DEFAULTS, BASE_URL=base, ACCOUNT="a",
                   PASSWORD="p", UPLOAD_DIR="out",
                   CONFIG_DIR=str(t / "config"), STATE_DIR=str(t / "state"),
                   LOG_DIR=str(t / "logs"))
        srv = FakeServer(t / "server", base)
        curl = Curl(cfg, srv)
        mails, started = [], []
        mail = lambda s, b: mails.append(s)                 # noqa: E731
        popen = lambda args, **kw: started.append(args)     # noqa: E731
        log = logs.Log(stamps=False)
        T = lambda h, m: dt.datetime(2026, 12, 16, h, m)    # noqa: E731

        def run_at(when, act=True):
            return tick(cfg, when, curl, log, mail, popen, act)

        run_at(T(6, 10))
        check("nothing on the server yet: nothing in, no job",
              (started, list((t / "state").glob("*.csv")) != []),
              ([], False))
        (t / "server/sg").mkdir(parents=True)
        (t / "server/sg/CrossCode.csv").write_text("BloombergCode\n")
        cc_time = dt.datetime(2026, 12, 16, 6, 30).timestamp()
        os.utime(t / "server/sg/CrossCode.csv", (cc_time, cc_time))
        run_at(T(6, 40))
        check("it arrives: downloaded to SaveTo",
              (t / "share/CrossCode.csv").read_text(), "BloombergCode\n")
        check("and the job that needs it starts, once",
              len(started), 1)
        run_at(T(6, 41))
        check("not started twice", len(started), 1)

        st = day_state(t / "state", dt.date(2026, 12, 16))
        st.add("job", "luld_1", "ended", 4)
        run_at(T(6, 42))
        check("a job that ended non-zero is mailed once",
              mails, ["[Phase2] AB JOB luld_1 FAILED (exit 4)"])
        run_at(T(6, 43))
        check("once", len(mails), 1)

        z = t / "export/phase1-20261216.zip"
        z.write_bytes(b"PK")
        stamp = dt.datetime(2026, 12, 16, 18, 40).timestamp()
        os.utime(z, (stamp, stamp))
        run_at(T(18, 40), act=False)
        check("a dry run uploads nothing",
              (t / "server/out/phase1-20261216.zip").exists(), False)
        run_at(T(18, 41))
        check("the zip is uploaded DelayMin after it was written",
              (t / "server/out/phase1-20261216.zip").read_bytes(), b"PK")
        run_at(T(19, 20))
        check("sent: no LATE mail", [m for m in mails if "LATE out" in m],
              [])

        print("\nalerts")
        z.unlink()
        cfg2 = dict(cfg, STATE_DIR=str(t / "state2"))
        mails.clear()
        tick(cfg2, T(19, 16), curl, log, mail, popen)
        check("no zip by Until: LATE out, and the CrossCode already there is "
              "fetched again into this fresh state",
              "[Phase2] AB LATE out zip" in mails, True)
        tick(cfg2, T(19, 17), curl, log, mail, popen)
        check("LATE is said once",
              mails.count("[Phase2] AB LATE out zip"), 1)

        print("\nthe weekend")
        mails.clear()
        check("a Saturday does nothing",
              (tick(cfg, dt.datetime(2026, 12, 19, 18, 41), curl, log, mail,
                    popen), mails), (0, []))

    print("\n" + ("all checks passed" if ok else "SOME CHECKS FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
```

- [ ] **Step 2: Run its self-test and fix until green**

Run: `cd Phase2/AB && python tick.py --self-test`
Expected: `all checks passed`. A FAIL means the tick does not do what the rules above say: fix `tick.py`, not the check.

- [ ] **Step 3: Run every module's self-test**

Run: `cd Phase2/AB && for m in settings logs mailer state schedule xfer jobs tick; do python $m.py --self-test >/dev/null || echo "FAIL $m"; done`
Expected: no output.

- [ ] **Step 4: Commit**

```bash
git add Phase2/AB/tick.py
git commit -m "feat(phase2-ab): tick.py - upload, download, jobs, alerts"
```

---

### Task 7: Example lists, README, Task Scheduler

**Files:**
- Create: `Phase2/AB/config/out.csv`, `Phase2/AB/config/in.csv`, `Phase2/AB/config/jobs.csv`, `Phase2/AB/README.md`
- Modify: `.gitignore` (add `Phase2/*/state/`)

- [ ] **Step 1: The example lists (placeholders only, valid for `schedule.load`)**

`Phase2/AB/config/out.csv`:
```
Name,Folder,File,DelayMin,From,Until
luld_1,C:/path/to/phase2/outbox,limitUpDown.csv,0,07:00,07:30
luld_2,C:/path/to/phase2/outbox,limitUpDown.csv,0,07:31,09:10
luld_3,C:/path/to/phase2/outbox,limitUpDown.csv,0,09:11,10:55
td_1,C:/path/to/phase2/outbox,TradingData.csv,0,07:00,07:30
td_2,C:/path/to/phase2/outbox,TradingData.csv,0,07:31,10:55
zip,C:/path/to/phase1_export,phase1-{YYYYMMDD}.zip,1,18:15,19:15
```

`Phase2/AB/config/in.csv`:
```
Name,Folder,File,From,Until,SaveTo
crosscode,CHANGEME,CrossCode.csv,06:00,06:45,C:/path/to/phase2/from_sg
tsr_jkt,CHANGEME,spol_JKT.tsr,06:00,06:45,C:/path/to/phase2/from_sg
stra_nse,CHANGEME,in-nse_drv.stra,06:00,06:45,C:/path/to/phase2/from_sg
stra_bse,CHANGEME,in-bse_drv.stra,06:00,06:45,C:/path/to/phase2/from_sg
msci,CHANGEME,msci_mapping.csv,06:00,06:45,C:/path/to/phase2/from_sg
auction,CHANGEME,open_auction_override.csv,06:00,06:45,C:/path/to/phase2/from_sg
hkex_cas,CHANGEME,hkex_cas.txt,06:00,06:45,C:/path/to/phase2/from_sg
nse_cas,CHANGEME,nse_cas.txt,06:00,06:45,C:/path/to/phase2/from_sg
bse_cas,CHANGEME,bse_cas.txt,06:00,06:45,C:/path/to/phase2/from_sg
```

`Phase2/AB/config/jobs.csv`:
```
Name,Command,Needs,NotBefore,Until
luld_1,"cd /d C:\path\to\Phase0\AB\LimitUpDown && python limit_up_down.py && python C:\path\to\Phase2\AB\tick.py --send luld_1",crosscode|tsr_jkt|stra_nse|stra_bse,07:00,07:25
luld_2,"cd /d C:\path\to\Phase0\AB\LimitUpDown && python limit_up_down.py && python C:\path\to\Phase2\AB\tick.py --send luld_2",crosscode,07:31,09:05
luld_3,"cd /d C:\path\to\Phase0\AB\LimitUpDown && python limit_up_down.py && python C:\path\to\Phase2\AB\tick.py --send luld_3",crosscode,09:11,10:50
td_1,"cd /d C:\path\to\Phase0\AB\TradingData && python trading_data.py && python C:\path\to\Phase2\AB\tick.py --send td_1",crosscode,07:00,07:25
td_2,"cd /d C:\path\to\Phase0\AB\TradingData && python trading_data.py && python C:\path\to\Phase2\AB\tick.py --send td_2",crosscode,07:31,10:50
```

The times are placeholders: the user sets them once the generation times on Nova and each LULD cutoff are known. On AB, Phase0's `CROSSCODE_PATH` and `TSR_DIR` (LimitUpDown) and the five optional paths (TradingData) point at `from_sg`, and `OUT_TEMP`/`OUT_*`/`OUTPUT_PATH` at `outbox`.

- [ ] **Step 2: Check the examples load**

Run: `cd Phase2/AB && python -c "import schedule; print([len(x) for x in schedule.load('config')])"`
Expected: `[6, 9, 5]`.

- [ ] **Step 3: Write `Phase2/AB/README.md`**

```markdown
# Phase2 on AB: the transfer tick

`tick.py` runs every minute. It uploads what AB sends to SG, downloads what
SG sends to AB, starts the jobs whose inputs are in, and mails an alert
when something is late or fails. The design is `../DESIGN.md`.

## Install

1. Python 3 (the one Phase1 uses). Nothing to pip install. `curl` is
   Windows' own (`curl --version`).
2. Copy `local_settings.py.example` to `local_settings.py` and fill it in:
   the transfer server, the account and password, `UPLOAD_DIR`, the mail.
   It is never committed.
3. `python tick.py --self-test` ends with `all checks passed`.
4. Find the upload folder: `python tick.py --try out` (then `in`, and SG's
   folder) and ask SG which test file reached them. Put that folder in
   `UPLOAD_DIR`. `--try` also says whether the server gives a
   `Last-Modified`; without one, downloads compare contents.
5. Fill in `config/out.csv`, `in.csv`, `jobs.csv` (below).
6. `python tick.py --dry-run` says what the tick would do now.
7. Install the tick, every minute:

       schtasks /create /tn "Phase2 tick" /sc minute /mo 1 /tr "C:\path\to\python.exe C:\path\to\Phase2\AB\tick.py"

## The three lists

Times are HKT, `HH:MM`. `{YYYYMMDD}` in a name is today.

| List | Row | Done when |
|---|---|---|
| `out.csv` `Name,Folder,File,DelayMin,From,Until` | a file to upload to `UPLOAD_DIR` | uploaded, `DelayMin` after it was written, if written in the window; written again, sent again |
| `in.csv` `Name,Folder,File,From,Until,SaveTo` | a file SG sends: `Folder` on the transfer server, saved to `SaveTo` | a copy newer than `From` is downloaded |
| `jobs.csv` `Name,Command,Needs,NotBefore,Until` | a command | started once, after `NotBefore`, when every `in` row of `Needs` (`a|b`) is in; `{in:NAME}` is that file's path |

A LimitUpDown or TradingData job ends with `tick.py --send NAME`, so its
file goes at once, not a minute later.

## Alerts

One mail each, once: `[Phase2] AB LATE out NAME`, `LATE in NAME`,
`NOW IN NAME` (late, then in after all), `JOB NAME NOT STARTED`,
`JOB NAME FAILED (exit N)`.

## Where things are

| | |
|---|---|
| `state/YYYYMMDD.csv` | every event of the day; delete a line to redo that step |
| `state/tick.lock` | a tick is running (taken as stale after 30 minutes) |
| `logs/phase2-YYYYMMDD.log` | every tick's lines |
| `logs/phase2-job-NAME-YYYYMMDD.log` | a job's own output |
```

- [ ] **Step 4: Ignore the state folders**

Append to `.gitignore`:
```
Phase2/*/state/
```

- [ ] **Step 5: Scan, test, commit, push**

```bash
fails=0
for m in settings logs mailer state schedule xfer jobs tick; do (cd Phase2/AB && python $m.py --self-test >/dev/null) || { echo "FAIL $m"; fails=1; }; done
# the sensitive-name scan: the words are kept OUT of the repository (it is public)
git add Phase2/AB .gitignore
[ "$fails" = 0 ] && git commit -m "docs(phase2-ab): example lists, README, Task Scheduler" && git push origin main
```
Expected: no `FAIL`, the sensitive-name scan (run from outside the repo) finds nothing, the push done.
