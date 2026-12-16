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
    #  How AB reaches its transfer server: "sftp" (xfer.py, paramiko) or,
    #  when SFTP does not work, "curl" (curl_xfer.py, HTTPS).
    "XFER": "sftp",
    #  The service account, for either.
    "ACCOUNT": "",
    "PASSWORD": "",
    #  SFTP: the host and port, and the file its key is kept in once
    #  trusted on the first connection.
    "SFTP_HOST": "",
    "SFTP_PORT": "22",
    "SFTP_KNOWN_HOSTS": str(HERE / "state" / "known_hosts"),
    #  curl: https://host, no trailing slash, and the exe.
    "BASE_URL": "",
    "CURL_EXE": "curl",
    #  The folder of the transfer server that uploads go to.  Found with
    #  `python tick.py --try FOLDER`.
    "UPLOAD_DIR": "",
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
    m = types.SimpleNamespace(SFTP_HOST="x.invalid", UPLOAD_DIR="out")
    cfg = merge(m)
    check("a set name is taken", cfg["UPLOAD_DIR"], "out")
    check("an unset one keeps its default", cfg["XFER"], "sftp")
    try:
        merge(types.SimpleNamespace(UPLAOD_DIR="out"))
        got = "no error"
    except SettingError as e:
        got = "UPLAOD_DIR" in str(e)
    check("a typo is an error that names it", got, True)
    try:
        require(cfg, "SFTP_HOST", "ACCOUNT")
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
