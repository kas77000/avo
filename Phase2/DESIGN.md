# Phase2 design: files between AB and SG, on a schedule

Status: agreed with the user on 2026-12-16; built the same day
(`AB/`, `Nova/`; the plans are `PLAN-AB.md` and `PLAN-Nova.md`).

## What changes

Phase1 left one step to a person: copying `phase1-YYYYMMDD.zip` from AB to
Nova. Phase2 automates the transfer both ways, and moves LimitUpDown and
TradingData from Nova to AB:

| | Before (Phase1) | After (Phase2) |
|---|---|---|
| The zip, AB -> Nova | copied by hand | AB uploads it, Nova's watchdog sees it arrive and starts `historical.r` |
| LimitUpDown, TradingData | `limit_up_down.r`, `trading_data.r` on Nova, from the zip | `Phase0/AB/LimitUpDown` and `Phase0/AB/TradingData` on AB, unchanged (AB has B-PIPE), uploaded to SG |
| Files LULD/TD need from SG | - | Nova sends them over SFTP, AB's watchdog fetches them |

Nova keeps only `historical.r` from Phase1. `run_phase1.cmd` is no longer
run for LULD and TD.

## The two transports

**SG -> AB, SFTP, from Nova.** SG's file transfer hub has a flow for us. A
file is put as `<TARGET_PREFIX><name>` (the prefix is the flow's target ID
and an underscore) and is delivered to AB's transfer server, in the
incoming folder for SG, as `<name>`, the prefix taken off. Tested by hand on
2026-10-14 and since. Nova runs Windows OpenSSH's `sftp.exe` in batch mode:

```
sftp -b <batch file> -i <KEY_FILE> -P <PORT> <ACCOUNT>@<HOST>
    put "C:/path/to/file.csv" "<TARGET_PREFIX>file.csv"
```

**AB <-> AB's transfer server, SFTP, from AB; curl as the second
option.** AB's transfer server holds what SG sent and takes what AB
uploads. AB logs in with its service account and password. Windows'
`sftp.exe` cannot be given a password by a scheduled job, so AB uses
paramiko (`xfer.py`). The first connection trusts the server's key and
saves it; a later different key is refused. If SFTP does not work,
`XFER = "curl"` switches to curl over HTTPS (`curl_xfer.py`, the password
on curl's standard input, never its command line). A curl download from
SG's folder worked by hand on 2026-12-16. Which folder an upload must go to
for SG to receive it (`in`, `out` or SG's folder) is **not known yet**: it
is the setting `UPLOAD_DIR`, and `--try` (below) is how it is found.

Every host, account, port, key path, folder name and the target ID are
settings, in files that are never committed. **The repository is public.**

## Layout

```
Phase2/
  AB/      Python 3, on AB: tick.py (upload, download, jobs), its config
  Nova/    R 3.2.2, on Nova: tick.r (SFTP send, arrival check, jobs), its config
```

Like Phase0 and Phase1, each folder stands alone: the few helpers it shares
with Phase1 (the mailer, the log) are copied in, not imported across.

## The model: one tick a minute, three lists

Windows Task Scheduler runs each side's tick **every minute**. A tick reads
its three lists and its state for the day, does what is due, records it,
and exits. When nothing is due it takes under a second. A reboot or a crash
costs at most one minute: the next tick catches up from the state file.

All times are the machine's clock, **HKT**. A file name can carry
`{YYYYMMDD}`, today's date. Every row has a window, `From` to `Until`: the
tick acts on it only inside the window, and a row not done when `Until`
passes is an alert. Weekends are skipped; holidays are not known, so a
holiday gives alerts that day.

### `config/out.csv`: files to send

```
Name,Folder,File,DelayMin,From,Until
zip,C:/path/to/export,phase1-{YYYYMMDD}.zip,1,18:15,19:15
```

A file is sent once its modified time is inside the window and it is at
least `DelayMin` minutes old (so a file still being written is not taken).
A file modified again later in the window is sent again: the state keeps
the modified time last sent. Both sides send over SFTP; AB puts its files in
`UPLOAD_DIR`. Sent once means done; a failed send is retried on the next
tick until `Until`.

### `config/in.csv`: files expected from the other side

```
Name,Folder,File,From,Until
zip,C:/path/to/inbox,phase1-{YYYYMMDD}.zip,18:15,19:30
```

- **On Nova**, AB's files wait on SG's SFTP hub (the user, 2026-12-18),
  so Nova fetches them as AB does: `Folder` is the folder on the hub,
  `SaveTo` the folder on Nova. Each tick in the window lists the file
  (`-ls -ln`, which sftp formats itself, in this machine's clock, to the
  minute); a time at or after `From` that is not the copy already fetched
  is downloaded (`<name>.part`, renamed when complete). Arrived means
  downloaded.
- **On AB**, `Folder` is the folder on the transfer server, plus a
  `SaveTo` column: the share folder it is downloaded to. Each tick in the
  window asks the server for the file's time (SFTP `stat`, or curl's
  `Last-Modified`); a time after `From`, and newer than the copy already
  fetched, is downloaded (to `<name>.part`, renamed when complete).
  Arrived means downloaded.

A file that comes several times a day (LimitUpDown, TradingData) has one
row per window: `luld_0730`, `luld_0759`, and so on.

### `config/jobs.csv`: what to run once its inputs are in

```
Name,Command,Needs,NotBefore,Until
historical,Rscript historical.r {in:zip},zip,18:15,21:00
```

A job starts on the first tick where every `in` row in `Needs` (`|`
between several) has arrived today and `NotBefore` has passed. It runs at
most once a day. `{in:<name>}` is replaced with that file's path. The job
is started detached (never through a `.cmd` that ends with `pause`), so a long job never blocks the next ticks; a small
wrapper records its exit code in the state when it ends. A job that has not
started by `Until`, or ends with a non-zero code, is an alert.

On AB, a LimitUpDown or TradingData job ends by uploading its own file at
once, without waiting for the next tick:

```
luld_0730,"python limit_up_down.py && python tick.py --send luld_0730",nova_inputs,07:00,07:25
```

`tick.py --send <name>` sends one `out` row now. The tick still covers it:
if that upload failed, the next tick retries it.

## The runs, and what each needs

Seven runs a day. What each reads comes from its own settings
(`local_settings.py.example` / `settings.r.example`), and every input that
lives on Nova today makes an SG -> AB `out` row:

| Side | Run | Times a day | Reads | From SG (Nova `out` -> AB `in`) | Sends |
|---|---|---|---|---|---|
| AB | `Phase0/AB/LimitUpDown` | 5: 07:31, 08:00, 09:04, 10:40, 10:55 | the CrossCode; `TSR_DIR`: `spol_JKT.tsr` and India's `in-nse_drv.stra`, `in-bse_drv.stra`; kdb; B-PIPE | `CrossCode.csv`, the three ATS files | `limitUpDown.csv` |
| AB | `Phase0/AB/TradingData` | 4: 05:30, 06:30, 08:05, 10:57 | the CrossCode; the MSCI mapping, the open-auction override, the HKEX CAS list, the NSE and BSE CAS lists (each optional); kdb | `CrossCode.csv` and those five files | `TradingData.csv` |
| AB | `Phase1/AB/extract.py` | 1, 18:15 | the CrossCode; kdb | `CrossCode.csv` | `phase1-YYYYMMDD.zip` |
| Nova | `Phase1/Nova/historical.r` | 1 | the zip; Nova's own CrossCode and config | - | - |

- **LimitUpDown takes every venue whose cutoff has passed** when it runs
  (`limit_up_down.py:1289`), so its five runs need no argument: each
  covers the venues up to its time. The times are the old R tasks' on
  Nova (2026-12-18), with its 09:05/09:10/09:15 runs made one at 09:04: a
  run takes 5 to 10 minutes on AB, so runs 5 minutes apart would overlap,
  and China's limits (cutoff 09:03) must reach Nova by its 09:15 auction.
  Each run adds the venues whose `markets.csv` cutoff it is just after. The five windows are set in
  `jobs.csv`, after the cutoffs they are meant to catch.
- **Nova dispatches LULD and TD into its instances** (2026-12-18): each
  arrival's job copies the file into `userconf\HistoData` (LULD) or
  `userconf\Referential` (TD) of every pilot and prod instance in
  `config/instances.csv`, each group behind its own flag in `settings.r`
  (`DISPATCH_PILOT`, `DISPATCH_PROD`, FALSE unless set), since these are
  production folders. `tick.r --dispatch SUBFOLDER FILE`.
- **A job waits only for what is in its `Needs`.** Every input is an `in`
  row, so a missing one is always an alert. One left out of `Needs` (for
  example a file that rarely changes, or one TradingData treats as
  optional) does not hold the job: it runs on the last copy fetched, as
  it does today.

## Files that change now and then: `*`

`From` and `Until` both `*` mark a file that does not change every day (a
dictionary, a CAS list, one last changed years ago). Nova sends it
whenever its modified time changes, `DelayMin` after, and keeps the stamp
last sent in `state/sent/<Name>.txt`, so a file unchanged since last week
is not sent again; one never sent yet is sent at the first tick. AB looks
for it on every tick and fetches it whenever the server's time differs
from the copy kept, which takes the server's time. Never late, never
mailed. A job may not list one in `Needs` (it may not come today): it runs
on the last copy, as it does today. Every file SG sends is `*` (the
user's choice, 2026-12-18): a file not produced one day is no reason to
hold a run, which uses the latest copy; so the LULD and TD jobs wait on
nothing and start at their `NotBefore`.

## The chain

| Side | Step |
|---|---|
| Nova | the files LULD/TD need are made at known times: `out` rows, each sent `DelayMin` after |
| AB | `in` rows fetch them; the LULD/TD `jobs` start once all are in, and upload their file at once |
| Nova | `in` rows for LULD and TD, one per window, from when AB can have each ready |
| AB | the extract starts at 18:15 HKT (its own scheduled task) and takes 30 to 40 minutes, an hour at most: `out` row `zip`, 18:15 to 19:15 |
| Nova | `in` row `zip`; the `historical` job starts as soon as it is in |

Since LULD and TD no longer need the zip, the evening extract can be
`extract.py --for ticks`, which is what `historical.r` reads.

## The transfers log

`LOG_DIR/transfers-YYYYMMDD.csv`, on each side, one line per file sent or
arrived: `time,event,name,file,modified,minutes`. `time` is the clock when
the send finished or the arrival was seen; `modified` is the file's time
(the local file for a send; the transfer server's for an AB arrival; the
hub's for a Nova arrival); `minutes` is the gap. Reading a Nova `sent`
line against AB's `arrived` line for the same file gives how long the hub
takes to deliver, and the other way round; an arrival's own `minutes` is
how long the file sat before a tick saw it. It is what the job times are
tuned from.

## State, and overlapping ticks

`state/YYYYMMDD.csv`, one line per event: `time,kind,name,event,detail`
(`sent`, `send-failed`, `arrived`, `started`, `ended`, `alert`, ...). A
tick reads today's file to know what is done. It is plain text: deleting a
line makes the tick do that step again.

A tick that is still running (a big upload) when the next one starts would
double the work, so a tick takes `state/tick.lock` first; a lock older than
30 minutes is taken as left by a crash and replaced. A tick that finds a
live lock exits at once.

## Alerts

One mail per alert, as it happens, through the existing mailers (AB's
`mailer.py`; on Nova, PowerShell's `Send-MailMessage`, as `mail_report.r`
does):

- `[Phase2] <side> LATE out <name>`: not sent by `Until`;
- `[Phase2] <side> LATE in <name>`: not arrived by `Until`;
- `[Phase2] <side> JOB <name> FAILED (exit N)` / `NOT STARTED`;
- `[Phase2] <side> NOW IN <name>`: a late file that arrived after all.

Each alert is mailed once (the state records it). Every tick appends to
`LOG_DIR/phase2-YYYYMMDD.log` with Phase1's levels: `..`, `ok`, `!!`, `XX`.
A mail that cannot be sent is one `!!` line and changes nothing else.

## Commands

| | AB | Nova |
|---|---|---|
| the tick, every minute | `python tick.py` | `Rscript tick.r` (from `tick.cmd`) |
| send one row now | `python tick.py --send NAME` | `Rscript tick.r --send NAME` |
| what is due, doing nothing | `python tick.py --dry-run` | `Rscript tick.r --dry-run` |
| try the link | `python tick.py --try FOLDER` | `Rscript tick.r --try` |
| check the setup | `python tick.py --check` | `tick.cmd --check` |
| test both directions | `ping.cmd` (`--ping`) | `ping.cmd` (`--ping`) |
| install | `deploy.cmd` | `deploy.cmd` |
| self-test | `python tick.py --self-test` | `Rscript tick.r --self-test` |

`--try` on AB uploads a small dated test file to `FOLDER` on the transfer
server, downloads it back, and prints the server's `Last-Modified`: to find
which folder reaches SG, and to check the date the download watchdog relies
on. On Nova it puts a small test file over SFTP, to check the key and the
flow.

Each side installs with its `deploy.cmd`: interpreter found, settings
made from the example if missing (then it stops), every self-test,
`--check` (the lists load, example values left, folders, the login, the
server's key saved the first time), the every-minute task registered or
replaced, and a `--dry-run`. Any `XX` stops it before the task is
registered.

## Tests

The self-tests run with no network and no clock: the time is passed in, the
folders are temp folders, and the SFTP client, `sftp` and `curl` are replaced by stubs that
records what it was asked and copies the file locally. They cover: the
delay and the window; a file rewritten in the window sent again; the
`{YYYYMMDD}` name; arrival per window for a file that comes several times;
a job waiting on its inputs, started once, its exit code recorded; each
alert mailed once; the lock; a failed send retried. Nova's are run with the
real R 3.2.2.

## Not in this design

From the TODO list, separate pieces of work: porting CrossCodeGenerator to
Python, why Australia does not work, and dispatching the one-line trades of
past markets.

## To find out on the first days

- `UPLOAD_DIR`: which folder of AB's transfer server reaches SG (`--try`),
  and which folder of SG's hub a file from AB lands in (Nova's `in.csv`
  `Folder`).
- Whether AB's transfer server gives each file's time over SFTP. If
  not, AB compares the file's content with the copy last fetched.
- Whether the hub delivers a file still being written over SFTP. If it
  does, Nova puts `<name>.part` and renames it once complete.
- The times of the Nova files LULD and TD need, and of each LULD/TD window.
- That a job started by a tick keeps running once the tick has ended,
  under Task Scheduler: start a long job and watch it finish.
