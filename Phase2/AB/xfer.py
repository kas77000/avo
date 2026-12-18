#!/usr/bin/env python3
"""SFTP to AB's transfer server: upload, the file's time, download.

The first option (`XFER = "sftp"`, the default).  The second, curl over
HTTPS, is curl_xfer.py, with the same calls.

paramiko, logging in with the service account and its password
(ACCOUNT, PASSWORD in local_settings.py): Windows' own sftp.exe cannot be
given a password by a scheduled job.  One connection per tick, opened at
the first call, closed by close().

THE HOST KEY.  The first connection trusts the server's key and writes it
to SFTP_KNOWN_HOSTS; every later one checks it against that file, and a
different key is refused (paramiko's BadHostKeyException).  Delete the file
only when the server's key really changed.

The file's time is the server's own modified time (stat), to the second.

    pip install paramiko
    python xfer.py --self-test
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
from pathlib import Path


class XferError(Exception):
    pass


def _connect(cfg):
    """A paramiko SFTPClient, and the SSHClient to close with it."""
    try:
        import paramiko
    except ImportError:
        raise XferError("paramiko is not installed: pip install paramiko "
                        "(or XFER = \"curl\" in local_settings.py)")
    known = Path(cfg["SFTP_KNOWN_HOSTS"])
    ssh = paramiko.SSHClient()
    if known.is_file():
        ssh.load_host_keys(str(known))
    #  Unknown host: trust it and save it; a CHANGED key still raises.
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        ssh.connect(cfg["SFTP_HOST"], port=int(cfg.get("SFTP_PORT") or 22),
                    username=cfg["ACCOUNT"], password=cfg["PASSWORD"],
                    look_for_keys=False, allow_agent=False, timeout=30,
                    banner_timeout=30, auth_timeout=30)
        known.parent.mkdir(parents=True, exist_ok=True)
        ssh.save_host_keys(str(known))
        return ssh.open_sftp(), ssh
    except paramiko.BadHostKeyException:
        ssh.close()
        raise XferError(f"SFTP login to {cfg['SFTP_HOST']}: the server's key "
                        f"is not the one saved in {known}. Refused: delete "
                        f"that file only if the server's key really changed")
    except Exception as e:                                  # noqa: BLE001
        ssh.close()
        raise XferError(f"SFTP login to {cfg['SFTP_HOST']} as "
                        f"{cfg['ACCOUNT']}: {type(e).__name__}: {e}")


class Sftp:
    def __init__(self, cfg, connect=None):
        self.cfg = cfg
        self.connect = connect or _connect
        self.client = self.ssh = None

    def _sftp(self):
        if self.client is None:
            self.client, self.ssh = self.connect(self.cfg)
        return self.client

    def close(self):
        for c in (self.client, self.ssh):
            if c is not None:
                try:
                    c.close()
                except Exception:                           # noqa: BLE001
                    pass
        self.client = self.ssh = None

    @staticmethod
    def remote(folder, name) -> str:
        return "/".join(p for p in (folder.strip("/"), name) if p)

    def _do(self, what, fn):
        try:
            return fn(self._sftp())
        except XferError:
            raise
        except Exception as e:                              # noqa: BLE001
            self.close()             # a broken connection is not reused
            raise XferError(f"{what}: {type(e).__name__}: {e}")

    def upload(self, local, folder, name):
        r = self.remote(folder, name)
        self._do(f"upload {name} to {folder}",
                 lambda c: c.put(str(local), r))

    def last_modified(self, folder, name):
        """(there, its time)."""
        r = self.remote(folder, name)

        def stat(c):
            try:
                return c.stat(r)
            except FileNotFoundError:
                return None
        st = self._do(f"ask for {r}", stat)
        if st is None:
            return False, None
        return True, (dt.datetime.fromtimestamp(st.st_mtime)
                      if st.st_mtime else None)

    def listdir(self, folder):
        """[(name, modified time)] of the files in folder."""
        r = folder.strip("/") or "."
        return [(a.filename, dt.datetime.fromtimestamp(a.st_mtime))
                for a in self._do(f"list {r}", lambda c: c.listdir_attr(r))]

    def download(self, folder, name, dest):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        r = self.remote(folder, name)
        self._do(f"download {r}", lambda c: c.get(r, str(part)))
        os.replace(part, dest)


class FakeClient:
    """A folder playing the server's SFTP, with paramiko's calls."""

    def __init__(self, root):
        self.root = Path(root)
        self.calls = []
        self.closed = False

    def _p(self, r):
        return self.root / r

    def put(self, local, r):
        self.calls.append(("put", r))
        self._p(r).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(local, self._p(r))

    def get(self, r, local):
        self.calls.append(("get", r))
        if not self._p(r).is_file():
            raise FileNotFoundError(2, "No such file")
        shutil.copyfile(self._p(r), local)

    def stat(self, r):
        self.calls.append(("stat", r))
        if not self._p(r).is_file():
            raise FileNotFoundError(2, "No such file")
        return os.stat(self._p(r))

    def listdir_attr(self, r):
        self.calls.append(("ls", r))
        d = self._p(r)
        if not d.is_dir():
            raise FileNotFoundError(2, "No such folder")
        out = []
        for p in sorted(d.iterdir()):
            if p.is_file():
                a = os.stat(p)
                out.append(type("Attr", (), {"filename": p.name,
                                             "st_mtime": a.st_mtime})())
        return out

    def close(self):
        self.closed = True


def fake_connect(root):
    """connect= for Sftp: one FakeClient, counted, for the self-tests."""
    def connect(cfg):
        connect.count += 1
        connect.client = FakeClient(root)
        return connect.client, None
    connect.count = 0
    return connect


def self_test() -> int:
    import tempfile
    ok = True

    def check(name, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print(f"  {'ok  ' if good else 'FAIL'}  {name}"
              + ("" if good else f"   got {got!r}, want {want!r}"))

    print("xfer --self-test\n\nthe calls, on a fake server")
    with tempfile.TemporaryDirectory() as tmp:
        connect = fake_connect(Path(tmp) / "server")
        s = Sftp({}, connect)
        local = Path(tmp) / "limitUpDown.csv"
        local.write_text("x\n")
        s.upload(local, "/out/", "limitUpDown.csv")
        check("put to folder/name", connect.client.calls[-1],
              ("put", "out/limitUpDown.csv"))
        check("the file is on the server",
              (Path(tmp) / "server/out/limitUpDown.csv").read_text(), "x\n")
        exists, lm = s.last_modified("out", "limitUpDown.csv")
        mtime = dt.datetime.fromtimestamp(
            (Path(tmp) / "server/out/limitUpDown.csv").stat().st_mtime)
        check("there, with the server's time", (exists, lm), (True, mtime))
        check("missing: not there, no error",
              s.last_modified("out", "nope.csv"), (False, None))
        dest = Path(tmp) / "share" / "limitUpDown.csv"
        s.download("out", "limitUpDown.csv", dest)
        check("downloaded, no .part left",
              (dest.read_text(), dest.with_name(dest.name + ".part").exists()),
              ("x\n", False))
        check("one login for all of it", connect.count, 1)
        try:
            s.download("out", "nope.csv", dest)
            got = "no error"
        except XferError as e:
            got = str(e).startswith("download out/nope.csv: FileNotFoundError")
        check("a failed download is an XferError", got, True)
        check("and the connection is dropped, not reused",
              (connect.client.closed, s.client), (True, None))
        s.last_modified("out", "limitUpDown.csv")
        check("the next call logs in again", connect.count, 2)

        def refused(cfg):
            raise XferError("SFTP login to h as a: AuthenticationException: "
                            "Authentication failed.")
        try:
            Sftp({}, refused).last_modified("out", "x.csv")
            got = "no error"
        except XferError as e:
            got = str(e)
        check("a refused login is an error, not a missing file", got,
              "SFTP login to h as a: AuthenticationException: "
              "Authentication failed.")
        s.close()
        check("close() closes it", connect.client.closed, True)

    print("\n" + ("all checks passed" if ok else "SOME CHECKS FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    sys.exit(self_test() if "--self-test" in sys.argv else 0)
