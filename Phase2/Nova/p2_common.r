# p2_common.r: what tick.r is built on. Settings, the log, the mail, the
# day's state file, the lock, the three lists and every rule of what is
# due. The rules are pure: the clock, the file's time and the state are
# passed in. See ../DESIGN.md.
#
#     Rscript p2_common.r --self-test
#
# R 3.2.2, base R only: no startsWith/endsWith (R 3.3).

# -- settings -------------------------------------------------------------

P2_REQUIRED <- c("SFTP_HOST", "SFTP_ACCOUNT", "SFTP_KEY", "TARGET_PREFIX")
P2_DEFAULTS <- list(
  SFTP_EXE = "sftp",
  SFTP_PORT = "22",
  SFTP_REMOTE_DIR = "",
  CONFIG_DIR = "",          # "": config/ beside the scripts
  STATE_DIR = "",           # "": state/ beside the scripts
  LOG_DIR = "",             # "": logs/ beside the scripts
  RSCRIPT = "",             # "": this R's Rscript
  # Copy the LULD and TD files into the Nova instances (config/instances.csv)?
  # FALSE until set: these are production folders.
  DISPATCH_PILOT = FALSE,
  DISPATCH_PROD = FALSE,
  SMTP_HOST = "", EMAIL_FROM = "", EMAIL_TO = "")

# The folder of the script Rscript is running.
p2_here <- function() {
  f <- grep("^--file=", commandArgs(FALSE), value = TRUE)
  if (!length(f)) return(getwd())
  dirname(normalizePath(sub("^--file=", "", f[1]), winslash = "/"))
}

# settings.r beside the scripts, sourced into its own environment. A name
# it sets that is not a setting stops the run (a typo fails loudly), so
# does a required one it leaves blank.
p2_settings <- function(path = file.path(p2_here(), "settings.r"),
                        required = P2_REQUIRED, here = p2_here()) {
  if (!file.exists(path)) stop(path, " does not exist; copy settings.r.example",
                               call. = FALSE)
  e <- new.env()
  sys.source(path, envir = e)
  s <- as.list(e)
  unknown <- setdiff(names(s), c(P2_REQUIRED, names(P2_DEFAULTS)))
  if (length(unknown)) stop(path, ": not a setting: ",
                            paste(sort(unknown), collapse = ", "), call. = FALSE)
  set <- function(k) !is.null(s[[k]]) && length(s[[k]]) > 0 &&
    any(nzchar(as.character(s[[k]])))
  missing <- required[!vapply(required, set, logical(1))]
  if (length(missing)) stop(path, ": missing setting(s) ",
                            paste(missing, collapse = ", "), call. = FALSE)
  for (k in names(P2_DEFAULTS)) if (!set(k)) s[[k]] <- P2_DEFAULTS[[k]]
  beside <- c(CONFIG_DIR = "config", STATE_DIR = "state", LOG_DIR = "logs")
  for (k in names(beside)) {
    if (!nzchar(s[[k]])) s[[k]] <- file.path(here, beside[[k]])
  }
  if (!nzchar(s$RSCRIPT)) s$RSCRIPT <- file.path(R.home("bin"), "Rscript")
  s
}

# -- log ------------------------------------------------------------------

# "HH:MM:SS  lvl  text" to the console and appended to
# LOG_DIR/phase2-YYYYMMDD.log, as Phase1's p1_log_open. A NULL or "" dir
# logs to the console only. `clock` gives the stamp (a test freezes it).
p2_log_open <- function(dir, date, clock = Sys.time) {
  path <- NULL
  if (!is.null(dir) && nzchar(dir)) {
    dir.create(dir, recursive = TRUE, showWarnings = FALSE)
    path <- file.path(dir, sprintf("phase2-%s.log", format(date, "%Y%m%d")))
    gap <- if (file.exists(path) && file.info(path)$size > 0) "\n" else ""
    cat(gap, "=== ", format(clock(), "%Y-%m-%d %H:%M:%S"), " ===\n",
        sep = "", file = path, append = TRUE)
  }
  lines <- character(0)
  emit <- function(level, text = "") {
    line <- sub("\\s+$", "", sprintf("%s  %s  %s", format(clock(), "%H:%M:%S"),
                                     level, text))
    lines <<- c(lines, line)
    cat(line, "\n", sep = "", file = if (level == "XX") stderr() else "")
    if (!is.null(path)) cat(line, "\n", sep = "", file = path, append = TRUE)
  }
  list(info = function(t = "") emit("..", t), ok = function(t) emit("ok", t),
       warn = function(t) emit("!!", t), fail = function(t) emit("XX", t),
       lines = function() lines, path = path)
}

# -- mail (Phase1's mail_report.r, without the attachment) ----------------

P2_PS_QUOTES <- c("'", intToUtf8(0x2018), intToUtf8(0x2019),
                  intToUtf8(0x201a), intToUtf8(0x201b))

p2_ps_quote <- function(x) {
  x <- enc2utf8(as.character(x))
  for (q in P2_PS_QUOTES) x <- gsub(q, paste0(q, q), x, fixed = TRUE)
  paste0("'", x, "'")
}

p2_one_line <- function(x) gsub("[\r\n]+", " ", as.character(x))

p2_write_utf8 <- function(path, lines, bom = FALSE) {
  con <- file(path, "wb")
  on.exit(close(con))
  if (bom) writeBin(as.raw(c(0xef, 0xbb, 0xbf)), con)
  writeLines(enc2utf8(lines), con, sep = "\r\n", useBytes = TRUE)
}

p2_ps_script <- function(host, from, to, subject, body_file) {
  q <- function(x) p2_ps_quote(p2_one_line(x))
  c("$ErrorActionPreference = 'Stop'",
    "try {",
    paste0("  $body = [System.IO.File]::ReadAllText(", q(body_file),
           ", [System.Text.Encoding]::UTF8)"),
    paste0("  Send-MailMessage -SmtpServer ", q(host), " -From ", q(from),
           " -To @(", paste(q(to), collapse = ", "), ")",
           " -Subject ", q(subject), " -Body $body",
           " -Encoding ([System.Text.Encoding]::UTF8)"),
    "} catch {",
    "  [Console]::Error.WriteLine($_.Exception.Message)",
    "  exit 1",
    "}",
    "exit 0")
}

# Sends through Windows PowerShell's Send-MailMessage (R 3.2.2 has no
# SMTP). Never stops the run: one log line either way. run is system2, or
# a fake in the self-test.
p2_mail <- function(s, subject, body, log, run = system2) {
  to <- trimws(as.character(s$EMAIL_TO))
  to <- to[!is.na(to) & nzchar(to)]
  if (!nzchar(s$SMTP_HOST) || !nzchar(s$EMAIL_FROM) || !length(to)) {
    log$info(paste0("no mail: SMTP_HOST / EMAIL_FROM / EMAIL_TO not set (",
                    subject, ")"))
    return(invisible(FALSE))
  }
  d <- tempfile("phase2-mail-")
  dir.create(d)
  on.exit(unlink(d, recursive = TRUE))
  body_file <- file.path(d, "body.txt")
  ps1 <- file.path(d, "send.ps1")
  why <- tryCatch({
    p2_write_utf8(body_file, body)
    p2_write_utf8(ps1, p2_ps_script(s$SMTP_HOST, s$EMAIL_FROM, to, subject,
                                    normalizePath(body_file, winslash = "\\")),
                  bom = TRUE)
    out <- suppressWarnings(run("powershell",
                                c("-NoProfile", "-NonInteractive",
                                  "-InputFormat", "None",
                                  "-ExecutionPolicy", "Bypass", "-File",
                                  shQuote(normalizePath(ps1, winslash = "\\"),
                                          type = "cmd")),
                                stdout = TRUE, stderr = TRUE))
    status <- attr(out, "status")
    if (!is.null(status) && status != 0) {
      paste(c(trimws(out[nzchar(trimws(out))]), paste("exit", status)),
            collapse = " ")
    } else ""
  }, error = function(e) conditionMessage(e))
  if (nzchar(why)) log$warn(paste0("mail not sent: ", why))
  else log$ok(paste0("mail sent: ", subject))
  invisible(!nzchar(why))
}

# -- the day's state ------------------------------------------------------

P2_FIELDS <- c("time", "kind", "name", "event", "detail")

# An environment: $rows (a data frame), $path (NULL: memory only), $clock.
p2_state <- function(path = NULL, clock = Sys.time) {
  st <- new.env()
  st$path <- path
  st$clock <- clock
  st$rows <- data.frame(time = character(0), kind = character(0),
                        name = character(0), event = character(0),
                        detail = character(0), stringsAsFactors = FALSE)
  if (!is.null(path) && file.exists(path) && file.info(path)$size > 0) {
    st$rows <- read.csv(path, stringsAsFactors = FALSE, colClasses = "character",
                        na.strings = character(0))
  }
  st
}

p2_day_state <- function(state_dir, day, clock = Sys.time) {
  p2_state(file.path(state_dir, sprintf("%s.csv", format(day, "%Y%m%d"))), clock)
}

p2_csv_cell <- function(x) {
  x <- as.character(x)
  ifelse(grepl("[\",\r\n]", x), paste0("\"", gsub("\"", "\"\"", x), "\""), x)
}

p2_add <- function(st, kind, name, event, detail = "") {
  row <- data.frame(time = format(st$clock(), "%H:%M:%S"), kind = kind,
                    name = name, event = event, detail = as.character(detail),
                    stringsAsFactors = FALSE)
  st$rows <- rbind(st$rows, row)
  if (!is.null(st$path)) {
    dir.create(dirname(st$path), recursive = TRUE, showWarnings = FALSE)
    new <- !file.exists(st$path) || file.info(st$path)$size == 0
    con <- file(st$path, "ab")
    on.exit(close(con))
    out <- c(if (new) paste(P2_FIELDS, collapse = ","),
             paste(p2_csv_cell(unlist(row[1, ])), collapse = ","))
    writeLines(out, con, sep = "\r\n", useBytes = TRUE)
  }
  invisible(st)
}

p2_has <- function(st, kind, name, event, detail = NULL) {
  r <- st$rows
  hit <- r$kind == kind & r$name == name & r$event == event
  if (!is.null(detail)) hit <- hit & r$detail == as.character(detail)
  any(hit)
}

p2_last <- function(st, kind, name, event) {
  r <- st$rows
  d <- r$detail[r$kind == kind & r$name == name & r$event == event]
  if (length(d)) d[length(d)] else NULL
}

# -- the lock -------------------------------------------------------------

# A file with the owner's pid and start time; one older than stale_min
# minutes is taken as left behind by a crash. TRUE when taken.
p2_lock <- function(path, clock = Sys.time, stale_min = 30) {
  dir.create(dirname(path), recursive = TRUE, showWarnings = FALSE)
  if (file.exists(path)) {
    since <- tryCatch(as.POSIXct(strsplit(readLines(path, warn = FALSE)[1],
                                          ",")[[1]][2],
                                 format = "%Y-%m-%d %H:%M:%S"),
                      error = function(e) NA)
    if (!is.na(since) &&
        difftime(clock(), since, units = "mins") < stale_min) return(FALSE)
  }
  writeLines(paste0(Sys.getpid(), ",", format(clock(), "%Y-%m-%d %H:%M:%S")),
             path)
  TRUE
}

p2_unlock <- function(path) invisible(suppressWarnings(file.remove(path)))

# -- the three lists ------------------------------------------------------

P2_HEADERS <- list(
  out = c("Name", "Folder", "File", "DelayMin", "From", "Until"),
  "in" = c("Name", "Folder", "File", "From", "Until", "SaveTo"),
  jobs = c("Name", "Command", "Needs", "NotBefore", "Until"))

p2_csv <- function(path) {
  x <- read.csv(path, stringsAsFactors = FALSE, colClasses = "character",
                na.strings = character(0), check.names = FALSE,
                encoding = "UTF-8", strip.white = TRUE)
  names(x)[1] <- sub("^\ufeff", "", names(x)[1])
  names(x) <- trimws(names(x))
  x[apply(x, 1, function(r) any(nzchar(r))), , drop = FALSE]
}

p2_hhmm_ok <- function(x) grepl("^([01][0-9]|2[0-3]):[0-5][0-9]$", x)

# Reads and checks out.csv, in.csv and jobs.csv; stops naming the file, the
# row and the problem.
p2_load <- function(dir) {
  read <- function(kind, file) {
    path <- file.path(dir, file)
    if (!file.exists(path)) stop(path, " does not exist", call. = FALSE)
    x <- p2_csv(path)
    if (!identical(names(x), P2_HEADERS[[kind]])) {
      stop(file, ": header is ", paste(names(x), collapse = ","), ", want ",
           paste(P2_HEADERS[[kind]], collapse = ","), call. = FALSE)
    }
    if (any(!nzchar(x$Name))) stop(file, ": a row has no Name", call. = FALSE)
    dup <- unique(x$Name[duplicated(x$Name)])
    if (length(dup)) stop(file, ": Name used twice: ",
                          paste(sort(dup), collapse = ", "), call. = FALSE)
    star <- if (kind == "out") x$From == "*" & x$Until == "*" else FALSE
    for (col in intersect(c("From", "Until", "NotBefore"), names(x))) {
      bad <- which(!p2_hhmm_ok(x[[col]]) & !star)
      if (length(bad)) stop(file, " ", x$Name[bad[1]], ": '", x[[col]][bad[1]],
                            "' is not a time HH:MM", call. = FALSE)
    }
    x
  }
  outs <- read("out", "out.csv")
  bad <- which(!grepl("^[0-9]+$", outs$DelayMin))
  if (length(bad)) stop("out.csv ", outs$Name[bad[1]], ": DelayMin '",
                        outs$DelayMin[bad[1]],
                        "' is not a whole number of minutes", call. = FALSE)
  ins <- read("in", "in.csv")
  jobs <- read("jobs", "jobs.csv")
  for (i in seq_len(nrow(jobs))) {
    unknown <- setdiff(p2_needs(jobs$Needs[i]), ins$Name)
    if (length(unknown)) stop("jobs.csv ", jobs$Name[i], ": Needs ",
                              paste(unknown, collapse = ", "),
                              ", not a Name of in.csv", call. = FALSE)
  }
  list(out = outs, "in" = ins, jobs = jobs)
}

p2_needs <- function(x) {
  n <- trimws(strsplit(x, "|", fixed = TRUE)[[1]])
  n[nzchar(n)]
}

# -- names, days, times ---------------------------------------------------

p2_fill <- function(pattern, day) gsub("{YYYYMMDD}", format(day, "%Y%m%d"),
                                       pattern, fixed = TRUE)

p2_at <- function(day, hhmm) as.POSIXct(paste(format(day, "%Y-%m-%d"), hhmm),
                                        format = "%Y-%m-%d %H:%M")

# Saturday and Sunday are not.
p2_workday <- function(day) !(as.POSIXlt(day)$wday %in% c(0, 6))

p2_stamp <- function(t) format(t, "%Y-%m-%d %H:%M:%S")

# A file's modified time to the second, or NULL when it is not there.
p2_mtime <- function(path) {
  if (!file.exists(path)) return(NULL)
  as.POSIXct(trunc(file.info(path)$mtime, "secs"))
}

# -- the rules (one row of a list, as a one-row data frame or list) --------

# The stamp to send now, or NULL: now in the window, the file modified in
# the window, DelayMin old, that version not sent yet.
# From and Until both "*": a file that changes now and then (a dictionary
# updated monthly, say). Sent whenever it changes, DelayMin after, never
# late. `last` is the stamp last sent (p2_last_sent), kept across days.
p2_on_change <- function(row) identical(row$From, "*")

p2_last_sent_path <- function(s, row) {
  file.path(s$STATE_DIR, "sent", paste0(row$Name, ".txt"))
}

p2_last_sent <- function(s, row) {
  p <- p2_last_sent_path(s, row)
  if (file.exists(p)) readLines(p, warn = FALSE)[1] else ""
}

p2_out_due <- function(row, day, now, mtime, st, last = "") {
  if (is.null(mtime)) return(NULL)
  if (p2_on_change(row)) {
    if (difftime(now, mtime, units = "mins") < as.numeric(row$DelayMin)) {
      return(NULL)
    }
    s <- p2_stamp(mtime)
    return(if (identical(s, last)) NULL else s)
  }
  lo <- p2_at(day, row$From)
  hi <- p2_at(day, row$Until)
  if (!(now >= lo && now <= hi && mtime >= lo && mtime <= hi)) return(NULL)
  if (difftime(now, mtime, units = "mins") < as.numeric(row$DelayMin)) {
    return(NULL)
  }
  s <- p2_stamp(mtime)
  if (p2_has(st, "out", row$Name, "sent", s)) NULL else s
}

p2_out_late <- function(row, day, now, st) {
  !p2_on_change(row) && now > p2_at(day, row$Until) && !p2_has(st, "out", row$Name, "sent") &&
    !p2_has(st, "out", row$Name, "alert", "late")
}

# Looked for from From until it has arrived, after Until too, so a late
# file is still seen.
p2_in_check_due <- function(row, day, now, st) {
  now >= p2_at(day, row$From) && !p2_has(st, "in", row$Name, "arrived")
}

# A file AB sent is on the hub; it is new when the hub's time for it is
# at or after From (the hub gives the minute only) and is not the copy already fetched.
p2_in_arrived <- function(row, day, mtime, last = "") {
  !is.null(mtime) && mtime >= p2_at(day, row$From) &&
    !identical(p2_stamp(mtime), last)
}

# The files of one `ls -ln` from sftp (which formats the time itself, in
# this machine's clock, to the minute): a data.frame name, time. A time
# with no year is this year's, or last year's when that would be ahead.
P2_LS_LINE <- paste0("^[-l]\\S{9}\\S*\\s+\\S+\\s+\\S+\\s+\\S+\\s+\\d+\\s+",
                     "([A-Z][a-z]{2})\\s+(\\d{1,2})\\s+(\\d{1,2}:\\d{2}|\\d{4})\\s+(.+)$")

p2_ls_parse <- function(lines, now = Sys.time()) {
  lines <- sub("\r$", "", lines)
  m <- regmatches(lines, regexec(P2_LS_LINE, lines))
  m <- m[vapply(m, length, integer(1)) == 5]
  out <- data.frame(name = character(0), stringsAsFactors = FALSE)
  out$time <- as.POSIXct(character(0))
  for (x in m) {
    mon <- match(x[2], month.abb)
    if (is.na(mon)) next
    if (grepl(":", x[4])) {
      t <- as.POSIXct(sprintf("%s-%02d-%02d %s:00", format(now, "%Y"), mon,
                              as.integer(x[3]), x[4]))
      if (!is.na(t) && t > now + 86400) {
        t <- as.POSIXct(sprintf("%d-%02d-%02d %s:00",
                                as.integer(format(now, "%Y")) - 1L, mon,
                                as.integer(x[3]), x[4]))
      }
    } else {
      t <- as.POSIXct(sprintf("%s-%02d-%02d 00:00:00", x[4], mon,
                              as.integer(x[3])))
    }
    if (is.na(t)) next
    out <- rbind(out, data.frame(name = basename(x[5]), time = t,
                                 stringsAsFactors = FALSE))
  }
  out
}

p2_in_late <- function(row, day, now, st) {
  now > p2_at(day, row$Until) && !p2_has(st, "in", row$Name, "arrived") &&
    !p2_has(st, "in", row$Name, "alert", "late")
}

p2_now_in <- function(row, st) {
  p2_has(st, "in", row$Name, "alert", "late") &&
    p2_has(st, "in", row$Name, "arrived") &&
    !p2_has(st, "in", row$Name, "alert", "now-in")
}

p2_job_due <- function(job, day, now, st) {
  needs <- p2_needs(job$Needs)
  !p2_has(st, "job", job$Name, "started") &&
    now >= p2_at(day, job$NotBefore) && now <= p2_at(day, job$Until) &&
    all(vapply(needs, function(n) p2_has(st, "in", n, "arrived"), logical(1)))
}

# "not-started", "failed", or NULL.
p2_job_alert <- function(job, day, now, st) {
  if (!p2_has(st, "job", job$Name, "started") &&
      now > p2_at(day, job$Until) &&
      !p2_has(st, "job", job$Name, "alert", "not-started")) return("not-started")
  code <- p2_last(st, "job", job$Name, "ended")
  if (!is.null(code) && code != "0" &&
      !p2_has(st, "job", job$Name, "alert", "failed")) return("failed")
  NULL
}

# {in:NAME} replaced with that in row's file; an unknown name stops.
# {here} is this folder (for "{here}\tick.cmd"); {in:NAME} that in row's file.
p2_fill_command <- function(command, paths) {
  command <- gsub("{here}", gsub("/", "\\", p2_here(), fixed = TRUE),
                  command, fixed = TRUE)
  m <- gregexpr("\\{in:[^}]+\\}", command)[[1]]
  if (m[1] == -1) return(command)
  keys <- regmatches(command, list(m))[[1]]
  for (k in unique(keys)) {
    name <- sub("^\\{in:(.*)\\}$", "\\1", k)
    if (is.null(paths[[name]])) stop(k, ": no in row named ", name,
                                     call. = FALSE)
    command <- gsub(k, paths[[name]], command, fixed = TRUE)
  }
  command
}

# Each in row's file, with backslashes: the jobs run in cmd, where `copy`
# takes a "/x" in a path for a switch.
p2_in_paths <- function(ins, day) {
  p <- list()
  for (i in seq_len(nrow(ins))) {
    p[[ins$Name[i]]] <- gsub("/", "\\", file.path(ins$SaveTo[i],
                                                 p2_fill(ins$File[i], day)),
                             fixed = TRUE)
  }
  p
}

# -- the self-test harness (Phase1's) -------------------------------------

p2_checker <- function() {
  state <- new.env()
  state$ok <- TRUE
  check <- function(name, got, want) {
    g <- tryCatch(got, error = function(e) {
      structure(conditionMessage(e), class = "p2_error")
    })
    good <- !inherits(g, "p2_error") &&
      isTRUE(all.equal(g, want, check.attributes = FALSE))
    state$ok <- state$ok && good
    cat(sprintf("  %s  %s", if (good) "ok  " else "FAIL", name))
    if (!good) cat(sprintf("   got %s, want %s",
                           paste(deparse(unclass(g)), collapse = ""),
                           paste(deparse(want), collapse = "")))
    cat("\n")
    invisible(good)
  }
  done <- function() {
    cat("\n", if (state$ok) "all checks passed" else "SOME CHECKS FAILED",
        "\n", sep = "")
    quit(save = "no", status = if (state$ok) 0 else 1)
  }
  list(check = check, done = done)
}

p2_error_of <- function(expr) tryCatch({
  force(expr)
  "no error"
}, error = function(e) conditionMessage(e))

p2_common_self_test <- function() {
  t <- p2_checker()
  check <- t$check
  day <- as.Date("2026-12-16")
  T <- function(h, m, s = 0) as.POSIXct(sprintf("2026-12-16 %02d:%02d:%02d",
                                                h, m, s))
  tmp <- tempfile("p2-")
  dir.create(tmp)
  on.exit(unlink(tmp, recursive = TRUE))

  cat("p2_common --self-test\n\nsettings\n")
  sp <- file.path(tmp, "settings.r")
  writeLines(c('SFTP_HOST <- "hub.example.invalid"', 'SFTP_ACCOUNT <- "acct"',
               'SFTP_KEY <- "C:/k"', 'TARGET_PREFIX <- "1_"'), sp)
  s <- p2_settings(sp, here = tmp)
  check("a set name is taken", s$SFTP_HOST, "hub.example.invalid")
  check("an unset one takes its default", s$SFTP_PORT, "22")
  check("the state folder defaults beside the scripts", s$STATE_DIR,
        file.path(tmp, "state"))
  writeLines(c(readLines(sp), 'SFTP_PROT <- "22"'), sp)
  check("a typo is an error that names it",
        grepl("not a setting: SFTP_PROT", p2_error_of(p2_settings(sp, here = tmp))),
        TRUE)

  cat("\nthe day's state\n")
  st <- p2_day_state(tmp, day, function() T(18, 41, 2))
  p2_add(st, "out", "zip", "sent", "2026-12-16 18:40:11")
  again <- p2_day_state(tmp, day)
  check("a second reader sees the event",
        p2_has(again, "out", "zip", "sent", "2026-12-16 18:40:11"), TRUE)
  check("has() without a detail matches any", p2_has(again, "out", "zip", "sent"),
        TRUE)
  p2_add(again, "job", "j", "ended", 3)
  p2_add(again, "job", "j", "ended", 0)
  check("last() is the latest", p2_last(again, "job", "j", "ended"), "0")
  check("one header then a line per event",
        length(readLines(file.path(tmp, "20261216.csv"))), 4)
  p2_add(again, "out", "x", "send-failed", "a, \"quoted\" error")
  check("a detail with a comma and quotes reads back",
        p2_last(p2_day_state(tmp, day), "out", "x", "send-failed"),
        "a, \"quoted\" error")

  cat("\nthe lock\n")
  lk <- file.path(tmp, "tick.lock")
  check("the first tick takes it", p2_lock(lk, function() T(18, 0)), TRUE)
  check("a second does not", p2_lock(lk, function() T(18, 5)), FALSE)
  check("after 30 minutes it is stale", p2_lock(lk, function() T(18, 31)), TRUE)
  p2_unlock(lk)
  check("unlock removes it", file.exists(lk), FALSE)

  cat("\nthe lists\n")
  cd <- file.path(tmp, "config")
  dir.create(cd)
  writeLines(c("Name,Folder,File,DelayMin,From,Until",
               "cc,C:/x,CrossCode.csv,10,06:00,06:45"), file.path(cd, "out.csv"))
  writeLines(c("Name,Folder,File,From,Until,SaveTo",
               "zip,fromab,phase1-{YYYYMMDD}.zip,18:15,19:30,C:/in"),
             file.path(cd, "in.csv"))
  writeLines(c("Name,Command,Needs,NotBefore,Until",
               "historical,Rscript historical.r {in:zip},zip,18:15,21:00"),
             file.path(cd, "jobs.csv"))
  cfg <- p2_load(cd)
  check("one row of each", c(nrow(cfg$out), nrow(cfg[["in"]]), nrow(cfg$jobs)),
        c(1, 1, 1))
  writeLines(c("Name,Command,Needs,NotBefore,Until",
               "historical,x,nope,18:15,21:00"), file.path(cd, "jobs.csv"))
  check("a Need that is not an in row is refused", p2_error_of(p2_load(cd)),
        "jobs.csv historical: Needs nope, not a Name of in.csv")
  writeLines(c("Name,Command,Needs,NotBefore,Until",
               "historical,x,zip,6:15,21:00"), file.path(cd, "jobs.csv"))
  check("a time that is not HH:MM is refused", p2_error_of(p2_load(cd)),
        "jobs.csv historical: '6:15' is not a time HH:MM")

  cat("\nnames and days\n")
  check("{YYYYMMDD} is the day", p2_fill("phase1-{YYYYMMDD}.zip", day),
        "phase1-20261216.zip")
  check("a Saturday is not a workday", p2_workday(as.Date("2026-12-19")), FALSE)
  check("a Wednesday is", p2_workday(day), TRUE)

  cat("\nout\n")
  row <- list(Name = "cc", DelayMin = "10", From = "06:00", Until = "06:45")
  st <- p2_state()
  check("not there: nothing", p2_out_due(row, day, T(6, 30), NULL, st), NULL)
  check("younger than DelayMin: wait",
        p2_out_due(row, day, T(6, 15), T(6, 10), st), NULL)
  check("DelayMin old: send, with its stamp",
        p2_out_due(row, day, T(6, 20), T(6, 10), st), "2026-12-16 06:10:00")
  check("modified before the window: not today's",
        p2_out_due(row, day, T(6, 20), T(5, 0), st), NULL)
  p2_add(st, "out", "cc", "sent", "2026-12-16 06:10:00")
  check("that version sent: nothing",
        p2_out_due(row, day, T(6, 30), T(6, 10), st), NULL)
  check("rewritten: sent again",
        p2_out_due(row, day, T(6, 30), T(6, 15), st), "2026-12-16 06:15:00")
  check("sent: never late", p2_out_late(row, day, T(7, 0), st), FALSE)
  st2 <- p2_state()
  check("not sent by Until: late", p2_out_late(row, day, T(6, 46), st2), TRUE)
  p2_add(st2, "out", "cc", "alert", "late")
  check("late is said once", p2_out_late(row, day, T(6, 47), st2), FALSE)

  cat("\nout on change (*)\n")
  crow <- list(Name = "cas", DelayMin = "5", From = "*", Until = "*")
  old <- as.POSIXct("2026-12-02 07:32:00")
  check("never sent: sent, however old",
        p2_out_due(crow, day, T(0, 1), old, p2_state(), ""),
        "2026-12-02 07:32:00")
  check("that version sent (another day): nothing",
        p2_out_due(crow, day, T(9, 0), old, p2_state(), "2026-12-02 07:32:00"),
        NULL)
  check("changed, DelayMin old: sent",
        p2_out_due(crow, day, T(9, 0), T(8, 50), p2_state(),
                   "2026-12-02 07:32:00"), "2026-12-16 08:50:00")
  check("changed, younger than DelayMin: wait",
        p2_out_due(crow, day, T(8, 52), T(8, 50), p2_state(), "x"), NULL)
  check("never late", p2_out_late(crow, day, T(23, 59), p2_state()), FALSE)

  cat("\nin\n")
  irow <- list(Name = "luld_1", From = "07:35", Until = "07:50")
  st <- p2_state()
  check("before From: not looked for", p2_in_check_due(irow, day, T(7, 0), st),
        FALSE)
  check("after Until: still looked for", p2_in_check_due(irow, day, T(9, 0), st),
        TRUE)
  check("on the hub from before From: not arrived",
        p2_in_arrived(irow, day, T(7, 20)), FALSE)
  check("after From: arrived", p2_in_arrived(irow, day, T(7, 40)), TRUE)
  check("in From's own minute: arrived (the hub gives minutes)",
        p2_in_arrived(irow, day, p2_at(day, irow$From)), TRUE)
  check("the copy already fetched: not again",
        p2_in_arrived(irow, day, T(7, 40), "2026-12-16 07:40:00"), FALSE)

  cat("\nreading sftp's ls -ln\n")
  ls <- p2_ls_parse(c('sftp> -ls -ln "fromab"',
    "-rw-r--r--    1 1001     1001         79 Dec 16 07:40 fromab/limitUpDown.csv",
    "-rw-r--r--    1 1001     1001        512 Oct 14  2025 fromab/old.zip",
    "drwxr-xr-x    2 1001     1001       4096 Dec 16 07:00 fromab/sub",
    "-rw-******    ? 0        0               8 Dec 16 07:41 fromab/odd.csv\r",
    "Can't ls: \"/x\" not found"), now = T(8, 0))
  check("files only, with their names",
        ls$name, c("limitUpDown.csv", "old.zip", "odd.csv"))
  check("a recent one: this year, to the minute",
        format(ls$time, "%Y-%m-%d %H:%M"),
        c("2026-12-16 07:40", "2025-10-14 00:00", "2026-12-16 07:41"))
  check("not in by Until: late", p2_in_late(irow, day, T(7, 51), st), TRUE)
  p2_add(st, "in", "luld_1", "alert", "late")
  p2_add(st, "in", "luld_1", "arrived", "2026-12-16 07:58:00")
  check("then in: now-in", p2_now_in(irow, st), TRUE)

  cat("\njobs\n")
  job <- list(Name = "historical", Needs = "zip", NotBefore = "18:15",
              Until = "21:00", Command = "x")
  st <- p2_state()
  check("input missing: wait", p2_job_due(job, day, T(18, 30), st), FALSE)
  p2_add(st, "in", "zip", "arrived", "x")
  check("input in, in the window: start", p2_job_due(job, day, T(18, 30), st),
        TRUE)
  p2_add(st, "job", "historical", "started")
  check("started: not again", p2_job_due(job, day, T(18, 31), st), FALSE)
  p2_add(st, "job", "historical", "ended", 1)
  check("a non-zero exit: failed", p2_job_alert(job, day, T(18, 40), st),
        "failed")
  p2_add(st, "job", "historical", "alert", "failed")
  check("said once", p2_job_alert(job, day, T(18, 41), st), NULL)
  check("never started by Until: not-started",
        p2_job_alert(job, day, T(21, 1), p2_state()), "not-started")
  check("{in:zip} is replaced",
        p2_fill_command("Rscript h.r {in:zip}", list(zip = "C:/in/z.zip")),
        "Rscript h.r C:/in/z.zip")
  check("an in row's path is a Windows path, for cmd's copy",
        p2_in_paths(data.frame(Name = "zip", SaveTo = "C:/in",
                               File = "phase1-{YYYYMMDD}.zip",
                               stringsAsFactors = FALSE), day)$zip,
        "C:\\in\\phase1-20261216.zip")
  check("an unknown name is refused",
        p2_error_of(p2_fill_command("x {in:nope}", list())),
        "{in:nope}: no in row named nope")

  cat("\nmail\n")
  log <- p2_log_open(NULL, day)
  ms <- list(SMTP_HOST = "smtp.example.invalid", EMAIL_FROM = "a@x.invalid",
             EMAIL_TO = c("b@x.invalid"))
  seen <- NULL
  fake <- function(cmd, args, ...) {
    seen <<- readLines(gsub("\"", "", args[length(args)]), warn = FALSE)
    character(0)
  }
  p2_mail(ms, "[Phase2] Nova LATE in zip", "body", log, run = fake)
  check("the subject reaches Send-MailMessage",
        any(grepl("-Subject '[Phase2] Nova LATE in zip'", seen, fixed = TRUE)),
        TRUE)
  check("no mail settings: no mail, one .. line",
        p2_mail(list(SMTP_HOST = "", EMAIL_FROM = "", EMAIL_TO = ""), "s", "b",
                log), FALSE)
  t$done()
}

if (!interactive() && identical(commandArgs(trailingOnly = TRUE), "--self-test") &&
    grepl("p2_common\\.r$", sub("^--file=", "",
                                grep("^--file=", commandArgs(FALSE),
                                     value = TRUE)[1]))) {
  p2_common_self_test()
}
