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
import re
import sys
import tempfile
from pathlib import Path

import jobs
import logs
import mailer
import schedule
import settings
from state import DayState, Lock, day_state
from xfer import Sftp, XferError

XFERS = ("sftp", "curl")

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


TRANSFERS_HEADER = "time,event,name,file,modified,minutes\n"


def transfer_log(cfg, event, name, file, modified, when=None):
    """LOG_DIR/transfers-YYYYMMDD.csv: one line per file sent or arrived,
    the clock time it happened, the file's modified time (on AB's disk for
    a send, on the transfer server for an arrival) and the minutes between
    the two: how long a file takes to be sent, or to be seen once on the
    server."""
    when = when or dt.datetime.now().replace(microsecond=0)
    p = Path(cfg["LOG_DIR"]) / f"transfers-{when:%Y%m%d}.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    mins = (f"{(when - modified).total_seconds() / 60:.1f}"
            if modified else "")
    new = not p.is_file()
    with p.open("a", encoding="utf-8", newline="") as fh:
        if new:
            fh.write(TRANSFERS_HEADER)
        fh.write(f"{when:%Y-%m-%d %H:%M:%S},{event},{name},{file},"
                 f"{schedule.stamp(modified) if modified else ''},{mins}\n")


def send_one(cfg, row, day, xf, state, log, force=False, now=None) -> bool:
    path = Path(row.folder) / schedule.fill(row.file, day)
    mt = _mtime(path)
    if mt is None:
        log.warn(f"out {row.name}: {path} does not exist")
        return False
    try:
        xf.upload(path, cfg["UPLOAD_DIR"], path.name)
    except XferError as e:
        state.add("out", row.name, "send-failed", str(e)[:200])
        log.warn(f"out {row.name}: {e}")
        return False
    state.add("out", row.name, "sent", schedule.stamp(mt))
    transfer_log(cfg, "sent", row.name, path.name, mt)
    log.ok(f"sent {row.name}: {path.name} ({schedule.stamp(mt)})")
    return True


def _fetch(cfg, row, day, xf, state, log, act) -> bool:
    """True when a new copy arrived (and was saved)."""
    name = schedule.fill(row.file, day)
    exists, lm = xf.last_modified(row.folder, name)
    if not exists:
        return False
    dest = Path(row.save_to) / name
    if lm is not None and schedule.on_change(row):
        #  The copy kept takes the server's time, so "changed" survives
        #  from one day to the next with no state.
        if dest.is_file() and int(dest.stat().st_mtime) == int(lm.timestamp()):
            return False
        s = schedule.stamp(lm)
        if not act:
            log.info(f"would download {row.name}: {name} ({s}, changed)")
            return False
        xf.download(row.folder, name, dest)
        os.utime(dest, (lm.timestamp(), lm.timestamp()))
        state.add("in", row.name, "arrived", s)
        transfer_log(cfg, "arrived", row.name, name, lm)
        log.ok(f"in {row.name}: {name} ({s}, changed) -> {dest}")
        return True
    if lm is not None:
        if lm <= schedule.at(day, row.start):
            return False
        s = schedule.stamp(lm)
        if state.last("in", row.name, "arrived") == s:
            return False
        if not act:
            log.info(f"would download {row.name}: {name} ({s})")
            return False
        xf.download(row.folder, name, dest)
        state.add("in", row.name, "arrived", s)
        transfer_log(cfg, "arrived", row.name, name, lm)
        log.ok(f"in {row.name}: {name} ({s}) -> {dest}")
        return True
    if not act:
        log.info(f"would download {row.name}: {name} (no file time)")
        return False
    new = dest.with_name(dest.name + ".new")
    xf.download(row.folder, name, new)
    if dest.is_file() and _sha(dest) == _sha(new):
        new.unlink()
        return False
    os.replace(new, dest)
    state.add("in", row.name, "arrived", "sha:" + _sha(dest))
    transfer_log(cfg, "arrived", row.name, name, None)
    log.ok(f"in {row.name}: {name} (new content) -> {dest}")
    return True


def tick(cfg, now, xf, log, mail, popen=None, act=True) -> int:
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
                failed |= not send_one(cfg, row, day, xf, state, log)
            else:
                log.info(f"would send {row.name}: {path}")
        if schedule.out_late(row, day, now, state):
            _alert(state, "out", row.name, "late", f"LATE out {row.name}",
                   f"{path} was not sent by {row.until:%H:%M}.", log, mail,
                   act)

    for row in ins:
        if schedule.in_check_due(row, day, now, state):
            try:
                _fetch(cfg, row, day, xf, state, log, act)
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


def try_folder(cfg, folder, xf, log) -> int:
    now = dt.datetime.now()
    name = f"phase2-try-{now:%Y%m%d-%H%M%S}.txt"
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / name
        local.write_text(f"Phase2 --try from AB at {now:%Y-%m-%d %H:%M:%S}\n",
                         encoding="utf-8")
        try:
            xf.upload(local, folder, name)
            log.ok(f"uploaded {name} to {folder}")
            exists, lm = xf.last_modified(folder, name)
            log.kv("on the server", "yes" if exists else "NO")
            log.kv("file time", lm or "none: the download watchdog "
                   "will compare contents")
            back = Path(tmp) / "back.txt"
            xf.download(folder, name, back)
            same = back.read_bytes() == local.read_bytes()
            (log.ok if same else log.warn)(
                f"read back {'the same' if same else 'DIFFERENT'}")
        except XferError as e:
            log.fail(str(e))
            return 1
    log.info(f"now check that {name} reaches SG")
    return 0


PLACEHOLDERS = ("CHANGEME", "path/to", "path\\to")


def placeholders(config_dir):
    """(file, row name) of every config row still holding an example
    value."""
    found = []
    for f in ("out.csv", "in.csv", "jobs.csv"):
        p = Path(config_dir) / f
        if not p.is_file():
            continue
        for ln in p.read_text(encoding="utf-8").splitlines()[1:]:
            if any(x.lower() in ln.lower() for x in PLACEHOLDERS):
                found.append((f, ln.split(",")[0]))
    return found


def check_setup(cfg, xf, log) -> int:
    """What deploy.cmd runs: the lists load, no example value is left, the
    folders exist, the server takes the login.  Warnings do not fail it;
    a list that does not load, or a refused login, does."""
    try:
        outs, ins, jobs_ = schedule.load(cfg["CONFIG_DIR"], side="ab")
    except schedule.ConfigError as e:
        log.fail(f"config: {e}")
        return 1
    log.ok(f"config: {len(outs)} out, {len(ins)} in, {len(jobs_)} jobs "
           f"({cfg['CONFIG_DIR']})")
    for f, name in placeholders(cfg["CONFIG_DIR"]):
        log.warn(f"{f} {name}: still an example value (CHANGEME, path\\to)")
    for o in outs:
        if not Path(o.folder).is_dir():
            log.warn(f"out.csv {o.name}: folder {o.folder} not found")
    for i in ins:
        if not Path(i.save_to).is_dir():
            log.warn(f"in.csv {i.name}: SaveTo {i.save_to} not found "
                     f"(made at the first download)")
    if not cfg.get("EMAIL_TO"):
        log.warn("EMAIL_TO is empty: alerts are only logged, never mailed")
    try:
        xf.last_modified(cfg["UPLOAD_DIR"], ".phase2-check")
    except XferError as e:
        log.fail(str(e))
        return 1
    log.ok(f"logged in ({cfg.get('XFER') or 'sftp'}) and reached "
           f"{cfg['UPLOAD_DIR']}")
    return 0


#  Anywhere in the name: a prefix left on the way shows as it is.
PING_FROM_NOVA = re.compile(r"phase2-ping-nova-(\d{8}-\d{6})\.txt$")


def ping(cfg, xf, log, now=None, keep=5) -> int:
    """Both directions at once.  Uploads phase2-ping-ab-<now>.txt to
    UPLOAD_DIR, for Nova's --ping to see, and lists the pings Nova sent
    (phase2-ping-nova-<when>.txt) in the folders in.csv fetches from: when
    each was sent, when it reached the server, the minutes between.  The
    two clocks are compared as they are: a few seconds off is normal."""
    now = now or dt.datetime.now().replace(microsecond=0)
    name = f"phase2-ping-ab-{now:%Y%m%d-%H%M%S}.txt"
    rc = 0
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / name
        local.write_text(f"Phase2 ping from AB, sent {now:%Y-%m-%d %H:%M:%S}\n",
                         encoding="utf-8")
        try:
            xf.upload(local, cfg["UPLOAD_DIR"], name)
            log.ok(f"AB -> Nova: sent {name} to {cfg['UPLOAD_DIR']}; run "
                   f"--ping on Nova to see it arrive")
        except XferError as e:
            log.fail(f"AB -> Nova: {e}")
            rc = 1
    try:
        _o, ins, _j = schedule.load(cfg["CONFIG_DIR"], side="ab")
    except schedule.ConfigError as e:
        log.fail(f"config: {e}")
        return 1
    seen = []
    for folder in sorted({i.folder for i in ins}):
        try:
            for n, mt in xf.listdir(folder):
                m = PING_FROM_NOVA.search(n)
                if m:
                    sent = dt.datetime.strptime(m.group(1), "%Y%m%d-%H%M%S")
                    seen.append((sent, mt, folder, n))
        except XferError as e:
            log.fail(f"Nova -> AB: {e}")
            return 1
    if not seen:
        log.warn("Nova -> AB: no ping from Nova yet: run --ping on Nova, "
                 "then this again")
        return rc
    for sent, mt, folder, n in sorted(seen)[-keep:]:
        mins = (mt - sent).total_seconds() / 60
        log.ok(f"Nova -> AB: {n}: sent {sent:%Y-%m-%d %H:%M:%S}, on the "
               f"server {mt:%H:%M:%S} ({folder}), {mins:.1f} min")
    return rc


def make_xfer(cfg):
    """The way to the transfer server local_settings.py asks for: XFER
    "sftp" (paramiko) or "curl" (HTTPS), with what each needs set."""
    how = str(cfg.get("XFER") or "sftp").lower()
    if how not in XFERS:
        raise settings.SettingError(
            f"XFER is {cfg.get('XFER')!r}: \"sftp\" or \"curl\"")
    settings.require(cfg, "ACCOUNT", "PASSWORD",
                     "SFTP_HOST" if how == "sftp" else "BASE_URL")
    if how == "curl":
        from curl_xfer import Curl
        return Curl(cfg)
    return Sftp(cfg)


def main(argv) -> int:
    if "--self-test" in argv:
        return self_test()
    try:
        cfg = settings.load()
        xf = make_xfer(cfg)
    except settings.SettingError as e:
        print(f"XX  {e}", file=sys.stderr)
        return 2
    now = dt.datetime.now().replace(microsecond=0)
    log = logs.Log(Path(cfg["LOG_DIR"]) / f"phase2-{now:%Y%m%d}.log")
    try:
        if "--ping" in argv:
            settings.require(cfg, "UPLOAD_DIR")
            return ping(cfg, xf, log)
        if "--check" in argv:
            settings.require(cfg, "UPLOAD_DIR")
            return check_setup(cfg, xf, log)
        if "--try" in argv:
            return try_folder(cfg, argv[argv.index("--try") + 1], xf, log)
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
            return 0 if send_one(cfg, row, now.date(), xf, st, log) else 1
        settings.require(cfg, "UPLOAD_DIR")
        act = "--dry-run" not in argv
        lock = Lock(Path(cfg["STATE_DIR"]) / "tick.lock")
        if act and not lock.acquire():
            log.info("another tick is running")
            return 0
        try:
            return tick(cfg, now, xf, log, _mailer(cfg, log), act=act)
        finally:
            lock.release()
    except (schedule.ConfigError, settings.SettingError, IndexError) as e:
        log.fail(str(e) or "an option is missing its value")
        return 2
    finally:
        xf.close()
        log.close()


def self_test() -> int:
    from xfer import fake_connect
    ok = True

    def check(name, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print(f"  {'ok  ' if good else 'FAIL'}  {name}"
              + ("" if good else f"   got {got!r}, want {want!r}"))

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
        cfg = dict(settings.DEFAULTS, SFTP_HOST="transfer.example.invalid",
                   ACCOUNT="a", PASSWORD="p", UPLOAD_DIR="out",
                   CONFIG_DIR=str(t / "config"), STATE_DIR=str(t / "state"),
                   LOG_DIR=str(t / "logs"))
        xf = Sftp(cfg, fake_connect(t / "server"))
        mails, started = [], []
        mail = lambda s, b: mails.append(s)                 # noqa: E731
        popen = lambda args, **kw: started.append(args)     # noqa: E731
        log = logs.Log(stamps=False)
        T = lambda h, m: dt.datetime(2026, 12, 16, h, m)    # noqa: E731

        def run_at(when, act=True):
            return tick(cfg, when, xf, log, mail, popen, act)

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

        print("\na file fetched on change (*)")
        cas = t / "server/sg/hk-hkex-cas.csv"
        cas.write_text("v1\n")
        old = dt.datetime(2026, 12, 2, 7, 32).timestamp()
        os.utime(cas, (old, old))
        (t / "config/in.csv").write_text(
            "Name,Folder,File,From,Until,SaveTo\n"
            f"cc,sg,CrossCode.csv,06:00,07:00,{t / 'share'}\n"
            f"cas,sg,hk-hkex-cas.csv,*,*,{t / 'share'}\n", encoding="utf-8")
        run_at(T(19, 21))
        got = t / "share/hk-hkex-cas.csv"
        check("fetched once, though it is two weeks old, keeping its time",
              (got.read_text(), int(got.stat().st_mtime)), ("v1\n", int(old)))
        n = len([c for c in xf.connect.client.calls if c[0] == "get"])
        run_at(T(19, 22))
        check("unchanged: not fetched again",
              len([c for c in xf.connect.client.calls if c[0] == "get"]), n)
        cas.write_text("v2\n")
        run_at(T(19, 23))
        check("changed: fetched", got.read_text(), "v2\n")
        check("and never a LATE mail for it",
              [m for m in mails if "cas" in m], [])

        print("\nthe transfers log")
        days = sorted((t / "logs").glob("transfers-*.csv"))
        lines = [ln.split(",") for d in days
                 for ln in d.read_text(encoding="utf-8").splitlines()]
        check("a header, then one line per send and arrival",
              (lines[0], sorted({ln[1] for ln in lines[1:]})),
              (TRANSFERS_HEADER.strip().split(","), ["arrived", "sent"]))
        cc = [ln for ln in lines if ln[2] == "cc"][0]
        check("an arrival gives the server's time, and minutes since",
              (cc[4], float(cc[5]) > 0), ("2026-12-16 06:30:00", True))

        print("\nalerts")
        z.unlink()
        cfg2 = dict(cfg, STATE_DIR=str(t / "state2"))
        mails.clear()
        tick(cfg2, T(19, 16), xf, log, mail, popen)
        check("no zip by Until: LATE out, and the CrossCode already there is "
              "fetched again into this fresh state",
              "[Phase2] AB LATE out zip" in mails, True)
        tick(cfg2, T(19, 17), xf, log, mail, popen)
        check("LATE is said once",
              mails.count("[Phase2] AB LATE out zip"), 1)

        print("\nthe weekend")
        mails.clear()
        check("a Saturday does nothing",
              (tick(cfg, dt.datetime(2026, 12, 19, 18, 41), xf, log, mail,
                    popen), mails), (0, []))

    print("\n--check, as deploy.cmd runs it")
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "config").mkdir()
        (t / "out").mkdir()
        (t / "config/out.csv").write_text(
            "Name,Folder,File,DelayMin,From,Until\n"
            f"zip,{t / 'out'},z.zip,1,18:15,19:15\n", encoding="utf-8")
        (t / "config/in.csv").write_text(
            "Name,Folder,File,From,Until,SaveTo\n"
            "cc,CHANGEME,CrossCode.csv,*,*,C:/path/to/common\n",
            encoding="utf-8")
        (t / "config/jobs.csv").write_text(
            "Name,Command,Needs,NotBefore,Until\n", encoding="utf-8")
        cfg = dict(settings.DEFAULTS, UPLOAD_DIR="out",
                   CONFIG_DIR=str(t / "config"), LOG_DIR=str(t / "logs"))
        log = logs.Log(stamps=False)
        check("an example value is found",
              placeholders(t / "config"), [("in.csv", "cc")])
        check("it warns, the login is fine: passes",
              check_setup(cfg, Sftp(cfg, fake_connect(t / "server")), log), 0)

        def refused(c):
            raise XferError("SFTP login to h as a: AuthenticationException")
        check("a refused login fails it",
              check_setup(cfg, Sftp(cfg, refused), log), 1)
        (t / "config/jobs.csv").write_text("Name,Command\n", encoding="utf-8")
        check("a list that does not load fails it",
              check_setup(cfg, Sftp(cfg, fake_connect(t / "server")), log), 1)

    print("\n--ping, both ways")
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "config").mkdir()
        (t / "config/out.csv").write_text(
            "Name,Folder,File,DelayMin,From,Until\n", encoding="utf-8")
        (t / "config/in.csv").write_text(
            "Name,Folder,File,From,Until,SaveTo\n"
            f"cc,sg,CrossCode.csv,*,*,{t / 'share'}\n", encoding="utf-8")
        (t / "config/jobs.csv").write_text(
            "Name,Command,Needs,NotBefore,Until\n", encoding="utf-8")
        cfg = dict(settings.DEFAULTS, UPLOAD_DIR="out",
                   CONFIG_DIR=str(t / "config"), LOG_DIR=str(t / "logs"))
        xf = Sftp(cfg, fake_connect(t / "server"))
        (t / "server/sg").mkdir(parents=True)
        p = t / "server/sg/phase2-ping-nova-20261218-090000.txt"
        p.write_text("x")
        on = dt.datetime(2026, 12, 18, 9, 1, 30).timestamp()
        os.utime(p, (on, on))
        (t / "server/sg/CrossCode.csv").write_text("x")
        lines = []
        log = logs.Log(stamps=False)
        log.ok = lambda m: lines.append(m)                  # noqa: E731
        rc = ping(cfg, xf, log, now=dt.datetime(2026, 12, 18, 9, 5))
        check("sends its own ping to UPLOAD_DIR",
              (rc, (t / "server/out/phase2-ping-ab-20261218-090500.txt")
               .exists()), (0, True))
        check("and reports Nova's, with the minutes it took",
              any("phase2-ping-nova-20261218-090000.txt" in m and "1.5 min" in m
                  for m in lines), True)

    print("\nsftp first, curl second")
    base = dict(settings.DEFAULTS, ACCOUNT="a", PASSWORD="p",
                SFTP_HOST="h.invalid", BASE_URL="https://h.invalid")
    check("XFER sftp (the default): Sftp",
          type(make_xfer(base)).__name__, "Sftp")
    check("XFER curl: Curl, from curl_xfer.py",
          type(make_xfer(dict(base, XFER="curl"))).__name__, "Curl")
    try:
        make_xfer(dict(base, XFER="ftp"))
        got = "no error"
    except settings.SettingError as e:
        got = str(e)
    check("anything else is refused", got, "XFER is 'ftp': \"sftp\" or \"curl\"")
    try:
        make_xfer(dict(base, PASSWORD=""))
        got = "no error"
    except settings.SettingError as e:
        got = str(e)
    check("the password is required", got, "PASSWORD not set in local_settings.py")

    print("\n" + ("all checks passed" if ok else "SOME CHECKS FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
