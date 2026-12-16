# Phase2 Nova (R) Implementation Plan

> **For agentic workers:** this plan was executed in the session that wrote it (2026-12-16); the code is in `Phase2/Nova/`. It is kept as the record of the tasks and of how each was checked.

**Goal:** `Phase2/Nova/tick.r`, run every minute on Nova, sends AB the files LULD and TD need over SFTP, sees LULD, TD and the zip arrive from AB, starts the jobs waiting on them, and mails an alert for anything late or failed.

**Architecture:** the same model as `PLAN-AB.md`: one short tick a minute, three CSV lists, a day's state file, pure rules tested with a frozen clock. SFTP is Windows OpenSSH `sftp.exe` in batch mode behind one injectable runner; a fake hub copies the file locally in the self-test. The spec is `Phase2/DESIGN.md`.

**Tech Stack:** R 3.2.2, base R only (no `startsWith`/`endsWith`, which are R 3.3). Tests run with the real R 3.2.2: `~/r322/bin/x64/Rscript.exe`.

## Global Constraints

- The repository is PUBLIC: no host, account, port, key path or target ID in a committed file; they live in `settings.r` (gitignored).
- Times are HKT `HH:MM`; `{YYYYMMDD}` is today; weekends do nothing.
- The tick never prompts: `-o BatchMode=yes`, a key, no password.
- Paths given to jobs are Windows paths (backslashes): cmd's `copy` reads `/x` as a switch.
- Push only when every self-test passed.

---

## File Structure

```
Phase2/Nova/
  p2_common.r          settings, log, mail (from Phase1's mail_report.r), state, lock, lists, rules
  tick.r               SFTP put, the tick, --send, --try, --dry-run, --run-job, self-test
  tick.cmd             the launcher Task Scheduler runs (no pause)
  settings.r.example   what to fill in
  config/out.csv, in.csv, jobs.csv   examples, placeholders only
  README.md
```

### Task 1: p2_common.r

- [x] Settings from `settings.r`, strict: an unknown name and a blank required one (`SFTP_HOST`, `SFTP_ACCOUNT`, `SFTP_KEY`, `TARGET_PREFIX`) stop it.
- [x] Phase1's log line format, to `LOG_DIR/phase2-YYYYMMDD.log`.
- [x] Mail through PowerShell's `Send-MailMessage`, no attachment, never stopping the run.
- [x] `state/YYYYMMDD.csv`: `p2_add`, `p2_has`, `p2_last`; a detail with commas and quotes reads back.
- [x] `state/tick.lock`, stale after 30 minutes.
- [x] `p2_load`: headers, unique names, `HH:MM`, `DelayMin` whole, `Needs` naming `in` rows.
- [x] Rules: `p2_out_due`, `p2_out_late`, `p2_in_check_due`, `p2_in_arrived` (modified after `From`), `p2_in_late`, `p2_now_in`, `p2_job_due`, `p2_job_alert`, `p2_fill_command`, `p2_in_paths`, with the same meaning as AB's `schedule.py`.
- [x] Check: `Rscript p2_common.r --self-test` -> `all checks passed`.

### Task 2: tick.r

- [x] `p2_sftp_put`: a batch file `put "<local>" "<TARGET_PREFIX><name>"`, run as `sftp -b <batch> -i <key> -P <port> -o BatchMode=yes <account>@<host>`; the exit status and message on failure.
- [x] `p2_tick`: out rows sent, in rows seen, jobs started detached (`Rscript tick.r --run-job NAME`, `wait = FALSE`), alerts once each; `act = FALSE` for `--dry-run`.
- [x] `p2_run_job`: the command in cmd, `(command) >> log 2>&1`, its exit code recorded as `ended`.
- [x] `--send NAME`, `--try`, the lock around the tick.
- [x] Check: `Rscript tick.r --self-test` -> `all checks passed` (prefix, batch mode, delay, rewrite, arrival, job once, failure mailed once, LATE then NOW IN, a failed send recorded, a job's exit code, Saturday).
- [x] Check on a copy with the real `sftp.exe` against a closed port and a real detached job: the error recorded as `send-failed`, the job's `ended 4` picked up by the next tick and alerted once.

### Task 3: launcher, examples, README

- [x] `tick.cmd`, `settings.r.example`, the three example lists (they load: 9 out, 6 in, 6 jobs), `README.md`.
- [x] Scan for sensitive names, every self-test, then commit and push.
