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
