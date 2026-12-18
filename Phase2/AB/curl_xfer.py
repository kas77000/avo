#!/usr/bin/env python3
"""The second option: curl against AB's web transfer server (HTTPS), for
when SFTP does not work.  `XFER = "curl"` in local_settings.py picks it;
xfer.py's Sftp is the first.  Same calls: upload, the file's time
(Last-Modified), download.

Every call goes through one runner, `run(args, stdin)`, so the self-tests
put a local folder behind it (FakeServer).  The password is never in the
arguments: curl reads `user = "account:password"` from its standard input
(`-K -`).  -f makes an HTTP error (404 among them) a non-zero exit, 22.

    python curl_xfer.py --self-test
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


from xfer import XferError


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

    def close(self):
        pass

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

    def listdir(self, folder):
        raise XferError("curl cannot list a folder: --ping needs XFER = "
                        "\"sftp\"; use --try with curl")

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
    print("curl_xfer --self-test\n\nthe call")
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
