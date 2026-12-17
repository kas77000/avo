# tick.r: the Phase2 tick on Nova, run every minute by Task Scheduler
# (through tick.cmd).
#
#     Rscript tick.r                 the tick
#     Rscript tick.r --dry-run       what is due, doing nothing
#     Rscript tick.r --send NAME     send one out row now
#     Rscript tick.r --try           put a small test file over SFTP
#     Rscript tick.r --run-job NAME  (started by the tick) run one job
#     Rscript tick.r --self-test
#
# It sends the out.csv files to AB over SFTP (as TARGET_PREFIX + name, the
# hub takes the prefix off), sees the in.csv files from AB arrive, starts
# the jobs.csv jobs whose inputs are in, and mails an alert for anything
# late or failed. See ../DESIGN.md and README.md.
#
# Exit status: 0 done or nothing to do, 1 something failed, 2 a bad
# argument, setting or list. R 3.2.2, base R only.

local({
  f <- grep("^--file=", commandArgs(FALSE), value = TRUE)
  dir <- if (length(f)) dirname(sub("^--file=", "", f[1])) else "."
  source(file.path(dir, "p2_common.r"))
})

P2_SIDE <- "Nova"

# -- SFTP -----------------------------------------------------------------

# The remote name: the hub's prefix, in SFTP_REMOTE_DIR when set.
p2_remote <- function(s, name) {
  r <- paste0(s$TARGET_PREFIX, name)
  if (nzchar(s$SFTP_REMOTE_DIR)) paste0(sub("/+$", "", s$SFTP_REMOTE_DIR), "/", r)
  else r
}

# Puts one file in batch mode (no prompt: the key, no password). "" when
# done, else why. run is system2, or a fake in the self-test.
p2_sftp_put <- function(s, local, name, run = system2) {
  batch <- tempfile("phase2-sftp-", fileext = ".txt")
  on.exit(unlink(batch))
  writeLines(sprintf('put "%s" "%s"', normalizePath(local, winslash = "/"),
                     p2_remote(s, name)), batch)
  out <- tryCatch(suppressWarnings(run(
    s$SFTP_EXE, c("-b", shQuote(batch, type = "cmd"),
                  "-i", shQuote(s$SFTP_KEY, type = "cmd"),
                  "-P", s$SFTP_PORT, "-o", "BatchMode=yes",
                  paste0(s$SFTP_ACCOUNT, "@", s$SFTP_HOST)),
    stdout = TRUE, stderr = TRUE)),
    error = function(e) structure(conditionMessage(e), status = -1L))
  status <- attr(out, "status")
  if (is.null(status) || status == 0) return("")
  msg <- trimws(out[nzchar(trimws(out))])
  paste0("sftp exit ", status, if (length(msg)) paste0(": ",
                                                       paste(msg, collapse = " ")))
}

# LOG_DIR/transfers-YYYYMMDD.csv: one line per file sent or arrived, the
# clock time it happened, the file's modified time (on Nova's disk, for a
# send or a file the hub delivered) and the minutes between the two.
p2_transfer_log <- function(s, event, name, file, modified, when = Sys.time()) {
  dir.create(s$LOG_DIR, recursive = TRUE, showWarnings = FALSE)
  p <- file.path(s$LOG_DIR, paste0("transfers-", format(when, "%Y%m%d"),
                                   ".csv"))
  new <- !file.exists(p)
  mins <- sprintf("%.1f", as.numeric(difftime(when, modified, units = "mins")))
  cat(if (new) "time,event,name,file,modified,minutes\n",
      paste(format(when, "%Y-%m-%d %H:%M:%S"), event, name, file,
            p2_stamp(modified), mins, sep = ","), "\n",
      file = p, append = TRUE, sep = "")
}

p2_send_one <- function(s, row, day, st, log, run = system2) {
  name <- p2_fill(row$File, day)
  path <- file.path(row$Folder, name)
  mt <- p2_mtime(path)
  if (is.null(mt)) {
    log$warn(paste0("out ", row$Name, ": ", path, " does not exist"))
    return(FALSE)
  }
  why <- p2_sftp_put(s, path, name, run)
  if (nzchar(why)) {
    p2_add(st, "out", row$Name, "send-failed", substr(why, 1, 200))
    log$warn(paste0("out ", row$Name, ": ", why))
    return(FALSE)
  }
  p2_add(st, "out", row$Name, "sent", p2_stamp(mt))
  p2_transfer_log(s, "sent", row$Name, name, mt)
  if (p2_on_change(row)) {
    p <- p2_last_sent_path(s, row)
    dir.create(dirname(p), showWarnings = FALSE, recursive = TRUE)
    writeLines(p2_stamp(mt), p)
  }
  log$ok(paste0("sent ", row$Name, ": ", name, " (", p2_stamp(mt), ")"))
  TRUE
}

# -- jobs -----------------------------------------------------------------

p2_tick_path <- function() file.path(p2_here(), "tick.r")

# Starts `Rscript tick.r --run-job NAME` and returns at once, so a long job
# never holds up the next ticks.
p2_start_job <- function(s, name) {
  system2(s$RSCRIPT, c(shQuote(p2_tick_path(), type = "cmd"), "--run-job",
                       shQuote(name, type = "cmd")),
          wait = FALSE, stdout = NULL, stderr = NULL)
}

# Runs one job in cmd, its output appended to its own log; records the exit
# code as the job's `ended` event and returns it.
p2_run_job <- function(s, name, now, log, shell_run = shell) {
  day <- as.Date(format(now, "%Y-%m-%d"))
  cfg <- p2_load(s$CONFIG_DIR)
  i <- match(name, cfg$jobs$Name)
  if (is.na(i)) {
    log$fail(paste("no job named", name, "in jobs.csv"))
    return(2L)
  }
  command <- p2_fill_command(cfg$jobs$Command[i],
                             p2_in_paths(cfg[["in"]], day))
  dir.create(s$LOG_DIR, recursive = TRUE, showWarnings = FALSE)
  out <- file.path(s$LOG_DIR, sprintf("phase2-job-%s-%s.log", name,
                                      format(day, "%Y%m%d")))
  cat("--- ", command, "\n", sep = "", file = out, append = TRUE)
  rc <- suppressWarnings(shell_run(paste0("(", command, ") >> \"",
                         normalizePath(out, winslash = "\\"), "\" 2>&1"),
                  wait = TRUE))
  rc <- as.integer(rc)
  p2_add(p2_day_state(s$STATE_DIR, day), "job", name, "ended", rc)
  log$info(paste0("job ", name, " ended, exit ", rc))
  rc
}

# -- the tick -------------------------------------------------------------

p2_tick <- function(s, now, log, run = system2, start = p2_start_job,
                    mail = NULL, act = TRUE) {
  if (is.null(mail)) mail <- function(subject, body) p2_mail(s, subject, body, log)
  day <- as.Date(format(now, "%Y-%m-%d"))
  if (!p2_workday(day)) {
    log$info(paste0(format(day), " is a ", weekdays(day), ": nothing to do"))
    return(0L)
  }
  cfg <- p2_load(s$CONFIG_DIR)
  st <- p2_day_state(s$STATE_DIR, day, function() now)
  if (!act) st$path <- NULL                 # a dry run records nothing
  failed <- FALSE
  alert <- function(kind, name, what, label, body) {
    if (!act) return(log$info(paste("would alert:", label)))
    p2_add(st, kind, name, "alert", what)
    log$warn(label)
    mail(paste("[Phase2]", P2_SIDE, label), body)
  }

  outs <- cfg$out
  for (i in seq_len(nrow(outs))) {
    row <- outs[i, ]
    path <- file.path(row$Folder, p2_fill(row$File, day))
    if (!is.null(p2_out_due(row, day, now, p2_mtime(path), st,
                            p2_last_sent(s, row)))) {
      if (act) failed <- !p2_send_one(s, row, day, st, log, run) || failed
      else log$info(paste0("would send ", row$Name, ": ", path))
    }
    if (p2_out_late(row, day, now, st)) {
      alert("out", row$Name, "late", paste("LATE out", row$Name),
            paste0(path, " was not sent by ", row$Until, "."))
    }
  }

  ins <- cfg[["in"]]
  for (i in seq_len(nrow(ins))) {
    row <- ins[i, ]
    path <- file.path(row$Folder, p2_fill(row$File, day))
    if (p2_in_check_due(row, day, now, st)) {
      mt <- p2_mtime(path)
      if (p2_in_arrived(row, day, mt)) {
        if (act) {
          p2_add(st, "in", row$Name, "arrived", p2_stamp(mt))
          p2_transfer_log(s, "arrived", row$Name, basename(path), mt)
          log$ok(paste0("in ", row$Name, ": ", path, " (", p2_stamp(mt), ")"))
        } else log$info(paste0("would take as in ", row$Name, ": ", path))
      }
    }
    if (p2_in_late(row, day, now, st)) {
      alert("in", row$Name, "late", paste("LATE in", row$Name),
            paste0(path, " had not arrived by ", row$Until, "."))
    }
    if (p2_now_in(row, st)) {
      alert("in", row$Name, "now-in", paste("NOW IN", row$Name),
            paste0(path, " arrived after all: ",
                   p2_last(st, "in", row$Name, "arrived"), "."))
    }
  }

  jobs <- cfg$jobs
  for (i in seq_len(nrow(jobs))) {
    job <- jobs[i, ]
    if (p2_job_due(job, day, now, st)) {
      if (act) {
        start(s, job$Name)
        p2_add(st, "job", job$Name, "started")
        log$ok(paste("started job", job$Name))
      } else log$info(paste("would start job", job$Name))
    }
    what <- p2_job_alert(job, day, now, st)
    if (identical(what, "not-started")) {
      needs <- p2_needs(job$Needs)
      alert("job", job$Name, what, paste("JOB", job$Name, "NOT STARTED"),
            paste0(job$Name, " had not started by ", job$Until,
                   ": waiting for ",
                   if (length(needs)) paste(needs, collapse = ", ")
                   else "nothing", "."))
    } else if (identical(what, "failed")) {
      code <- p2_last(st, "job", job$Name, "ended")
      alert("job", job$Name, what,
            paste0("JOB ", job$Name, " FAILED (exit ", code, ")"),
            paste0(job$Command, "\nended with exit ", code,
                   "; its output is in ", s$LOG_DIR, "."))
    }
  }
  if (failed) 1L else 0L
}

p2_try <- function(s, log, run = system2) {
  now <- Sys.time()
  name <- sprintf("phase2-try-%s.txt", format(now, "%Y%m%d-%H%M%S"))
  local <- file.path(tempdir(), name)
  writeLines(paste("Phase2 --try from Nova at", format(now)), local)
  on.exit(unlink(local))
  why <- p2_sftp_put(s, local, name, run)
  if (nzchar(why)) {
    log$fail(why)
    return(1L)
  }
  log$ok(paste0("put ", p2_remote(s, name),
                ": check that ", name, " reaches AB"))
  0L
}

# -- main -----------------------------------------------------------------

p2_main <- function(args) {
  opt <- function(flag) {
    i <- match(flag, args)
    if (is.na(i)) return(NULL)
    if (i == length(args)) stop(flag, " needs a value", call. = FALSE)
    args[i + 1]
  }
  s <- tryCatch(p2_settings(), error = function(e) {
    cat("XX  ", conditionMessage(e), "\n", sep = "", file = stderr())
    NULL
  })
  if (is.null(s)) return(2L)
  now <- as.POSIXct(trunc(Sys.time(), "secs"))
  log <- p2_log_open(s$LOG_DIR, as.Date(format(now, "%Y-%m-%d")))
  tryCatch({
    if ("--try" %in% args) return(p2_try(s, log))
    job <- opt("--run-job")
    if (!is.null(job)) return(p2_run_job(s, job, now, log))
    send <- opt("--send")
    if (!is.null(send)) {
      cfg <- p2_load(s$CONFIG_DIR)
      i <- match(send, cfg$out$Name)
      if (is.na(i)) {
        log$fail(paste("no out row named", send))
        return(2L)
      }
      day <- as.Date(format(now, "%Y-%m-%d"))
      st <- p2_day_state(s$STATE_DIR, day, function() now)
      return(if (p2_send_one(s, cfg$out[i, ], day, st, log)) 0L else 1L)
    }
    act <- !("--dry-run" %in% args)
    lock <- file.path(s$STATE_DIR, "tick.lock")
    if (act && !p2_lock(lock)) {
      log$info("another tick is running")
      return(0L)
    }
    if (act) on.exit(p2_unlock(lock), add = TRUE)
    p2_tick(s, now, log, act = act)
  }, error = function(e) {
    log$fail(conditionMessage(e))
    2L
  })
}

# -- self-test ------------------------------------------------------------

p2_tick_self_test <- function() {
  t <- p2_checker()
  check <- t$check
  tmp <- tempfile("p2tick-")
  dir.create(tmp)
  on.exit(unlink(tmp, recursive = TRUE))
  dir.create(file.path(tmp, "config"))
  for (d in c("drop", "inbox", "hub")) dir.create(file.path(tmp, d))
  writeLines(c("Name,Folder,File,DelayMin,From,Until",
               paste0("cc,", tmp, "/drop,CrossCode.csv,10,06:00,06:45")),
             file.path(tmp, "config", "out.csv"))
  writeLines(c("Name,Folder,File,From,Until",
               paste0("zip,", tmp, "/inbox,phase1-{YYYYMMDD}.zip,18:15,19:30")),
             file.path(tmp, "config", "in.csv"))
  writeLines(c("Name,Command,Needs,NotBefore,Until",
               "historical,Rscript historical.r {in:zip},zip,18:15,21:00"),
             file.path(tmp, "config", "jobs.csv"))
  s <- c(list(SFTP_HOST = "hub.example.invalid", SFTP_ACCOUNT = "acct",
              SFTP_KEY = "C:/k", TARGET_PREFIX = "99_"), P2_DEFAULTS)
  s$CONFIG_DIR <- file.path(tmp, "config")
  s$STATE_DIR <- file.path(tmp, "state")
  s$LOG_DIR <- file.path(tmp, "logs")
  T <- function(h, m) as.POSIXct(sprintf("2026-12-16 %02d:%02d:00", h, m))
  touch <- function(path, when) {
    writeLines("x", path)
    Sys.setFileTime(path, when)
  }
  # The hub: reads the batch file and copies the file to hub/<remote name>.
  calls <- list()
  fake_sftp <- function(exe, args, ...) {
    calls[[length(calls) + 1]] <<- args
    batch <- gsub("\"", "", args[2])
    m <- regmatches(readLines(batch), regexec('^put "(.*)" "(.*)"$',
                                              readLines(batch)))[[1]]
    file.copy(m[2], file.path(tmp, "hub", m[3]), overwrite = TRUE)
    character(0)
  }
  started <- character(0)
  fake_start <- function(s, name) started <<- c(started, name)
  mails <- character(0)
  fake_mail <- function(subject, body) mails <<- c(mails, subject)
  log <- p2_log_open(NULL, as.Date("2026-12-16"))
  tick <- function(when, act = TRUE) {
    p2_tick(s, when, log, run = fake_sftp, start = fake_start,
            mail = fake_mail, act = act)
  }

  cat("tick --self-test\n\nsending over SFTP\n")
  touch(file.path(tmp, "drop", "CrossCode.csv"), T(6, 10))
  tick(T(6, 15))
  check("not DelayMin old: not sent", length(calls), 0)
  tick(T(6, 20), act = FALSE)
  check("a dry run sends nothing", length(calls), 0)
  tick(T(6, 20))
  check("sent with the hub's prefix",
        file.exists(file.path(tmp, "hub", "99_CrossCode.csv")), TRUE)
  check("in batch mode, with the key, never a password",
        c("-o", "BatchMode=yes", "-i") %in% calls[[1]], c(TRUE, TRUE, TRUE))
  tick(T(6, 21))
  check("not sent twice", length(calls), 1)
  touch(file.path(tmp, "drop", "CrossCode.csv"), T(6, 25))
  tick(T(6, 40))
  check("rewritten in the window: sent again", length(calls), 2)
  tick(T(6, 50))
  check("sent: no LATE", mails, character(0))

  cat("\na zip from AB, then historical\n")
  tick(T(18, 30))
  check("no zip yet: no job", started, character(0))
  touch(file.path(tmp, "inbox", "phase1-20261216.zip"), T(18, 50))
  tick(T(18, 51))
  check("it arrives: the job that needs it starts", started, "historical")
  tick(T(18, 52))
  check("once", started, "historical")
  p2_add(p2_day_state(s$STATE_DIR, as.Date("2026-12-16")), "job",
         "historical", "ended", 1)
  tick(T(19, 0))
  check("a non-zero exit is mailed once",
        mails, "[Phase2] Nova JOB historical FAILED (exit 1)")
  tick(T(19, 1))
  check("once", length(mails), 1)

  cat("\nlate, then in after all\n")
  s2 <- s
  s2$STATE_DIR <- file.path(tmp, "state2")
  unlink(file.path(tmp, "inbox", "phase1-20261216.zip"))
  mails <- character(0)
  p2_tick(s2, T(19, 31), log, run = fake_sftp, start = fake_start,
          mail = fake_mail)
  check("no zip by Until: LATE in", "[Phase2] Nova LATE in zip" %in% mails, TRUE)
  touch(file.path(tmp, "inbox", "phase1-20261216.zip"), T(19, 40))
  p2_tick(s2, T(19, 41), log, run = fake_sftp, start = fake_start,
          mail = fake_mail)
  check("then NOW IN", "[Phase2] Nova NOW IN zip" %in% mails, TRUE)

  cat("\na failed send\n")
  s3 <- s
  s3$STATE_DIR <- file.path(tmp, "state3")
  bad <- function(exe, args, ...) structure("Permission denied (publickey).",
                                            status = 255L)
  rc <- p2_tick(s3, T(6, 40), log, run = bad, start = fake_start,
                mail = fake_mail)
  check("the tick says it failed", rc, 1L)
  check("and records why",
        p2_last(p2_day_state(s3$STATE_DIR, as.Date("2026-12-16")), "out", "cc",
                "send-failed"),
        "sftp exit 255: Permission denied (publickey).")

  cat("\nrunning a job\n")
  writeLines(c("Name,Command,Needs,NotBefore,Until",
               "historical,exit 3,zip,18:15,21:00"),
             file.path(tmp, "config", "jobs.csv"))
  rc <- p2_run_job(s, "historical", T(18, 52), log)
  check("its exit code is returned", rc, 3L)
  check("and recorded as ended",
        p2_last(p2_day_state(s$STATE_DIR, as.Date("2026-12-16")), "job",
                "historical", "ended"), "3")

  cat("\na file sent on change (*)\n")
  s4 <- s
  s4$STATE_DIR <- file.path(tmp, "state4")
  s4$CONFIG_DIR <- file.path(tmp, "config4")
  dir.create(s4$CONFIG_DIR)
  writeLines(c("Name,Folder,File,DelayMin,From,Until",
               paste0("cas,", tmp, "/drop,hk-hkex-cas.csv,5,*,*")),
             file.path(s4$CONFIG_DIR, "out.csv"))
  writeLines("Name,Folder,File,From,Until", file.path(s4$CONFIG_DIR, "in.csv"))
  writeLines("Name,Command,Needs,NotBefore,Until",
             file.path(s4$CONFIG_DIR, "jobs.csv"))
  touch(file.path(tmp, "drop", "hk-hkex-cas.csv"),
        as.POSIXct("2026-12-02 07:32:00"))
  n <- length(calls)
  mails <- character(0)
  tk4 <- function(when) p2_tick(s4, when, log, run = fake_sftp,
                                start = fake_start, mail = fake_mail)
  tk4(T(9, 0))
  check("two weeks old, never sent: sent", length(calls), n + 1)
  tk4(as.POSIXct("2026-12-17 09:00:00"))
  check("the next day, unchanged: not sent again", length(calls), n + 1)
  touch(file.path(tmp, "drop", "hk-hkex-cas.csv"),
        as.POSIXct("2026-12-17 10:36:00"))
  tk4(as.POSIXct("2026-12-17 10:38:00"))
  check("changed, not DelayMin old: wait", length(calls), n + 1)
  tk4(as.POSIXct("2026-12-17 10:41:00"))
  check("then sent", length(calls), n + 2)
  tk4(as.POSIXct("2026-12-17 23:59:00"))
  check("never a LATE mail", mails, character(0))

  cat("\nthe transfers log\n")
  tl <- read.csv(list.files(s$LOG_DIR, "^transfers-", full.names = TRUE)[1],
                 stringsAsFactors = FALSE)
  check("one line per send and arrival, with the file's time",
        c(sort(unique(tl$event)), "2026-12-16 06:10:00" %in% tl$modified),
        c("arrived", "sent", "TRUE"))
  check("and the minutes since", all(tl$minutes > 0), TRUE)

  cat("\nthe weekend\n")
  check("a Saturday does nothing",
        p2_tick(s, as.POSIXct("2026-12-19 18:51:00"), log, run = fake_sftp,
                start = fake_start, mail = fake_mail), 0L)
  t$done()
}

if (!interactive()) {
  a <- commandArgs(trailingOnly = TRUE)
  if (identical(a, "--self-test")) p2_tick_self_test()
  quit(save = "no", status = p2_main(a))
}
