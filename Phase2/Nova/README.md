# Phase2 on Nova: the transfer tick

`tick.r` runs every minute (through `tick.cmd`). It sends AB the files
LimitUpDown and TradingData need, over SFTP to SG's file transfer hub. It
sees LimitUpDown, TradingData and the day's zip arrive from AB, starts the
jobs waiting on them (copying LULD and TD to the environments, `historical.r`
on the zip), and mails an alert when something is late or fails. The design
is `../DESIGN.md`.

## Install: deploy.cmd

1. Put this folder on Nova, and your `config` folder over `config\`.
2. Double-click `deploy.cmd` (or `deploy.cmd C:\path\to\R-3.2.2\bin\x64\Rscript.exe`
   if R 3.2.2 is not on PATH). The first time it makes `settings.r` from
   the example and stops: fill it in (the hub, its port, the account, the
   key file, the target prefix, the mail; never committed), run it again.
3. It then finds R and keeps its path in `rscript.cmd`, runs the
   self-tests, runs `tick.cmd --check` (the lists load, example values
   left, folders, the key, the login; the hub's key is saved the first
   time, so no hand `yes` is needed), registers the task
   **Phase2 Nova tick** every minute, and shows `tick.cmd --dry-run`.
   Any `XX` stops it, with the reason; `!!` lines are warnings.
4. Once: `tick.cmd --try` puts `<prefix>phase2-try-...txt` on the hub; it
   should reach AB's transfer server without the prefix.

Run `deploy.cmd` again after any change: it replaces the task, never
doubles it. To stop: `schtasks /delete /tn "Phase2 Nova tick" /f`. The
task runs while you are logged on.

## Dispatch into the Nova instances

Each LULD and TD job copies the file that arrived into every instance of
`config\instances.csv` (`Group,Instance,Folder`, Group `pilot` or
`prod`): `limitUpDown.csv` into `<Folder>\userconf\HistoData`,
`TradingData.csv` into `<Folder>\userconf\Referential`, through a
temporary name so an instance never reads half a file. Its command is
`"{here}\tick.cmd" --dispatch HistoData {in:luld_1}`.

**Two flags in `settings.r`, `DISPATCH_PILOT` and `DISPATCH_PROD`, both
`FALSE` unless set.** A group switched off is not touched: the file still
arrives, is logged, and the job says `not dispatched`. `tick.cmd --check`
(and so `deploy.cmd`) shows each flag. Every copy is a `dispatched` line
in the transfers log; a missing `userconf` folder fails the job (mailed).

## Is the link working? ping.cmd

Double-click `ping.cmd` on both machines (or `tick.cmd --ping`), then once
more on the first. Each run sends a small `phase2-ping-<side>-<time>.txt`
to the other side and lists the last pings the other side sent: when each
was sent, when it arrived, the minutes between. Nothing in either list is
touched. A `no ping yet` line on the first run is normal; still none
after both have run means that direction does not work. The two machines'
clocks are compared as they are, so a few seconds either way is noise.

## The private key

Keep the key file **outside** this folder, so a new copy of Phase2 never
carries it off or loses it, for example `C:\Users\<you>\.ssh\phase2_key`
(make the `.ssh` folder if there is none). Point `SFTP_KEY` in `settings.r`
at it, with forward slashes or doubled backslashes. It must be an OpenSSH
key (a file starting `-----BEGIN OPENSSH PRIVATE KEY-----` or `-----BEGIN
RSA PRIVATE KEY-----`); a PuTTY `.ppk` must first be exported with
PuTTYgen (Conversions, Export OpenSSH key). `deploy.cmd` (through
`tick.cmd --check`) makes it readable by your account only, since
`sftp` refuses a key other users can read, and says so if it is inside
this folder.

## The transfers log

`logs\transfers-YYYYMMDD.csv`: one line per file sent or arrived, when,
the file's modified time, and the minutes between (see `../DESIGN.md`).
It is what the job times are adjusted from.

## The three lists

Times are HKT, `HH:MM`. `{YYYYMMDD}` in a name is today. Saturday and
Sunday do nothing.

| List | Row | Done when |
|---|---|---|
| `out.csv` `Name,Folder,File,DelayMin,From,Until` | a file to send to AB | put on the hub, `DelayMin` after it was written, if written in the window; written again, sent again; `*` `*`: sent whenever it changes, never late |
| `in.csv` `Name,Folder,File,From,Until,SaveTo` | a file AB sends: `Folder` on SG's SFTP hub, downloaded to `SaveTo` on Nova | the hub's time for it (`ls -ln`, to the minute) is at or after `From` and not the copy already fetched; downloaded through `<name>.part` |
| `jobs.csv` `Name,Command,Needs,NotBefore,Until` | a command, run by cmd | started once, after `NotBefore`, when every `in` row of `Needs` (`a|b`) is in; `{in:NAME}` is that file's path |

LimitUpDown comes five times a day and TradingData four times: each time is its
own `in` row (`luld_1`, `luld_2`, `luld_3`), with a window from when AB can
have it ready, and its own copy job.

## Alerts

One mail each, once: `[Phase2] Nova LATE out NAME`, `LATE in NAME`,
`NOW IN NAME` (late, then in after all), `JOB NAME NOT STARTED`,
`JOB NAME FAILED (exit N)`.

## Where things are

| | |
|---|---|
| `state/YYYYMMDD.csv` | every event of the day; delete a line to redo that step |
| `state/tick.lock` | a tick is running (taken as stale after 30 minutes) |
| `logs/phase2-YYYYMMDD.log` | every tick's lines |
| `logs/phase2-job-NAME-YYYYMMDD.log` | a job's own output |

## copy_outputs.cmd

A standalone helper, separate from the tick: it copies one
`limitUpDown.csv` to the Test, pilot and prod `HistoData` folders and one
`TradingData.csv` to the pilot and prod folders, each through a `.tmp`
name then renamed. Set `LULD_IN`, `TD_IN` and `STATIC` (the share folder
holding Test, pilot and prod) at the top, then double-click it; an empty
input is skipped, and each copy prints `ok` or `XX`.
