# Phase2 on AB: the transfer tick

`tick.py` runs every minute. It uploads what AB sends to SG, downloads what
SG sends to AB, starts the jobs whose inputs are in, and mails an alert
when something is late or fails. The design is `../DESIGN.md`.

## Install

1. Python 3 (the one Phase1 uses), and paramiko for SFTP:
   `pip install -r requirements.txt`.
2. Copy `local_settings.py.example` to `local_settings.py` and fill it in:
   the service account and its password, the SFTP host and port,
   `UPLOAD_DIR`, the mail. It is never committed.
3. `python tick.py --self-test` ends with `all checks passed`.
4. Find the upload folder: `python tick.py --try out` (then `in`, and SG's
   folder) and ask SG which test file reached them. Put that folder in
   `UPLOAD_DIR`. The first connection trusts the server's key and keeps it
   in `state\known_hosts`; a later connection to a server with another key
   is refused.
5. Fill in `config/out.csv`, `in.csv`, `jobs.csv` (below).
6. `python tick.py --dry-run` says what the tick would do now.
7. Install the tick, every minute:

       schtasks /create /tn "Phase2 tick" /sc minute /mo 1 /tr "C:\path\to\python.exe C:\path\to\Phase2\AB\tick.py"

## If SFTP does not work: curl

`XFER = "curl"` in `local_settings.py` switches to curl over HTTPS
(`curl_xfer.py`), with the same account and password and `BASE_URL`.
Nothing else changes: the same lists, state and alerts. `--try` checks it
the same way. Switch back with `XFER = "sftp"`.

## The transfers log

`logs\transfers-YYYYMMDD.csv`: one line per file sent or arrived, when,
the file's modified time, and the minutes between (see `../DESIGN.md`).
It is what the job times are adjusted from.

## The three lists

Times are HKT, `HH:MM`. `{YYYYMMDD}` in a name is today.

| List | Row | Done when |
|---|---|---|
| `out.csv` `Name,Folder,File,DelayMin,From,Until` | a file to put in `UPLOAD_DIR` | uploaded, `DelayMin` after it was written, if written in the window; written again, sent again |
| `in.csv` `Name,Folder,File,From,Until,SaveTo` | a file SG sends: `Folder` on the transfer server, fetched to `SaveTo` | a copy newer than `From` is downloaded; `*` `*`: fetched whenever it changes, never late |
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
