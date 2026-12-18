# Phase2 on AB: the transfer tick

`tick.py` runs every minute. It uploads what AB sends to SG, downloads what
SG sends to AB, starts the jobs whose inputs are in, and mails an alert
when something is late or fails. The design is `../DESIGN.md`.

## Install: deploy.cmd

1. Put this folder on AB, and your `config` folder over `config\`.
2. Double-click `deploy.cmd` (or `deploy.cmd C:\path\to\python.exe` if
   Python is not on PATH). The first time it makes `local_settings.py`
   from the example and stops: fill it in (the service account and its
   password, the SFTP host and port, `UPLOAD_DIR`, the mail; never
   committed), run it again.
3. It then installs paramiko if missing, runs every self-test, runs
   `tick.py --check` (the lists load, example values left, folders, the
   login; the server's key is saved the first time, in
   `state\known_hosts`), registers the task **Phase2 AB tick** every
   minute, and shows `tick.py --dry-run`. Any `XX` stops it, with the
   reason; `!!` lines are warnings.
4. Once, to find `UPLOAD_DIR`: `python tick.py --try out` (then `in`, and
   SG's folder) and ask SG which test file reached them.

Run `deploy.cmd` again after any change: it replaces the task, never
doubles it. To stop: `schtasks /delete /tn "Phase2 AB tick" /f`. The task
runs while you are logged on (the `S:` drive is only there then).

## If SFTP does not work: curl

`XFER = "curl"` in `local_settings.py` switches to curl over HTTPS
(`curl_xfer.py`), with the same account and password and `BASE_URL`.
Nothing else changes: the same lists, state and alerts. `--try` checks it
the same way. Switch back with `XFER = "sftp"`.

## Is the link working? ping.cmd

Double-click `ping.cmd` on both machines (or `python tick.py --ping`), then once
more on the first. Each run sends a small `phase2-ping-<side>-<time>.txt`
to the other side and lists the last pings the other side sent: when each
was sent, when it arrived, the minutes between. Nothing in either list is
touched. A `no ping yet` line on the first run is normal; still none
after both have run means that direction does not work. The two machines'
clocks are compared as they are, so a few seconds either way is noise.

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
