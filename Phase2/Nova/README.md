# Phase2 on Nova: the transfer tick

`tick.r` runs every minute (through `tick.cmd`). It sends AB the files
LimitUpDown and TradingData need, over SFTP to SG's file transfer hub. It
sees LimitUpDown, TradingData and the day's zip arrive from AB, starts the
jobs waiting on them (copying LULD and TD to the environments, `historical.r`
on the zip), and mails an alert when something is late or fails. The design
is `../DESIGN.md`.

## Install

1. R 3.2.2, as for Phase1. Nothing else to install: `sftp.exe` is Windows'
   own OpenSSH (`C:\Windows\System32\OpenSSH\sftp.exe`).
2. Copy `settings.r.example` to `settings.r` and fill it in: the hub, its
   port, the account, the key file, the target prefix, the mail. It is
   never committed.
3. **Accept the hub's host key once, by hand.** The tick runs in batch mode
   and never answers a prompt:

       sftp -i C:\path\to\key -P <port> <account>@<hub>

   answer `yes`, then `bye`.
4. Set `RSCRIPT` in `tick.cmd` to R 3.2.2's `Rscript.exe`.
5. Check: `Rscript p2_common.r --self-test` and `Rscript tick.r --self-test`
   end with `all checks passed`.
6. Check the link: `tick.cmd --try` puts `<prefix>phase2-try-...txt` on the
   hub; it should reach AB's transfer server, in SG's folder, without the
   prefix.
7. Fill in `config/out.csv`, `in.csv`, `jobs.csv` (below). `tick.cmd --dry-run`
   says what the tick would do now.
8. Install the tick, every minute:

       schtasks /create /tn "Phase2 tick" /sc minute /mo 1 /tr "C:\path\to\Phase2\Nova\tick.cmd"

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
| `in.csv` `Name,Folder,File,From,Until` | a file AB sends, where the hub delivers it | it is modified after `From` |
| `jobs.csv` `Name,Command,Needs,NotBefore,Until` | a command, run by cmd | started once, after `NotBefore`, when every `in` row of `Needs` (`a|b`) is in; `{in:NAME}` is that file's path |

LimitUpDown comes four times a day and TradingData twice: each time is its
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
