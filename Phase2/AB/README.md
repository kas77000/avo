# Phase2 on AB: the transfer tick

`tick.py` runs every minute. It uploads what AB sends to SG, downloads what
SG sends to AB, starts the jobs whose inputs are in, and mails an alert
when something is late or fails. The design is `../DESIGN.md`.

## Install

1. Python 3 (the one Phase1 uses). Nothing to pip install. `sftp` is
   Windows' own OpenSSH (`C:\Windows\System32\OpenSSH\sftp.exe`).
2. Copy `local_settings.py.example` to `local_settings.py` and fill it in:
   the transfer server's SFTP host, port, account and key file,
   `UPLOAD_DIR`, the mail. It is never committed. The tick runs sftp in
   batch mode, so it needs a key: a password cannot be typed.
   Accept the server's host key once, by hand:
   `sftp -i C:\path\to\key -P <port> <account>@<host>`, `yes`, `bye`.
3. `python tick.py --self-test` ends with `all checks passed`.
4. Find the upload folder: `python tick.py --try out` (then `in`, and SG's
   folder) and ask SG which test file reached them. Put that folder in
   `UPLOAD_DIR`. `--try` also shows the file time `ls -ln` gives; without
   one, downloads compare contents.
5. Fill in `config/out.csv`, `in.csv`, `jobs.csv` (below).
6. `python tick.py --dry-run` says what the tick would do now.
7. Install the tick, every minute:

       schtasks /create /tn "Phase2 tick" /sc minute /mo 1 /tr "C:\path\to\python.exe C:\path\to\Phase2\AB\tick.py"

## The three lists

Times are HKT, `HH:MM`. `{YYYYMMDD}` in a name is today.

| List | Row | Done when |
|---|---|---|
| `out.csv` `Name,Folder,File,DelayMin,From,Until` | a file to put in `UPLOAD_DIR` over SFTP | uploaded, `DelayMin` after it was written, if written in the window; written again, sent again |
| `in.csv` `Name,Folder,File,From,Until,SaveTo` | a file SG sends: `Folder` on the transfer server, fetched over SFTP to `SaveTo` | a copy newer than `From` is downloaded |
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
