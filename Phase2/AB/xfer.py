#!/usr/bin/env python3
"""SFTP to AB's transfer server: upload, the file's time, download.

Windows' own OpenSSH sftp.exe, in batch mode: one batch file per call,
logging in with a key (`-i`), never a password, `-o BatchMode=yes` so it
never waits on a prompt.  Every call goes through one runner,
`run(args, stdin)`, so the self-tests put a local folder behind it
(FakeSftp).

sftp's exit status: 0 done; 1 a command of the batch failed (the file is
not there, say); 255 the connection failed.

The file's time is read from `ls -ln`, which sftp formats itself in this
machine's clock (plain `ls -l` prints the server's own text), to the
minute.  A listing it cannot read gives no time, and the caller compares
contents instead.

    python xfer.py --self-test
"""

from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

SFTP_COMMAND_FAILED = 1
MONTHS = {m: i for i, m in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
#  ... 79 Dec 16 18:40 name   or, for an old file,   ... 79 Dec 16  2025 name
LS_TIME = re.compile(r"\s([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{1,2}:\d{2}|\d{4})\s")


class XferError(Exception):
    pass


def _run(args, stdin):
    p = subprocess.run(args, input=stdin, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def ls_time(line: str, now: dt.datetime):
    """The time in one `ls -ln` line, or None.  A time without a year is
    this year's, or last year's when that would be in the future."""
    m = LS_TIME.search(line)
    if not m or m.group(1) not in MONTHS:
        return None
    month, day, when = MONTHS[m.group(1)], int(m.group(2)), m.group(3)
    try:
        if ":" in when:
            h, mi = (int(x) for x in when.split(":"))
            t = dt.datetime(now.year, month, day, h, mi)
            if t > now + dt.timedelta(days=1):
                t = t.replace(year=now.year - 1)
            return t
        return dt.datetime(int(when), month, day)
    except ValueError:
        return None


class Sftp:
    def __init__(self, cfg, run=None, clock=None):
        self.exe = cfg.get("SFTP_EXE") or "sftp"
        self.target = f"{cfg['SFTP_ACCOUNT']}@{cfg['SFTP_HOST']}"
        self.key = cfg["SFTP_KEY"]
        self.port = str(cfg.get("SFTP_PORT") or "22")
        self.run = run or _run
        self.clock = clock or dt.datetime.now

    @staticmethod
    def remote(folder, name) -> str:
        return "/".join(p for p in (folder.strip("/"), name) if p)

    def _batch(self, *lines):
        fd, batch = tempfile.mkstemp(prefix="phase2-sftp-", suffix=".txt")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
            return self.run([self.exe, "-b", batch, "-i", self.key,
                             "-P", self.port, "-o", "BatchMode=yes",
                             self.target], None)
        finally:
            os.unlink(batch)

    @staticmethod
    def _why(rc, out, err):
        msg = " ".join(ln.strip() for s in (err, out) if s
                       for ln in s.splitlines() if ln.strip())
        return f"sftp exit {rc}" + (f": {msg}" if msg else "")

    def upload(self, local, folder, name):
        r = self.remote(folder, name)
        rc, out, err = self._batch(f'put "{Path(local).as_posix()}" "{r}"')
        if rc != 0:
            raise XferError(f"upload {name} to {folder}: "
                            f"{self._why(rc, out, err)}")

    def last_modified(self, folder, name):
        """(there, its time or None)."""
        r = self.remote(folder, name)
        rc, out, err = self._batch(f'ls -ln "{r}"')
        if rc == SFTP_COMMAND_FAILED:
            return False, None
        if rc != 0:
            raise XferError(f"ask for {r}: {self._why(rc, out, err)}")
        lines = [ln for ln in out.splitlines()
                 if ln.strip() and not ln.startswith("sftp>")]
        return True, (ls_time(lines[-1], self.clock()) if lines else None)

    def download(self, folder, name, dest):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        r = self.remote(folder, name)
        rc, out, err = self._batch(f'get "{r}" "{part.as_posix()}"')
        if rc != 0:
            raise XferError(f"download {r}: {self._why(rc, out, err)}")
        os.replace(part, dest)


class FakeSftp:
    """A folder playing the transfer server, for the self-tests: reads the
    batch file and does its one command."""

    def __init__(self, root, times=True):
        self.root, self.times = Path(root), times
        self.calls = []

    def __call__(self, args, stdin):
        batch = Path(args[args.index("-b") + 1]).read_text(encoding="utf-8")
        self.calls.append((list(args), batch))
        m = re.fullmatch(r'(put|get|ls -ln) "([^"]*)"(?: "([^"]*)")?\n', batch)
        if not m:
            return 2, "", "fake: unknown batch"
        cmd, a, b = m.groups()
        if cmd == "put":
            target = self.root / b
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(a, target)
            return 0, "", ""
        source = self.root / a
        if not source.is_file():
            return SFTP_COMMAND_FAILED, "", f'File "/{a}" not found.'
        if cmd == "get":
            shutil.copyfile(source, b)
            return 0, "", ""
        when = dt.datetime.fromtimestamp(source.stat().st_mtime)
        stamp = f"{when:%b} {when.day:2d} {when:%H:%M}" if self.times \
            else "?"
        return 0, (f'sftp> ls -ln "{a}"\n-rw-r--r--    1 1001 1001 '
                   f"{source.stat().st_size:>8} {stamp} /{a}\n"), ""


def self_test() -> int:
    ok = True

    def check(name, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print(f"  {'ok  ' if good else 'FAIL'}  {name}"
              + ("" if good else f"   got {got!r}, want {want!r}"))

    now = dt.datetime(2026, 12, 16, 19, 0)
    print("xfer --self-test\n\nreading ls -ln")
    check("a recent file: this year, to the minute",
          ls_time("-rw-r--r--  1 1001 1001  79 Dec 16 18:40 /sg/abc.csv", now),
          dt.datetime(2026, 12, 16, 18, 40))
    check("an old file: its year",
          ls_time("-rw-r--r--  1 1001 1001  79 Oct 14  2025 /sg/abc.csv", now),
          dt.datetime(2025, 10, 14))
    check("a date ahead of today is last year's",
          ls_time("-rw-r--r--  1 1001 1001  79 Dec 30 10:00 /x", now),
          dt.datetime(2025, 12, 30, 10, 0))
    check("an unreadable line: no time", ls_time("total 0", now), None)

    cfg = {"SFTP_EXE": "sftp", "SFTP_HOST": "transfer.example.invalid",
           "SFTP_PORT": "22", "SFTP_ACCOUNT": "svc", "SFTP_KEY": "C:/k"}
    print("\nthe calls, on a fake server")
    with tempfile.TemporaryDirectory() as tmp:
        srv = FakeSftp(Path(tmp) / "server")
        s = Sftp(cfg, srv)
        local = Path(tmp) / "limitUpDown.csv"
        local.write_text("x\n")
        s.upload(local, "/out/", "limitUpDown.csv")
        args, batch = srv.calls[-1]
        check("batch mode, with the key, to account@host",
              [a in args for a in ("BatchMode=yes", "-i", "C:/k",
                                   "svc@transfer.example.invalid")],
              [True] * 4)
        check("one put, to folder/name",
              batch.splitlines()[0].endswith('"out/limitUpDown.csv"'), True)
        check("the file is on the server",
              (Path(tmp) / "server/out/limitUpDown.csv").read_text(), "x\n")
        exists, lm = s.last_modified("out", "limitUpDown.csv")
        mtime = dt.datetime.fromtimestamp(
            (Path(tmp) / "server/out/limitUpDown.csv").stat().st_mtime)
        check("there, with its time to the minute",
              (exists, lm == mtime.replace(second=0, microsecond=0)),
              (True, True))
        check("missing: not there, no error",
              s.last_modified("out", "nope.csv"), (False, None))
        dest = Path(tmp) / "share" / "limitUpDown.csv"
        s.download("out", "limitUpDown.csv", dest)
        check("downloaded, no .part left",
              (dest.read_text(), dest.with_name(dest.name + ".part").exists()),
              ("x\n", False))
        try:
            s.download("out", "nope.csv", dest)
            got = "no error"
        except XferError as e:
            got = "sftp exit 1" in str(e)
        check("a failed download is an XferError", got, True)
        down = Sftp(cfg, lambda args, stdin: (255, "", "Connection refused"))
        try:
            down.last_modified("out", "x.csv")
            got = "no error"
        except XferError as e:
            got = str(e)
        check("a lost connection is an error, not a missing file", got,
              "ask for out/x.csv: sftp exit 255: Connection refused")
        notime = Sftp(cfg, FakeSftp(Path(tmp) / "server", times=False))
        check("a listing without a readable time: there, no time",
              notime.last_modified("out", "limitUpDown.csv"), (True, None))

    print("\n" + ("all checks passed" if ok else "SOME CHECKS FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    sys.exit(self_test() if "--self-test" in sys.argv else 0)
