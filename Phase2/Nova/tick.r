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
  p2_sftp_batch(s, sprintf('put "%s" "%s"', normalizePath(local, winslash = "/"),
                           p2_remote(s, name)), run)
}

# Runs one batch of sftp commands; "" when it worked, else why. `opts` adds
# -o options (--check adds StrictHostKeyChecking=accept-new, so the hub's
# key is saved the first time and checked after).
p2_sftp_batch <- function(s, lines, run = system2, opts = character(0)) {
  r <- p2_sftp_run(s, lines, run, opts)
  if (r$status == 0) return("")
  msg <- trimws(r$out[nzchar(trimws(r$out))])
  paste0("sftp exit ", r$status, if (length(msg)) paste0(": ",
                                                       paste(msg, collapse = " ")))
}

# One batch: list(status, out), out being sftp's lines (stdout and stderr).
p2_sftp_run <- function(s, lines, run = system2, opts = character(0)) {
  batch <- tempfile("phase2-sftp-", fileext = ".txt")
  on.exit(unlink(batch))
  writeLines(lines, batch)
  out <- tryCatch(suppressWarnings(run(
    s$SFTP_EXE, c("-b", shQuote(batch, type = "cmd"),
                  "-i", shQuote(s$SFTP_KEY, type = "cmd"),
                  "-P", s$SFTP_PORT, "-o", "BatchMode=yes",
                  if (length(opts)) as.vector(rbind("-o", opts)),
                  paste0(s$SFTP_ACCOUNT, "@", s$SFTP_HOST)),
    stdout = TRUE, stderr = TRUE)),
    error = function(e) structure(conditionMessage(e), status = -1L))
  status <- attr(out, "status")
  list(status = if (is.null(status)) 0L else as.integer(status),
       out = as.character(out))
}

p2_hub_path <- function(folder, name) {
  f <- gsub("^/+|/+$", "", folder)
  if (nzchar(f)) paste0(f, "/", name) else name
}

# The files of a folder on the hub, or one file (data.frame name, time).
# "-ls": a missing file is no error, just no line. Stops on a lost link.
p2_hub_ls <- function(s, path, run = system2, now = Sys.time()) {
  r <- p2_sftp_run(s, sprintf('-ls -ln "%s"', path), run)
  if (r$status != 0) {
    stop("sftp exit ", r$status, ": ",
         paste(trimws(r$out[nzchar(trimws(r$out))]), collapse = " "),
         call. = FALSE)
  }
  p2_ls_parse(r$out, now)
}

# An in row: is a new copy on the hub? Then download it to SaveTo (through
# <name>.part) and record it. TRUE when it arrived. The hub's time decides;
# if its listing gives none, the download is compared with the copy kept.
p2_fetch <- function(s, row, day, st, log, run = system2, act = TRUE,
                     now = Sys.time()) {
  name <- p2_fill(row$File, day)
  remote <- p2_hub_path(row$Folder, name)
  ls <- p2_hub_ls(s, remote, run, now)
  ls <- ls[ls$name == name, , drop = FALSE]
  if (!nrow(ls)) return(FALSE)
  t <- ls$time[1]
  if (!p2_in_arrived(row, day, t, p2_last(st, "in", row$Name, "arrived"))) {
    return(FALSE)
  }
  dest <- file.path(row$SaveTo, name)
  if (!act) {
    log$info(paste0("would fetch in ", row$Name, ": ", remote, " (",
                    p2_stamp(t), ")"))
    return(FALSE)
  }
  dir.create(row$SaveTo, recursive = TRUE, showWarnings = FALSE)
  part <- paste0(dest, ".part")
  why <- p2_sftp_batch(s, sprintf('get "%s" "%s"', remote,
                                  gsub("\\", "/", part, fixed = TRUE)), run)
  if (nzchar(why) || !file.exists(part)) {
    unlink(part)
    stop("fetch ", remote, ": ", why, call. = FALSE)
  }
  if (!isTRUE(file.rename(part, dest))) {
    unlink(part)
    stop("could not write ", dest, call. = FALSE)
  }
  p2_add(st, "in", row$Name, "arrived", p2_stamp(t))
  p2_transfer_log(s, "arrived", row$Name, name, t)
  log$ok(paste0("in ", row$Name, ": ", remote, " (", p2_stamp(t), ") -> ",
                dest))
  TRUE
}

# LOG_DIR/transfers-YYYYMMDD.csv: one line per file sent or arrived, the
# clock time it happened, the file's modified time (on Nova's disk, for a
# send or a file the hub delivered) and the minutes between the two.
p2_transfer_log <- function(s, event, name, file, modified, when = Sys.time()) {
  dir.create(s$LOG_DIR, recursive = TRUE, showWarnings = FALSE)
  p <- file.path(s$LOG_DIR, paste0("transfers-", format(when, "%Y%m%d"),
                                   ".csv"))
  new <- !file.exists(p)
  mins <- if (is.null(modified)) "" else
    sprintf("%.1f", as.numeric(difftime(when, modified, units = "mins")))
  cat(if (new) "time,event,name,file,modified,minutes\n",
      paste(format(when, "%Y-%m-%d %H:%M:%S"), event, name, file,
            if (is.null(modified)) "" else p2_stamp(modified), mins,
            sep = ","), "\n",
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
    path <- p2_hub_path(row$Folder, p2_fill(row$File, day))
    if (p2_in_check_due(row, day, now, st)) {
      tryCatch(p2_fetch(s, row, day, st, log, run, act, now),
               error = function(e) {
                 log$warn(paste0("in ", row$Name, ": ", conditionMessage(e)))
                 failed <<- TRUE
               })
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

# -- dispatch into the Nova instances -------------------------------------

# config/instances.csv: Group (pilot or prod), Instance, Folder (the
# instance's folder, which holds userconf\).
p2_instances <- function(s) {
  p <- file.path(s$CONFIG_DIR, "instances.csv")
  if (!file.exists(p)) stop(p, " does not exist", call. = FALSE)
  x <- p2_csv(p)
  if (!identical(names(x), c("Group", "Instance", "Folder"))) {
    stop("instances.csv: header is ", paste(names(x), collapse = ","),
         ", want Group,Instance,Folder", call. = FALSE)
  }
  bad <- setdiff(x$Group, c("pilot", "prod"))
  if (length(bad)) stop("instances.csv: Group '", bad[1],
                        "', want pilot or prod", call. = FALSE)
  x
}

p2_dispatch_on <- function(s, group) {
  isTRUE(as.logical(s[[if (group == "prod") "DISPATCH_PROD" else
                          "DISPATCH_PILOT"]]))
}

# Copies `file` into <Folder>\userconf\<sub> of every instance whose group
# is switched on (DISPATCH_PILOT, DISPATCH_PROD in settings.r), through a
# temporary name so an instance never reads half a file. 0, or 1 when a
# copy failed; a group switched off is skipped and says so.
p2_dispatch <- function(s, sub, file, log) {
  if (!file.exists(file)) {
    log$fail(paste(file, "does not exist"))
    return(1L)
  }
  inst <- p2_instances(s)
  for (g in c("pilot", "prod")) if (!p2_dispatch_on(s, g)) {
    log$info(paste0(g, ": not dispatched (DISPATCH_", toupper(g),
                    " is FALSE in settings.r)"))
  }
  rc <- 0L
  mt <- p2_mtime(file)
  for (i in seq_len(nrow(inst))) {
    if (!p2_dispatch_on(s, inst$Group[i])) next
    dir <- file.path(inst$Folder[i], "userconf", sub)
    if (!p2_is_dir(dir)) {
      log$warn(paste0(inst$Instance[i], ": ", dir, " not found"))
      rc <- 1L
      next
    }
    dest <- file.path(dir, basename(file))
    tmp <- paste0(dest, ".phase2tmp")
    ok <- isTRUE(file.copy(file, tmp, overwrite = TRUE)) &&
      isTRUE(file.rename(tmp, dest))
    if (!ok) {
      unlink(tmp)
      log$warn(paste0(inst$Instance[i], ": could not copy to ", dest))
      rc <- 1L
      next
    }
    p2_transfer_log(s, "dispatched", inst$Instance[i], basename(file), mt)
    log$ok(paste0(inst$Instance[i], ": ", basename(file), " -> ", dir))
  }
  rc
}

# -- ping: both directions at once ----------------------------------------

# Puts phase2-ping-nova-<now>.txt on the hub, for AB's --ping to see, and
# lists the pings AB sent (phase2-ping-ab-<when>.txt) in the hub folders
# in.csv fetches from: when each was sent, when it reached the hub, the
# minutes between.
p2_ping <- function(s, log, run = system2, now = Sys.time(), keep = 5) {
  name <- paste0("phase2-ping-nova-", format(now, "%Y%m%d-%H%M%S"), ".txt")
  local <- file.path(tempdir(), name)
  writeLines(paste("Phase2 ping from Nova, sent", format(now)), local)
  on.exit(unlink(local))
  rc <- 0L
  why <- p2_sftp_put(s, local, name, run)
  if (nzchar(why)) {
    log$fail(paste("Nova -> AB:", why))
    rc <- 1L
  } else {
    log$ok(paste0("Nova -> AB: sent ", p2_remote(s, name),
                  "; run --ping on AB to see it arrive"))
  }
  cfg <- p2_load(s$CONFIG_DIR)
  seen <- NULL
  for (d in unique(cfg[["in"]]$Folder)) {
    ls <- tryCatch(p2_hub_ls(s, if (nzchar(d)) d else ".", run, now),
                   error = function(e) {
                     log$fail(paste("AB -> Nova:", conditionMessage(e)))
                     NULL
                   })
    if (is.null(ls)) return(1L)
    # Anywhere in the name: a prefix added on the way shows as it is.
    pat <- "^.*phase2-ping-ab-([0-9]{8}-[0-9]{6})[.]txt$"
    ls <- ls[grepl(pat, ls$name), , drop = FALSE]
    if (!nrow(ls)) next
    sent <- as.POSIXct(sub(pat, "\\1", ls$name), format = "%Y%m%d-%H%M%S")
    seen <- rbind(seen, data.frame(name = ls$name, sent = sent,
                                   landed = ls$time, folder = d,
                                   stringsAsFactors = FALSE))
  }
  if (is.null(seen)) {
    log$warn("AB -> Nova: no ping from AB yet: run --ping on AB, then this again")
    return(rc)
  }
  seen <- seen[order(seen$sent), ]
  for (i in tail(seq_len(nrow(seen)), keep)) {
    log$ok(sprintf("AB -> Nova: %s: sent %s, on the hub %s (%s), %.1f min",
                   seen$name[i], format(seen$sent[i], "%Y-%m-%d %H:%M:%S"),
                   format(seen$landed[i], "%H:%M:%S"), seen$folder[i],
                   as.numeric(difftime(seen$landed[i], seen$sent[i],
                                       units = "mins"))))
  }
  rc
}

# OpenSSH refuses a private key others can read: --check leaves it readable
# by this account only (icacls), as Task Scheduler runs the tick as it.
p2_lock_key <- function(key, log) {
  out <- suppressWarnings(system2("icacls", c(shQuote(key, type = "cmd"),
    "/inheritance:r", "/grant:r", paste0(Sys.getenv("USERNAME"), ":R")),
    stdout = TRUE, stderr = TRUE))
  if (!is.null(attr(out, "status")) && attr(out, "status") != 0) {
    log$warn(paste("could not restrict the key to", Sys.getenv("USERNAME"),
                   ":", paste(out, collapse = " ")))
  } else {
    log$ok(paste("key readable by", Sys.getenv("USERNAME"), "only:", key))
  }
}

P2_PLACEHOLDERS <- c("changeme", "path/to", "path\\to")

# "file row" of every config row still holding an example value.
p2_placeholders <- function(dir) {
  found <- character(0)
  for (f in c("out.csv", "in.csv", "jobs.csv")) {
    p <- file.path(dir, f)
    if (!file.exists(p)) next
    ln <- readLines(p, warn = FALSE)[-1]
    hit <- vapply(tolower(ln), function(l) {
      any(vapply(P2_PLACEHOLDERS, function(x) grepl(x, l, fixed = TRUE),
                 logical(1)))
    }, logical(1))
    if (any(hit)) found <- c(found, paste(f, sub(",.*", "", ln[hit])))
  }
  found
}

p2_is_dir <- function(x) isTRUE(file.info(x)$isdir)

# What deploy.cmd runs: the lists load, no example value is left, the
# folders and the key exist, the hub takes the login (saving its key the
# first time). Warnings do not fail it; a list that does not load, a
# missing key or a refused login do.
p2_check <- function(s, log, run = system2) {
  cfg <- tryCatch(p2_load(s$CONFIG_DIR), error = function(e) {
    log$fail(paste("config:", conditionMessage(e)))
    NULL
  })
  if (is.null(cfg)) return(1L)
  log$ok(sprintf("config: %d out, %d in, %d jobs (%s)", nrow(cfg$out),
                 nrow(cfg[["in"]]), nrow(cfg$jobs), s$CONFIG_DIR))
  for (x in p2_placeholders(s$CONFIG_DIR)) {
    log$warn(paste0(x, ": still an example value (CHANGEME, path\\to)"))
  }
  for (i in seq_len(nrow(cfg$out))) if (!p2_is_dir(cfg$out$Folder[i])) {
    log$warn(paste0("out.csv ", cfg$out$Name[i], ": folder ",
                    cfg$out$Folder[i], " not found"))
  }
  for (i in seq_len(nrow(cfg[["in"]]))) if (!p2_is_dir(cfg[["in"]]$SaveTo[i])) {
    log$warn(paste0("in.csv ", cfg[["in"]]$Name[i], ": SaveTo ",
                    cfg[["in"]]$SaveTo[i], " not found (made at the first ",
                    "download)"))
  }
  if (!any(nzchar(s$EMAIL_TO))) {
    log$warn("EMAIL_TO is empty: alerts are only logged, never mailed")
  }
  if (!file.exists(s$SFTP_KEY)) {
    log$fail(paste("SFTP_KEY", s$SFTP_KEY, "does not exist"))
    return(1L)
  }
  if (grepl(normalizePath(p2_here(), winslash = "/"),
            normalizePath(s$SFTP_KEY, winslash = "/"), fixed = TRUE)) {
    log$warn(paste("the key is inside the Phase2 folder: keep it outside,",
                   "so a new copy of the folder never carries or loses it"))
  }
  p2_lock_key(s$SFTP_KEY, log)
  why <- p2_sftp_batch(s, "pwd", run, "StrictHostKeyChecking=accept-new")
  if (nzchar(why)) {
    log$fail(why)
    return(1L)
  }
  log$ok(paste0("logged in to the hub as ", s$SFTP_ACCOUNT))
  inst <- tryCatch(p2_instances(s), error = function(e) {
    log$warn(paste("dispatch:", conditionMessage(e)))
    NULL
  })
  if (!is.null(inst)) {
    for (g in c("pilot", "prod")) {
      n <- sum(inst$Group == g)
      log$info(sprintf("dispatch to %s (%d instances): %s", g, n,
                       if (p2_dispatch_on(s, g)) "ON" else
                         paste0("off (DISPATCH_", toupper(g), " = FALSE)")))
    }
    for (i in seq_len(nrow(inst))) {
      if (p2_dispatch_on(s, inst$Group[i]) &&
          !p2_is_dir(file.path(inst$Folder[i], "userconf"))) {
        log$warn(paste0(inst$Instance[i], ": ", inst$Folder[i],
                        "\\userconf not found"))
      }
    }
  }
  0L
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
    if ("--check" %in% args) return(p2_check(s, log))
    if ("--ping" %in% args) return(p2_ping(s, log))
    if ("--dispatch" %in% args) {
      i <- match("--dispatch", args)
      if (length(args) < i + 2) stop("--dispatch needs SUBFOLDER FILE",
                                     call. = FALSE)
      return(p2_dispatch(s, args[i + 1], args[i + 2], log))
    }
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
  for (d in c("drop", "inbox", "hub", "hub/fromab")) dir.create(file.path(tmp, d))
  writeLines(c("Name,Folder,File,DelayMin,From,Until",
               paste0("cc,", tmp, "/drop,CrossCode.csv,10,06:00,06:45")),
             file.path(tmp, "config", "out.csv"))
  writeLines(c("Name,Folder,File,From,Until,SaveTo",
               paste0("zip,fromab,phase1-{YYYYMMDD}.zip,18:15,19:30,", tmp,
                      "/inbox")),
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
  # The hub, as sftp answers a batch: put, get and -ls -ln on tmp/hub.
  calls <- list()
  fake_sftp <- function(exe, args, ...) {
    batch <- readLines(gsub("\"", "", args[2]))
    out <- character(0)
    for (b in batch) {
      m <- regmatches(b, regexec('^(put|get|-ls -ln) "([^"]*)"( "([^"]*)")?$',
                                 b))[[1]]
      m <- m[-4]                       # m[2] the command, m[3], m[4] its paths
      out <- c(out, paste("sftp>", b))
      if (m[2] == "put") {
        calls[[length(calls) + 1]] <<- args
        file.copy(m[3], file.path(tmp, "hub", m[4]), overwrite = TRUE)
      } else if (m[2] == "get") {
        src <- file.path(tmp, "hub", m[3])
        if (!file.exists(src)) {
          return(structure(c(out, paste0('File "/', m[3], '" not found.')),
                           status = 1L))
        }
        file.copy(src, m[4], overwrite = TRUE)
      } else {
        p <- file.path(tmp, "hub", m[3])
        f <- if (p2_is_dir(p)) list.files(p, full.names = TRUE) else
          if (file.exists(p)) p else character(0)
        if (!length(f)) out <- c(out, paste0("Can't ls: \"/", m[3],
                                             "\" not found"))
        for (x in f) {
          t <- file.info(x)$mtime
          out <- c(out, sprintf("-rw-r--r--    1 1001     1001 %10d %s %2d %s %s",
                                file.info(x)$size,
                                month.abb[as.integer(format(t, "%m"))],
                                as.integer(format(t, "%d")), format(t, "%H:%M"),
                                if (p2_is_dir(p)) paste0(m[3], "/", basename(x))
                                else m[3]))
        }
      }
    }
    out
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
  a <- calls[[1]]
  check("every -o has its option",
        all(grepl("=", a[which(a == "-o") + 1])), TRUE)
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
  touch(file.path(tmp, "hub", "fromab", "phase1-20261216.zip"), T(18, 50))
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
  unlink(file.path(tmp, "hub", "fromab", "phase1-20261216.zip"))
  mails <- character(0)
  p2_tick(s2, T(19, 31), log, run = fake_sftp, start = fake_start,
          mail = fake_mail)
  check("no zip by Until: LATE in", "[Phase2] Nova LATE in zip" %in% mails, TRUE)
  touch(file.path(tmp, "hub", "fromab", "phase1-20261216.zip"), T(19, 40))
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
  writeLines("Name,Folder,File,From,Until,SaveTo",
             file.path(s4$CONFIG_DIR, "in.csv"))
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

  cat("\n--check, as deploy.cmd runs it\n")
  s5 <- s
  s5$CONFIG_DIR <- file.path(tmp, "config5")
  dir.create(s5$CONFIG_DIR)
  writeLines(c("Name,Folder,File,DelayMin,From,Until",
               paste0("cc,", tmp, "/drop,CrossCode.csv,5,*,*")),
             file.path(s5$CONFIG_DIR, "out.csv"))
  writeLines(c("Name,Folder,File,From,Until,SaveTo",
               "zip,CHANGEME,phase1-{YYYYMMDD}.zip,18:15,19:30,C:/path/to/from_ab"),
             file.path(s5$CONFIG_DIR, "in.csv"))
  writeLines("Name,Command,Needs,NotBefore,Until",
             file.path(s5$CONFIG_DIR, "jobs.csv"))
  check("an example value is found", p2_placeholders(s5$CONFIG_DIR),
        "in.csv zip")
  s5$SFTP_KEY <- file.path(tmp, "key")
  check("no key: fails", p2_check(s5, log, run = fake_sftp), 1L)
  writeLines("k", s5$SFTP_KEY)
  seen <- NULL
  ok_sftp <- function(exe, args, ...) {
    seen <<- args
    character(0)
  }
  check("it warns, the login is fine: passes",
        p2_check(s5, log, run = ok_sftp), 0L)
  check("the first login saves the hub's key",
        "StrictHostKeyChecking=accept-new" %in% seen, TRUE)
  check("a refused login fails it", p2_check(s5, log, run = bad), 1L)
  writeLines("Name,Command", file.path(s5$CONFIG_DIR, "jobs.csv"))
  check("a list that does not load fails it",
        p2_check(s5, log, run = ok_sftp), 1L)

  cat("\ndispatch into the instances\n")
  s6 <- s
  s6$CONFIG_DIR <- file.path(tmp, "config6")
  dir.create(s6$CONFIG_DIR)
  for (n in c("HK50", "HK01")) {
    dir.create(file.path(tmp, "inst", n, "userconf", "LuldDir"),
               recursive = TRUE)
  }
  writeLines(c("Group,Instance,Folder",
               paste0("pilot,HK50,", tmp, "/inst/HK50"),
               paste0("prod,HK01,", tmp, "/inst/HK01")),
             file.path(s6$CONFIG_DIR, "instances.csv"))
  f <- file.path(tmp, "limitUpDown.csv")
  writeLines("v1", f)
  dest <- function(n) file.path(tmp, "inst", n, "userconf", "LuldDir",
                                "limitUpDown.csv")
  check("both flags FALSE (the default): nothing copied",
        c(p2_dispatch(s6, "LuldDir", f, log), file.exists(dest("HK50")),
          file.exists(dest("HK01"))), c(0L, 0L, 0L))
  s6$DISPATCH_PILOT <- TRUE
  p2_dispatch(s6, "LuldDir", f, log)
  check("pilot on: pilot only",
        c(file.exists(dest("HK50")), file.exists(dest("HK01"))), c(TRUE, FALSE))
  s6$DISPATCH_PROD <- TRUE
  writeLines("v2", f)
  check("both on: both, and an old copy replaced",
        c(p2_dispatch(s6, "LuldDir", f, log) == 0L, readLines(dest("HK50")),
          readLines(dest("HK01"))), c("TRUE", "v2", "v2"))
  check("no temporary file left",
        length(list.files(file.path(tmp, "inst"), "phase2tmp", recursive = TRUE)),
        0L)
  check("a missing userconf folder fails the job",
        p2_dispatch(s6, "TdDir", f, log), 1L)
  check("{here} is this folder, with backslashes",
        grepl("\\\\tick.cmd$", p2_fill_command("{here}\\tick.cmd", list())), TRUE)

  cat("\n--ping, both ways\n")
  s7 <- s
  s7$CONFIG_DIR <- file.path(tmp, "config7")
  dir.create(s7$CONFIG_DIR)
  dir.create(file.path(tmp, "hub", "inbox7"))
  writeLines("Name,Folder,File,DelayMin,From,Until",
             file.path(s7$CONFIG_DIR, "out.csv"))
  writeLines(c("Name,Folder,File,From,Until,SaveTo",
               paste0("luld_1,inbox7,limitUpDown.csv,07:31,07:56,", tmp, "/in7")),
             file.path(s7$CONFIG_DIR, "in.csv"))
  writeLines("Name,Command,Needs,NotBefore,Until",
             file.path(s7$CONFIG_DIR, "jobs.csv"))
  pf <- file.path(tmp, "hub", "inbox7", "77_phase2-ping-ab-20261218-090000.txt")
  writeLines("x", pf)
  Sys.setFileTime(pf, as.POSIXct("2026-12-18 09:02:00"))
  got <- character(0)
  log7 <- p2_log_open(NULL, as.Date("2026-12-18"))
  log7$ok <- function(m) got <<- c(got, m)
  rc <- p2_ping(s7, log7, run = fake_sftp, now = as.POSIXct("2026-12-18 09:05:00"))
  check("sends its own ping through the hub, prefixed",
        c(rc, file.exists(file.path(tmp, "hub",
                                    "99_phase2-ping-nova-20261218-090500.txt"))),
        c(0L, 1L))
  check("and reports AB's, with the minutes it took",
        any(grepl("phase2-ping-ab-20261218-090000.txt.*2.0 min", got)), TRUE)
  check("a prefix added on the way is shown, so it can go in File",
        any(grepl("77_phase2-ping-ab-", got)), TRUE)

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
