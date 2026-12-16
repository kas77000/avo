#!/usr/bin/env python3
"""qatt and equity_master out of kdb.  This is the ONLY module that touches
kdb, and the only things it fetches are trade prints and the cross-references
needed to name them.

WHY KDB AND NOT B-PIPE.  This job replaces a HistoricalTickDataRequest.  Our
B-PIPE entitlement is real-time only - `LimitUpDown/other/bpipe_history.py`
is the probe that established it - so the prints have to come from the plant's
own store, which is qatt.

WHAT qatt IS.  One row per print, carrying the quote that stood at the time;
there are no quote-only rows, so `price>0, size>0` is the whole test for "this
row is a trade".  That is liquidity_profile.q's finding and this file relies
on it rather than re-deriving it.

THREE UNCERTAINTIES, ALL REPORTED RATHER THAN ASSUMED.

  TIME_FIELD  qatt has five time columns and the sample CSV is stamped in
              EXCHANGE local time.  qatt`time is the PLANT's clock - HKT -
              so it is two hours out for Australia and one for Tokyo.  Which
              column carries the exchange's own stamp is not settled here:
              run qatt_time_probe.py, read the answer, then set TIME_FIELD.
              It is `time`, the plant's own clock (HKT), by decision on
              2026-09-30: every print carries it, and the files are shifted
              from kdb's clock (KDB_TIMEZONE) to each market's own
              downstream, so one known clock is what is wanted.

  the sym     equity_master is asked, never guessed.  A crosscode row's
              `7203 JT` is matched on sym_bpipe (`7203.JT`), then on
              sym_mbpipe (`7203 JT EQUITY`) for whatever the first pass
              missed, and the authoritative `sym` (`7203.JP`) is read back.
              The run tallies which pass answered.

  the date    .z.D-1 lands on a Sunday every Monday and on every holiday, so
              a requested date is rolled back to the most recent partition
              that actually exists, and both are reported.

ONE ROUND TRIP PER DATE PER CHUNK, never one per symbol.  A universe is tens
of thousands of names; a per-symbol query would still be running at the open.

CONDENSED IN q.  A tick read groups by sym, the second of the time, price,
cond and ex and sums size - one line where the file would have written the
same line many times over but for its size.  See ticks_q: it needs all six
columns, and without one of them it falls back to the plain select.

HDB FOR EVERY FINISHED DAY, RDB FOR TODAY.  A partition appears when the day
is done, so today is not in the HDB and no dated query will ever find it.
The two are DIFFERENT SERVERS - QATT_SERVER and QATT_RDB_SERVER - and the
RDB has no date column, so the pair is ticks_q (dated) and live_ticks_q
(not).  Today is asked for only when --today says so; see historical_ticks.py
for why a partial session is not written by accident.

pykx is imported inside connect(), so every other module - and --self-test -
runs on a machine with no kdb and no q licence.

    python qattsource.py --self-test
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation

#  qatt's `time`, the plant's clock (HKT) - see the module docstring.  The
#  probe (qatt_time_probe.py) lays the other time columns beside it.
TIME_FIELD = "time"

#  Every time column qatt carries, for the probe to lay side by side.
TIME_FIELDS = ("time", "tradeTime", "srcTime", "lineTime", "activityTime")

#  What the output CSV needs, beyond the time.
TICK_FIELDS = ("price", "size", "cond", "ex")

#  What equity_master owes us: the qatt key, the primary code that names the
#  file, the composite, and the MIC the filter runs on.
MASTER_FIELDS = ("sym", "EQY_PRIM_EXCH_SHRT", "COMPOSITE_EXCH_CODE",
                 "ID_MIC_PRIM_EXCH")

#  .Q.pv IS THE PARTITION LIST.  `exec distinct date from qatt` raised 'nyi
#  on 2026-09-08: `distinct` is not one of the aggregations kdb can
#  map-reduce across partitions, so the query is refused however it is
#  spelled.  .Q.pv is the list itself - already distinct, already sorted -
#  and it costs nothing, because no partition has to be opened to read it.
#
#  It is DATABASE-WIDE, not per table.  A date the HDB holds for some other
#  partitioned table but not for qatt is planned, comes back empty, and
#  lands in the miss cache like any other empty day.  That is the same
#  handling an ordinary non-trading day gets.
#
#  BOTH ARE EXPRESSIONS, NOT LAMBDAS, and they are the only queries here
#  sent with no arguments.  conn("{...}") EVALUATES the string, and a lambda
#  literal evaluates to the unapplied function - q never runs it, and there
#  is nothing to apply it to.  This file carried "{exec distinct date from
#  qatt}" and got the characters of the function's own text back, every one
#  of which _as_date discards, so partitions() returned [] and the run said
#  "qatt holds no partitions at all" with no error anywhere.
PARTITIONS_Q = ".Q.pv"
#  For a par.txt database, where .Q.pv is the deduplicated view and .Q.PV
#  the raw one.  Also cheap; also a variable, not a scan.
PARTITIONS_ALT_Q = ".Q.PV"

#  TWO WAYS TO ASK FOR THE PARTITION, because the type of equity_master's
#  `date` column is NOT established and a LimitUpDown run on 2026-09-04 died
#  on 'type asking the first way.  See ../LimitUpDown/v2/kdbclose.py.
#
#    client   the bound is a python date, converted by pykx on the way out
#    server   the bound is computed IN q from .z.D, so no date crosses the
#             wire at all - only an integer, which cannot be mis-converted
MAXDATE_CLIENT_Q = "{[d] exec max date from equity_master where date<=d}"
MAXDATE_SERVER_Q = ("{[n] exec max date from equity_master "
                    "where date<=.z.D-n}")
#  equity_master keeps only its last few days: a past day (--date) has no
#  date on or before it.  Then the oldest date after it, the closest there
#  is, asked the same two ways.
MINDATE_CLIENT_Q = "{[d] exec min date from equity_master where date>d}"
MINDATE_SERVER_Q = ("{[n] exec min date from equity_master "
                    "where date>.z.D-n}")

#  NO `$ CAST ON THE SYM LIST.  This module used to carry one, with a comment
#  claiming it made a symbol vector out of a list of strings.  It does not:
#  pykx already sends symbols, and `$ applied to a symbol is a type error.
#  LimitUpDown paid for that live on 2026-09-04 against this same server -
#  see the ledger in ../LimitUpDown/v2/kdbclose.py - and TradingData's
#  ../TradingData/equitymaster.py carries the same plain form.  The syms go
#  in as they arrive.
MASTER_BPIPE_Q = (
    "{[d;s] select sym_bpipe," + ",".join(MASTER_FIELDS) +
    " from equity_master where date=d, sym_bpipe in s}")

MASTER_MBPIPE_Q = (
    "{[d;s] select sym_mbpipe," + ",".join(MASTER_FIELDS) +
    " from equity_master where date=d, sym_mbpipe in s}")

#  The third pass, and the one China needs.  A Shanghai line is `600000 C1`
#  in the crosscode, so sym_bpipe would be `600000.C1` - but equity_master
#  and qatt both key it on the COMPOSITE, `600000.CH`.  Matching the `sym`
#  column directly with a ticker-plus-composite candidate finds it where the
#  first two passes cannot.
MASTER_SYM_Q = (
    "{[d;s] select " + ",".join(MASTER_FIELDS) +
    " from equity_master where date=d, sym in s}")


#  The column list, asked once per run.  On a partitioned table this reads
#  the schema, not the data, so it costs nothing.
COLUMNS_Q = "cols qatt"


def columns(conn) -> list:
    """Every column qatt has, as named on this server."""
    return [text(c) for c in _iter(_atom(conn(COLUMNS_Q)))]


def select_columns(have, time_field: str = None) -> list:
    """The columns the files need, in query order, from what qatt HAS.

    NAMING THEM IS WHAT KEEPS THE ANSWER SMALL.  qatt carries the quote that
    stood at every print, so `select from qatt` brings back many columns
    for every row where the file uses six - and on 2026-09-22 200 names of
    one Asian day in every column was enough for the server to drop the
    connection.  Named from `cols qatt`, so a column the server lacks is
    left out and reported, never a q error.  sym and the time are the two
    without which there is no file, and those are refused by name."""
    field = time_field or TIME_FIELD
    missing = [c for c in ("sym", field) if c not in have]
    if missing:
        raise ValueError(
            f"qatt has no {', '.join(missing)} column; it has "
            f"{', '.join(have)}.  Set TIME_FIELD in qattsource.py.")
    return ["sym", field] + [c for c in TICK_FIELDS if c in have]


def condensed(cols, time_field: str = None) -> bool:
    """Whether a read with these columns is CONDENSED - see ticks_q.

    Only when every column the grouping and the sum need is in the list:
    sym, the time, price, cond and ex to group by, size to sum.  Anything
    less is not one line per second/price/cond/ex, so it is not condensed
    at all rather than condensed on a guess."""
    field = time_field or TIME_FIELD
    return bool(cols) and all(c in cols for c in ("sym", field) + TICK_FIELDS)


def condense_note(cols, time_field: str = None) -> str:
    """Why a read with these columns is NOT condensed, or "" when it is -
    for the caller's log, next to the columns asked for."""
    if condensed(cols, time_field):
        return ""
    if not cols:
        return "no column list: every column of every print, uncondensed"
    missing = [c for c in ("sym", time_field or TIME_FIELD) + TICK_FIELDS
               if c not in cols]
    return (f"qatt has no {', '.join(missing)}, so every print is read as it "
            f"is: summing size by second, price, cond and ex needs all of "
            f"them, and the missing ones are not guessed")


def time_unit(cols, time_field: str = None) -> str:
    """What a bare integer in the time column counts: "s" for a condensed
    read, whose time is a q `second`; "ms" for any other, a q `time`.  Only
    a raw pykx answer hands integers back - see to_time."""
    return "s" if condensed(cols, time_field) else "ms"


def _condensed_q(args: str, where: str, field: str) -> str:
    #  0! UNKEYS THE ANSWER.  A `by` answer is a keyed table, and a keyed
    #  table is what broke pykx in Phase0 - see TradingData/equitymaster.py
    #  and LimitUpDown/kdbclose.py.  Unkeyed, it is a plain table with the
    #  same names as the uncondensed read, so shape() takes it unchanged.
    #  "i"$ SENDS THE SECOND AS A PLAIN INT.  pykx's conversion of a q
    #  `second` column killed python with a native access violation on a
    #  live day (2026-09-30, markets of 2,000+ syms); an int column needs
    #  no temporal conversion at all.  The null second is 0Ni.
    return ("{" + args + " 0!select size:sum size by sym, " + field + ":" +
            '"i"$' + field + ".second, price, cond, ex from qatt where " +
            where + "}")


def ticks_q(time_field: str = None, cols=None) -> str:
    """The tick query, CONDENSED in q: one line per sym, second of the time
    field, price, cond and ex, with size summed.

        {[d;s] 0!select size:sum size by sym,
               time:"i"$time.second, price, cond, ex from qatt
               where date=d, sym in s}

    WHY IN q.  The file carries the time to the second, so every print in
    one second at one price, with one condition on one venue, writes the
    same line but for its size.  Summing them on the server is the same
    day in far fewer rows - less to send, less to shape, less to write.
    The time comes back as a q `second`; to_time and _second_column read it
    as the same seconds of day the uncondensed read gave.

    ROW ORDER IS THE `by`'s: sym, then second, then price, cond, ex.  Each
    sym's lines stay together, and within a sym they run in time - but two
    lines in the same second run by price, not by which printed first.

    `cols` names the columns - see select_columns, and pass it for every
    real read.  The read is condensed only when `cols` holds sym, the time,
    price, size, cond and ex - see condensed().  Without one of those it
    falls back to the plain select of whatever `cols` names, uncondensed,
    and condense_note() says why for the log.  Without `cols` at all every
    column comes back, uncondensed, which is kept only for the trace and
    the probe, where the point is to SEE the schema.

    NO price>0/size>0.  A select that names a column qatt does not have is
    a hard q error, which is the worst way to discover a schema, so every
    column named comes from `cols qatt`; the row shaping below picks by
    name and reports what is missing instead of dying on it.

    time_field is the column the time is read from, TIME_FIELD by default;
    it reaches the query only when the read is condensed.  The date and the
    sym are the whole question."""
    field = time_field or TIME_FIELD
    if condensed(cols, field):
        return _condensed_q("[d;s]", "date=d, sym in s", field)
    return "{[d;s] select " + _col_list(cols) + "from qatt where date=d, sym in s}"


def _col_list(cols) -> str:
    return ",".join(cols) + " " if cols else ""


def live_ticks_q(time_field: str = None, cols=None) -> str:
    """The same prints, from the RDB, for today - condensed the same way,
    and falling back the same way, as ticks_q.

    TODAY IS NOT IN THE HDB.  qatt is partitioned by date and a partition
    appears when the day is done, so the only way to see today is the RDB -
    a DIFFERENT SERVER, QATT_RDB_SERVER, not a different query against the
    same one.

    It carries no date column at all, which is why this is a separate query
    rather than ticks_q with the predicate dropped: there is nothing to
    constrain and nothing to pass.  The RDB holds today and only today, so
    the table itself is the filter.  LimitUpDown/v1/kdbsource.py asks qatt
    the same undated way for the same reason."""
    field = time_field or TIME_FIELD
    if condensed(cols, field):
        return _condensed_q("[s]", "sym in s", field)
    return "{[s] select " + _col_list(cols) + "from qatt where sym in s}"


#  What marks the fast close query, for a fake connection to recognise.
LAST_MARK = "price:max price by sym, cond"


def last_q(time_field: str = None, dated: bool = True,
           cut: bool = False) -> str:
    """THE CLOSES WITHOUT THE TICKS: per sym and cond, the highest price
    in that cond's latest second - one short row each, instead of a day of
    prints.

        {[d;s] select from (0!select price:max price by sym, cond,
               time:"i"$time.second from qatt where date=d,
               sym in s)
               where time=(max;time) fby ([]sym;cond)}

    WHY max price AND NOT last price.  closes.resolve on the condensed
    ticks takes the LAST condensed line - the `by` sorts a second's lines
    by price, so of two prices in the last second it is the higher.  The
    same rule here keeps the two paths giving the same close.  The inner
    select is ticks_q's grouping (cond included); the `fby` runs on its
    small answer, not on the partitioned table.  `max` skips a null second,
    so a null-time group survives only when its cond has no timed print -
    as last_trade treats a null time.  `dated` False is the RDB's form.

    `cut` adds a last argument, c, seconds of day in kdb's clock, and
    keeps only the seconds at or before it - the last trade before a
    market's LastTradeBefore.  q sorts a null below every second, so a
    null-time print passes the cut; closes.last_trade ignores it unless
    the sym has no timed print at all, as without a cut.  c goes over the
    wire as a long, which q compares with a second by its count."""
    f = time_field or TIME_FIELD
    args, where = (("[d;s", "date=d, sym in s") if dated
                   else ("[s", "sym in s"))
    if cut:
        args, where = args + ";c", where + ", " + f + ".second<=c"
    args += "]"
    return ("{" + args + " select from (0!select " + LAST_MARK + ", " + f +
            ':"i"$' + f + ".second from qatt where " + where + ") where " +
            f + "=(max;" + f + ") fby ([]sym;cond)}")


def fetch_last_raw(conn, date, syms, cut=None):
    """EXTRACT the fast close rows; `date` None asks the RDB, and `cut`
    (seconds of day, kdb's clock) the last ones at or before it."""
    if not syms:
        return []
    q = last_q(None, dated=date is not None, cut=cut is not None)
    args = ([] if date is None else [date]) + [list(syms)]
    return conn(q, *(args + ([int(cut)] if cut is not None else [])))


def shape_last(result, time_field: str = None) -> dict:
    """TRANSFORM last_q's answer into what closes.resolve takes:
    {sym: [(seconds of day | None, price, "", cond, "")]}, each sym's rows
    in the condensed ticks' order - a null second first, then by second,
    price, cond - with price and cond formatted as shape() formats them, so
    closes.pick matches the same codes and the same last line wins."""
    from decimal import Decimal as _D
    from ticksfile import _num, condition
    field = time_field or TIME_FIELD
    c = _py_columns(result, ("sym", "price", "cond", field))
    seconds = _seconds_list(c[field], "s")
    out = {}
    for sym, secs, price, cond in zip(c["sym"], seconds, c["price"],
                                      c["cond"]):
        out.setdefault(text(sym), []).append(
            (secs, _num(to_decimal(price)), "", condition(text(cond)), ""))
    for rows in out.values():
        rows.sort(key=lambda r: (r[0] is not None, r[0] or 0,
                                 _D(r[1]) if r[1] else _D(0), r[3]))
    return out


def probe_q() -> str:
    """Every time column at once, for one name on one day."""
    return ("{[d;s] select " + ",".join(TIME_FIELDS) + "," +
            ",".join(TICK_FIELDS) +
            " from qatt where date=d, sym=s, price>0, size>0}")


#  NARROWING AN EMPTY ANSWER.  ticks_q has three predicates and a silent
#  empty result says nothing about which one emptied it.  These ask the same
#  question with one predicate removed at a time, and `select[n]` caps the
#  read so a diagnostic on a tick table stays cheap.
ANY_ON_DATE_Q = "{[d] count select[1] sym from qatt where date=d}"
SAMPLE_SYMS_Q = "{[d] select[5] sym from qatt where date=d}"
#  One whole row, for its COLUMN NAMES.  TIME_FIELD and TICK_FIELDS are
#  placeholders this module has never confirmed, and now that the query names
#  no column a wrong guess is a silent None rather than a q error.  This is
#  what turns the guess into a fact.
SAMPLE_ROW_Q = "{[d] select[1] from qatt where date=d}"
ANY_SYM_Q = "{[d;s] count select[1] sym from qatt where date=d, sym in s}"


def q_type_of(value) -> str:
    """What pykx turns this into, and what q calls it.

    THIS IS THE WHOLE QUESTION behind a silently empty answer.  `where
    date=d` against a partition column compares two types, and if a python
    date arrives as a timestamp the comparison is simply false for every
    row - no error, no rows.  Printing it beats reasoning about it.  Ported
    from ../TradingData/equitymaster.py, which was written for the 'type
    version of the same question."""
    try:
        import pykx
    except ImportError:
        return f"{type(value).__name__} (pykx not installed, cannot convert)"
    try:
        converted = pykx.toq(value)
    except Exception as e:                                  # noqa: BLE001
        return (f"{type(value).__name__} -> will not convert: "
                f"{type(e).__name__}: {e}")
    kind = getattr(converted, "t", "?")
    inside = ""
    #  A bare "List (q type 0)" hid the sym bug in the sibling: the
    #  container was right and its CONTENTS were the wrong type.
    if kind == 0:
        first = None
        for get in (lambda c: c[0], lambda c: list(c)[0],
                    lambda c: c.py()[0]):
            try:
                first = get(converted)
                break
            except Exception:                               # noqa: BLE001
                continue
        inside = (" of ?" if first is None else
                  f" of {type(first).__name__} "
                  f"(q type {getattr(first, 't', '?')})")
    return (f"{type(value).__name__} -> {type(converted).__name__} "
            f"(q type {kind}){inside}")


def sample_columns(conn, date) -> list:
    """Every column name qatt actually has on that date, in order."""
    rows = _rows(conn(SAMPLE_ROW_Q, date))
    return list(rows[0].keys()) if rows else []


def diagnose(conn, date, syms) -> list:
    """Why the answer was empty, as (label, finding) pairs.

    ONE PREDICATE AT A TIME.  ticks_q asks for date AND sym AND price>0 AND
    size>0; an empty result could be any of them.  Removing them one at a
    time says which, and a sample of the syms qatt actually holds on that
    date says what shape it wants when the answer is the sym.

    Every query here is capped with select[n], so this is safe to run
    against a tick table."""
    out = [("date sent as", q_type_of(date)),
           ("syms sent as", q_type_of(list(syms)))]

    def ask(label, query, *args):
        try:
            return _atom(conn(query, *args))
        except Exception as e:                              # noqa: BLE001
            out.append((label, f"the query RAISED: {e}"))
            return None

    on_date = ask("rows on that date", ANY_ON_DATE_Q, date)
    if on_date is None:
        return out
    if not on_date:
        out.append(("rows on that date", "NONE - qatt has nothing at all "
                    "for this date, so the date predicate is what is "
                    "empty, not the syms"))
        return out
    out.append(("rows on that date", "yes, so the date matches"))

    try:
        sample = [text(r.get("sym")) for r in _rows(conn(SAMPLE_SYMS_Q, date))]
    except Exception as e:                                  # noqa: BLE001
        sample = []
        out.append(("syms qatt holds there", f"the query RAISED: {e}"))
    if sample:
        out.append(("syms qatt holds there", ", ".join(sample[:5])))

    matched = ask("those syms on that date", ANY_SYM_Q, date, list(syms))
    if matched is not None:
        out.append(("those syms on that date",
                    "yes - the sym matches, so the emptiness is downstream "
                    "of the query" if matched else
                    "NONE - the sym predicate is what is empty.  Compare "
                    "the shape asked for with the sample above"))
    return out


def connect(host: str, port: int):
    try:
        import pykx
    except ImportError:
        raise SystemExit(
            "pykx is not installed.  pip install pykx\n"
            "Every other mode of this script runs without it; only a live "
            "run needs a kdb connection.")
    return pykx.SyncQConnection(host=host, port=int(port))


# =============================================================================
# NORMALISING WHAT kdb HANDS BACK  - pure, and the part worth testing
# =============================================================================

def _atom(value):
    """pykx atoms carry a .py(); numpy scalars and plain python do not."""
    try:
        return value.py()
    except AttributeError:
        return value


def text(value) -> str:
    """A symbol, a char vector or a python string -> a string.

    kdb's null symbol is the empty one, so a null and a blank are the same
    thing here and both come back as ""."""
    value = _atom(value)
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        try:
            return value.decode().strip()
        except UnicodeDecodeError:
            return ""
    return str(value).strip()


def to_decimal(value):
    """Anything that will not become a finite number is not a price.

    Unlike LimitUpDown's reader this one does NOT require a positive: the
    caller has already filtered on price>0 in q, and a size or a price that
    arrives as 0 here means the filter did not run, which is worth seeing
    rather than silently dropping."""
    value = _atom(value)
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (bytes, bytearray)):
            value = value.decode()
        d = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError, UnicodeDecodeError):
        return None
    return d if d.is_finite() else None


def to_time(value, int_unit: str = "ms"):
    """kdb's `t` or `v` -> datetime.time.

    A q `time` (t) comes back as a datetime.time on some builds, a timedelta
    on others, and a bare count of milliseconds on a raw connection.  All
    three mean the same thing - milliseconds since midnight - so all three
    are accepted and anything else is None.

    A q `second` (v) - what a condensed read's time is, see ticks_q - comes
    back as a pykx SecondAtom, a datetime.timedelta from its .py(), a pandas
    Timedelta from .pd(), or on a raw connection a bare count of SECONDS.
    The first three are durations and read as any other.  A bare integer
    cannot say which it counts, so `int_unit` says: "ms" (the default, a q
    time) or "s" (a q second - see time_unit).  A pykx atom that knows its
    own q type overrides it: -18 is a second, -19 a time."""
    qtype = getattr(value, "t", None)
    if qtype in (-18, -19) and not isinstance(value, bool):
        int_unit = "s" if qtype == -18 else "ms"
    value = _atom(value)
    if value is None or isinstance(value, bool):
        return None
    #  NaT - kdb's null time or timestamp, through pandas - is a datetime
    #  subclass whose .time() RAISES, so one null print took down a whole
    #  run.  It is the only value not equal to itself that gets here.
    if value != value:
        return None
    if isinstance(value, dt.time):
        return value
    if isinstance(value, dt.datetime):
        return value.time()
    if isinstance(value, dt.timedelta):
        ms = int(value.total_seconds() * 1000)
    elif getattr(getattr(value, "dtype", None), "kind", "") in ("m", "M"):
        #  A bare numpy timedelta64 (a kdb time or second out of a column)
        #  or datetime64 (a timestamp).  numpy 2 will not int() a
        #  timedelta64, and the TypeError made every line's time blank, so
        #  it is divided out in milliseconds here, truncated as a timedelta
        #  is above.  A datetime64 keeps its time of day.  NaT is null.
        import numpy as np
        try:
            if np.isnat(value):
                return None
            if value.dtype.kind == "M":
                value = value - value.astype("datetime64[D]")
            ms = int(value / np.timedelta64(1, "ms"))
        except (TypeError, ValueError, OverflowError):
            return None
    else:
        try:
            ms = int(value) * (1000 if int_unit == "s" else 1)
        except (TypeError, ValueError):
            return None
    #  kdb's null time is 0Ni, and its null second 0Nv, both of which arrive
    #  as a very large negative.
    if ms < 0 or ms >= 86_400_000:
        return None
    s, ms = divmod(ms, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return dt.time(h, m, s, ms * 1000)


def clock(value, shift: int = 0, int_unit: str = "ms") -> str:
    """A time as the CSV writes it: zero padded, to the second.

    Excel renders 09:31:33 and 9:31:33 identically, and the padded form is
    the one that sorts as text, so it is the one written.

    `shift` moves the reading into another zone - see marketcfg.shift_seconds
    - and wraps at midnight, because the file carries a clock and not an
    instant.  `int_unit` is to_time's: what a bare integer counts."""
    t = to_time(value, int_unit)
    if t is None:
        return ""
    return hms((t.hour * 3600 + t.minute * 60 + t.second + shift) % 86_400)


def hms(secs: int) -> str:
    return f"{secs // 3600:02d}:{secs // 60 % 60:02d}:{secs % 60:02d}"


def clock_maker(shift: int = 0):
    """secs-of-day (or None) -> the cell, remembering each distinct one.

    One name's day has thousands of prints and at most 86,400 distinct
    seconds, and the shift is the name's own - so the formatting is done
    per name, after shape() has reduced the column to seconds."""
    return _memo(lambda s: "" if s is None else hms((s + shift) % 86_400))


# =============================================================================
# THE READS
# =============================================================================

def partitions(conn) -> list:
    """Every date qatt actually holds, oldest first.

    This is what caps a backfill.  A name listed three weeks ago cannot have
    sixty days behind it, and the difference between "no history" and "no
    partition" is the difference between a coverage problem and a request
    for a day that was never stored."""
    errors, answered = [], False
    for query in (PARTITIONS_Q, PARTITIONS_ALT_Q):
        try:
            got = _atom(conn(query))
        except Exception as e:                              # noqa: BLE001
            errors.append(f"{query}: {str(e).splitlines()[0]}")
            continue
        answered = True
        dates = sorted({d for d in (_as_date(x) for x in _iter(got))
                        if d is not None})
        if dates:
            return dates

    #  AN EMPTY ANSWER IS NOT AN ERROR.  A server that answered and holds no
    #  partitions is a fact the caller reports in its own words; only a
    #  server that refused both ways is a problem this module can explain.
    if answered:
        return []

    NL = chr(10)
    raise SystemExit(NL.join(
        ["qatt: could not list the partitions.  Neither way of asking "
         "was answered."]
        + ["    " + e for e in errors]
        + ["  .Q.pv is the partition list of a partitioned HDB, and it is "
           "read without",
           "  opening a partition.  `exec distinct date from qatt` is NOT "
           "the way to ask:",
           "  distinct is not an aggregation kdb can map-reduce across "
           "partitions, so it",
           "  raises 'nyi however it is spelled.",
           "  If .Q.pv itself is missing, QATT_SERVER is most likely not "
           "the HDB - the RDB",
           "  holds today only and has no partitions at all."]))


def _iter(value):
    """A q vector, a python list, or a lone atom - all iterable the same."""
    if isinstance(value, (str, bytes, bytearray)):
        return [value]
    try:
        return list(value)
    except TypeError:
        return [value]


def _as_date(value):
    value = _atom(value)
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return None


def resolve_master_date(conn, requested, days_back=1, log=None):
    """The most recent equity_master date on or before the one asked for;
    if it has none (it keeps only its last few days, so a past day has
    none), its oldest date after it.  The caller sees which by comparing.

    BOTH WAYS OF ASKING ARE TRIED.  Sending the bound as a python date is
    the obvious way and it is the way that died on 'type in LimitUpDown on
    2026-09-04; computing the bound in q from .z.D sends an integer, which
    cannot be mis-converted.  If both fail, `date` is not a date column and
    no client-side change will help - which is what the error says."""
    say = log or (lambda line: None)
    errors = []
    attempts = ((f"client date {requested}", MAXDATE_CLIENT_Q, requested),
                (f"server .z.D-{days_back}", MAXDATE_SERVER_Q,
                 int(days_back)),
                (f"client date after {requested}", MINDATE_CLIENT_Q,
                 requested),
                (f"server date after .z.D-{days_back}", MINDATE_SERVER_Q,
                 int(days_back)))
    for how, query, arg in attempts:
        try:
            got = _as_date(conn(query, arg))
        except Exception as e:
            errors.append(f"{how}: {str(e).splitlines()[0]}")
            continue
        if got is None:
            errors.append(f"{how}: no date")
            say(f"      {how}: null - no date")
            continue
        say(f"      {how}: got {got}")
        return got

    NL = chr(10)
    raise SystemExit(NL.join(
        [f"equity_master has no usable date, before or after {requested}."]
        + ["    " + e for e in errors]
        + ["  EVERY way of asking failed, so this is most likely the SCHEMA",
           "  rather than the client: `date` may not be a q date column at",
           "  all.  Run",
           "      python ../LimitUpDown/other/em_probe.py "
           "--server HOST:PORT --meta",
           "  and check what type `date` actually is."]))


def _py(result):
    """A pykx answer as python objects, by .py() - a full copy, so nothing
    read afterwards points into the q result's memory.  NEVER .pd(): a
    pandas frame of a pykx table shares its memory, and reading or freeing
    it crashed python with a native access violation on live days
    (2026-09-30, markets of 2,000+ syms, in _second_column and then in
    shape itself).  A list, tuple or dict is already python."""
    if result is None or isinstance(result, (list, tuple, dict)):
        return result
    try:
        return result.py()
    except AttributeError:
        return list(result)


def _rows(result):
    """A pykx table -> a list of dicts, whatever the build hands back: .py()
    gives a dict of column lists on some pykx builds, a list of row dicts on
    others."""
    got = _py(result)
    if got is None:
        return []
    if isinstance(got, dict):
        keys = list(got)
        n = len(got[keys[0]]) if keys else 0
        return [{k: got[k][i] for k in keys} for i in range(n)]
    return list(got)


def _py_columns(result, names) -> dict:
    """A pykx table -> {column: list of python values} for each name, None
    where the answer lacks it - from .py(), in either of its shapes."""
    got = _py(result)
    if got is None:
        return {c: [] for c in names}
    if isinstance(got, dict):
        n = len(next(iter(got.values()))) if got else 0
        return {c: list(got[c]) if c in got else [None] * n for c in names}
    rows = list(got)
    return {c: [r.get(c) for r in rows] for c in names}


def fetch_master(conn, date, candidates: dict) -> dict:
    """Resolve crosscode codes to qatt syms, in three passes.

    `candidates` is {bloomberg code: (dotted, full, composite)}:

        dotted      `600000.C1`      matched on sym_bpipe
        full        `600000 C1 EQUITY`   matched on sym_mbpipe
        composite   `600000.CH`      matched on sym itself

    Returns {bloomberg code: row} plus a tally, and the caller reports what
    is still missing.

    THREE PASSES AND NOT ONE JOIN.  Each runs only on what the last could not
    answer, so the counts say which column actually carries our universe
    rather than burying it in a coalesce.  The third exists for China: a
    Shanghai line's exchange code is C1 and its composite is CH, and both
    equity_master and qatt key it on the composite - so `600000.C1` matches
    nothing while `600000.CH` matches."""
    if not candidates:
        return {}

    out = {}
    hits = {"sym_bpipe": 0, "sym_mbpipe": 0, "sym": 0}

    def pass_(query, column, index):
        wanted = {}
        for bbg, cand in candidates.items():
            if bbg in out:
                continue
            key = cand[index] if len(cand) > index else ""
            if key:
                wanted.setdefault(key, bbg)
        if not wanted:
            return
        for row in _rows(conn(query, date, list(wanted))):
            #  MASTER_SYM_Q selects no separate key column - it matched on
            #  `sym`, which is already in MASTER_FIELDS.
            bbg = wanted.get(text(row.get(column)))
            if bbg and bbg not in out:
                out[bbg] = _master_row(row)
                hits[column] += 1

    pass_(MASTER_BPIPE_Q, "sym_bpipe", 0)
    pass_(MASTER_MBPIPE_Q, "sym_mbpipe", 1)
    pass_(MASTER_SYM_Q, "sym", 2)

    return {"rows": out, "hits": hits}


def _master_row(row) -> dict:
    return {f: text(row.get(f)) for f in MASTER_FIELDS}


def fetch_ticks(conn, date, syms, time_field: str = None, cols=None,
                shift: int = 0) -> dict:
    """Every print for these syms on this date, grouped by sym - one line
    per second/price/cond/ex with its size summed when `cols` makes the
    read condensed (see ticks_q), every print as it is otherwise.

    One round trip for the whole chunk.  The caller decides the chunk size:
    a day of the entire universe is millions of rows and does not want to
    arrive in one object."""
    if not syms:
        return {}
    out = {}
    field = time_field or TIME_FIELD
    unit = time_unit(cols, field)
    for row in _rows(conn(ticks_q(field, cols), date, list(syms))):
        out.setdefault(text(row.get("sym")), []).append({
            "time": clock(row.get(field), shift, unit),
            "price": to_decimal(row.get("price")),
            "size": to_decimal(row.get("size")),
            "cond": text(row.get("cond")),
            "ex": text(row.get("ex"))})
    return out


def fetch_raw(conn, date, syms, cols=None):
    """EXTRACT: the answer exactly as kdb gave it, untouched - condensed in
    q when `cols` allows it (see ticks_q), so pass the same `cols` on to
    shape().

    Nothing is converted here, so the connection is free for the next read
    while shape() works on this one - see historical_ticks.run."""
    return conn(ticks_q(None, cols), date, list(syms)) if syms else []


def fetch_live_raw(conn, syms, cols=None):
    """EXTRACT, today, from the RDB."""
    return conn(live_ticks_q(None, cols), list(syms)) if syms else []


def _columns_of(src, names) -> dict:
    """{column: list of python values} for each name, None where absent.

    A frame's `tolist` boxes values the same way `to_dict("records")` does
    in _rows - so the same functions see the same python objects, whichever
    path read them."""
    if isinstance(src, list):
        return {c: [r.get(c) for r in src] for c in names}
    n = len(src)
    return {c: src[c].tolist() if c in src.columns else [None] * n
            for c in names}


def _memo(fn):
    """fn, remembered per distinct value.  A day of one name has thousands
    of prints but a few hundred prices, so each is formatted once.

    Keyed on the TYPE as well: 1 and 1.0 are equal in python and would
    share a slot, and they do not format alike (1 and 1.0)."""
    seen = {}

    def f(v):
        try:
            k = (type(v), v)
            return seen[k] if k in seen else seen.setdefault(k, fn(v))
        except TypeError:                                   # unhashable
            return fn(v)
    return f


def _second_column(src, field, int_unit: str = "ms") -> list:
    """The time column as seconds of day, or None.

    THE ONE COLUMN THE MEMO CANNOT HELP.  Nearly every print has its own
    millisecond, so there is nothing to share - and boxing each one into a
    pandas Timedelta just to call clock() on it was most of the transform.
    A kdb time, second or timespan (timedelta64) or timestamp (datetime64)
    is cut to whole seconds in numpy instead, and there are at most 86,400
    of those.  A condensed read's q `second` arrives as timedelta64[s] and
    takes this same path; its null, 0Nv, is a NaT and stays blank.

    Anything that is not one of those - a list of rows, an object column of
    Timedeltas or timedeltas, integers - goes through _seconds_of one value
    at a time, and a bare integer counts `int_unit`s (see to_time).

    Seconds rather than text because the zone conversion is the NAME's, and
    a chunk holds many names: clock_maker() stamps each name's rows with its
    own shift, once per distinct second.

    The rules are clock()'s, reproduced: a duration is truncated to the
    millisecond and must fall inside one day; a timestamp is its time of
    day; a null is blank.  Anything else - a tz-aware timestamp, an object
    column, a list - goes through clock() itself."""
    col = (src[field] if not isinstance(src, list) and field in src.columns
           else None)
    kind = col.dtype.kind if col is not None else ""
    if int_unit == "s" and kind in ("i", "u", "f"):
        #  A CONDENSED READ'S TIME IS AN INT OF SECONDS ("i"$ in ticks_q).
        #  Read in numpy, no temporal conversion: kdb's 0Ni (the int32
        #  minimum), a NaN where pandas made the null a float, and anything
        #  outside a day are all None.
        import numpy as np
        a = col.to_numpy(dtype="float64", na_value=np.nan)
        good = np.isfinite(a) & (a >= 0) & (a < 86_400)
        return [int(v) if g else None
                for g, v in zip(good.tolist(), a.tolist())]
    one = _memo(lambda v: _int_second(v) if int_unit == "s"
                and _is_number(v) else _seconds_of(v, int_unit))
    if kind not in ("m", "M") or getattr(col.dt, "tz", None) is not None:
        return list(map(one, _columns_of(src, (field,))[field]))
    import numpy as np
    #  TO NANOSECONDS EXPLICITLY.  pandas 2 keeps the unit the data arrived
    #  in - a kdb time column comes back as timedelta64[ms] - and reading
    #  those counts as nanoseconds made every print 00:00:00.  A range no
    #  nanosecond count can hold (a date past 2262, which no tick has) falls
    #  back to clock() itself rather than guessing.
    try:
        ns = col.to_numpy(dtype=f"{'timedelta' if kind == 'm' else 'datetime'}"
                                f"64[ns]").view("i8")
    except (ValueError, OverflowError):     # pandas' OutOfBounds is a ValueError
        return list(map(one, _columns_of(src, (field,))[field]))
    null = col.isna().to_numpy()
    if kind == "m":
        #  int(total_seconds() * 1000) truncates toward zero.
        ms = np.where(ns >= 0, ns // 1_000_000, -((-ns) // 1_000_000))
        bad = null | (ms < 0) | (ms >= 86_400_000)
        secs = ms // 1000
    else:
        secs = (ns % 86_400_000_000_000) // 1_000_000_000
        bad = null
    return [None if b else int(v)
            for b, v in zip(bad.tolist(), secs.tolist())]


def _seconds_list(values, int_unit: str = "ms") -> list:
    """A time column's python values as seconds of day, or None: an int is
    int_unit's (a condensed read's "i"$ second is "s", with 0Ni - the int32
    minimum - or None for null); anything else is _seconds_of's."""
    one = _memo(lambda v: _int_second(v) if int_unit == "s"
                and _is_number(v) else _seconds_of(v, int_unit))
    return list(map(one, values))


def _is_number(value) -> bool:
    """A plain int or float (numpy's too), not a bool and not a time -
    numpy's timedelta64 is an integer subclass, and is a time."""
    import numbers
    return (isinstance(value, numbers.Real) and not isinstance(value, bool)
            and getattr(getattr(value, "dtype", None), "kind", "")
            not in ("m", "M"))


def _int_second(value):
    """An int seconds-of-day cell: None for a null - 0Ni, NaN - or anything
    outside one day."""
    if value is None or value != value or not 0 <= value < 86_400:
        return None
    return int(value)


def _seconds_of(value, int_unit: str = "ms"):
    """One value the fast path cannot take in bulk, as seconds of day.
    `int_unit` is to_time's: what a bare integer counts."""
    t = to_time(value, int_unit)
    return None if t is None else t.hour * 3600 + t.minute * 60 + t.second


def shape(result, time_field: str = None, cols=None) -> dict:
    """TRANSFORM: {sym: [(seconds of day, price, size, cond, ex), ...]}.

    Everything but the time is the cell the file carries.  The time stays a
    number until the load stage, which knows which name - and so which
    zone - each row belongs to; clock_maker() turns it into the cell.

    `cols` is the column list the read was asked with - the one passed to
    fetch_raw.  It says whether the read was condensed, and so whether a
    bare integer time counts seconds (a q `second`) or milliseconds (a q
    `time`); see time_unit.  A condensed read is shaped exactly as any
    other: one row in, one row out, in the order kdb sent them - so each
    sym's rows stay together, as ticks_q's `by` gave them.

    Byte for byte what fetch_ticks + ticksfile.write produce - the same
    to_decimal, text and number formatting, and the same clock once
    clock_maker has stamped it - but a column at a time and each distinct
    value once, instead of a dict and a Decimal for every print.  The
    self-test holds the two paths together."""
    from ticksfile import _num, condition
    field = time_field or TIME_FIELD
    #  PYTHON OBJECTS, NOT PANDAS - see _py.  The answer stays referenced
    #  (`result`) until the columns are built.
    c = _py_columns(result, ("sym",) + TICK_FIELDS + (field,))
    seconds = _seconds_list(c[field], time_unit(cols, field))
    num = _memo(lambda v: _num(to_decimal(v)))
    txt = _memo(text)
    out = {}
    for sym, row in zip(map(txt, c["sym"]),
                        zip(seconds,
                            map(num, c["price"]), map(num, c["size"]),
                            map(_memo(lambda v: condition(text(v))),
                                c["cond"]), map(txt, c["ex"]))):
        out.setdefault(sym, []).append(row)
    return out


def fetch_live_ticks(conn, syms, time_field: str = None, cols=None,
                     shift: int = 0) -> dict:
    """Today's prints for these syms, from the RDB, condensed as
    fetch_ticks's are.  No date, either sent or returned - the table is
    today."""
    if not syms:
        return {}
    out = {}
    field = time_field or TIME_FIELD
    unit = time_unit(cols, field)
    for row in _rows(conn(live_ticks_q(field, cols), list(syms))):
        out.setdefault(text(row.get("sym")), []).append({
            "time": clock(row.get(field), shift, unit),
            "price": to_decimal(row.get("price")),
            "size": to_decimal(row.get("size")),
            "cond": text(row.get("cond")),
            "ex": text(row.get("ex"))})
    return out


def self_test() -> int:
    ok = True

    def check(name, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print(f"  {'ok  ' if good else 'FAIL'}  {name}"
              + ("" if good else f"   got {got!r}, want {want!r}"))

    D = Decimal
    T = dt.time

    print("qattsource --self-test\n\nthe queries name the right columns")
    check("the tick query names no column at all - qatt's schema is not "
          "confirmed, and naming a column it lacks is a hard q error",
          "select from qatt" in ticks_q(), True)
    check("so without a column list the time column does not reach the "
          "query, and asking for another changes nothing",
          ticks_q("srcTime"), ticks_q("time"))
    check("the two predicates that matter are both there",
          "where date=d, sym in s" in ticks_q(), True)
    check("it does NOT cast the sym list - pykx sends symbols already, "
          "and `$ on a symbol is the 'type LimitUpDown paid for",
          "sym in s" in ticks_q(), True)
    check("and no query anywhere still carries that cast",
          [q for q in (MASTER_BPIPE_Q, MASTER_MBPIPE_Q, MASTER_SYM_Q,
                       ticks_q(), probe_q()) if "`$" in q], [])
    print("\ntoday comes from the RDB, which has no date at all")
    check("the live query names no date, because there is none to name",
          "date" in live_ticks_q(), False)
    check("it takes only the syms - one argument, not two",
          live_ticks_q().startswith("{[s]"), True)
    check("it names no column either, for the same reason",
          "select from qatt" in live_ticks_q(), True)
    check("and differs from the dated one in exactly one thing: the date",
          live_ticks_q().replace("{[s]", "{[d;s]")
          .replace("where sym in s", "where date=d, sym in s"), ticks_q())
    check("the dated query does name the partition, and still does",
          "date=d" in ticks_q(), True)

    print("\nnaming the columns, so the answer stays small")
    HAVE = ["date", "sym", "time", "tradeTime", "price", "size", "cond", "ex",
            "bid", "ask", "bsize", "asize", "srcTime", "lineTime"]
    cols = select_columns(HAVE, "time")
    check("the six the file uses, and nothing of the standing quote",
          cols, ["sym", "time", "price", "size", "cond", "ex"])

    print("\ncondensing in q: one line per second, price, cond and ex")
    check("with all six the read is condensed",
          (condensed(cols, "time"), condense_note(cols, "time")),
          (True, ""))
    check("and the query sums size by sym, second, price, cond and ex, "
          "unkeyed with 0! - a keyed `by` answer is what broke pykx before",
          ticks_q("time", cols),
          "{[d;s] 0!select size:sum size by sym, "
          "time:\"i\"$time.second, price, cond, ex from qatt "
          "where date=d, sym in s}")
    check("so does today's",
          live_ticks_q("time", cols),
          "{[s] 0!select size:sum size by sym, "
          "time:\"i\"$time.second, price, cond, ex from qatt "
          "where sym in s}")
    check("the time column it groups on is the one asked for, under its "
          "own name, so shape() finds it where it always did",
          'srcTime:"i"$srcTime.second' in ticks_q(
              "srcTime", select_columns(HAVE, "srcTime")), True)
    check("TIME_FIELD by default",
          ticks_q(None, cols), ticks_q(TIME_FIELD, cols))
    check("and the dated and undated condensed reads differ only in the date",
          live_ticks_q("time", cols).replace("{[s]", "{[d;s]")
          .replace("where sym in s", "where date=d, sym in s"),
          ticks_q("time", cols))
    check("a condensed read's bare-integer time counts seconds; any other "
          "read's, milliseconds",
          (time_unit(cols, "time"), time_unit(None),
           time_unit(["sym", "time", "price"], "time")),
          ("s", "ms", "ms"))
    import numpy as np
    import pandas as pd
    check("a condensed read's int seconds, with kdb's 0Ni (the int32 "
          "minimum): the seconds, and None for the null",
          _second_column(pd.DataFrame({"time": np.array(
              [32401, -2147483648, 0, 86399], dtype="int32")}),
              "time", "s"), [32401, None, 0, 86399])
    check("and where pandas made the null a NaN in a float column",
          _second_column(pd.DataFrame({"time": [32401.0, float("nan")]}),
                         "time", "s"), [32401, None])
    check("a row list of numpy timedelta64 seconds is still read as times",
          _second_column([{"time": np.timedelta64(32401, "s")}],
                         "time", "s"), [32401])
    check("a row list: None, NaN, 0Ni and a value outside a day are None",
          _second_column([{"time": 5}, {"time": None},
                          {"time": float("nan")},
                          {"time": -2147483648},
                          {"time": 86400}], "time", "s"),
          [5, None, None, None, None])
    class _Table:                   # a pykx table: .py(), never .pd()
        def __init__(self, df):
            self.df = df

        def py(self):
            return {c: self.df[c].tolist() for c in self.df.columns}

        def pd(self):
            raise AssertionError(".pd() on a qatt answer")

    check("shape() reads a condensed frame's int column as those seconds",
          shape(_Table(pd.DataFrame({"sym": ["A", "A"], "time": np.array(
              [32401, -2147483648], dtype="int32"), "price": [1.5, 1.6],
              "size": [100, 200], "cond": ["", ""], "ex": ["T", "T"]})),
              "time", cols)["A"],
          [(32401, "1.5", "100", "#N/A N.A.", "T"),
           (None, "1.6", "200", "#N/A N.A.", "T")])
    for gone in TICK_FIELDS:
        less = [c for c in cols if c != gone]
        check(f"no {gone} column: not condensed, the plain select instead",
              (condensed(less, "time"), ticks_q("time", less),
               live_ticks_q("time", less)),
              (False, "{[d;s] select " + ",".join(less) +
               " from qatt where date=d, sym in s}",
               "{[s] select " + ",".join(less) + " from qatt where sym in s}"))
        check(f"  and the note for the log names {gone} as why",
              gone in condense_note(less, "time")
              and "not guessed" in condense_note(less, "time"), True)
    check("no column list at all is not condensed either, and says so",
          (condensed(None), "no column list" in condense_note(None)),
          (False, True))
    check("a column list without the time asked for is not condensed",
          condensed(cols, "srcTime"), False)
    check("a column qatt lacks is left out rather than a q error",
          select_columns(["sym", "time", "price", "size", "ex"],
                         "time"),
          ["sym", "time", "price", "size", "ex"])
    try:
        select_columns(["sym", "time", "price"], "tradeTime")
        check("no time column raised", False, True)
    except ValueError as e:
        check("no time column is refused, naming it and listing what "
              "there is", ("tradeTime" in str(e), "time" in str(e)),
              (True, True))
    check("`cols qatt` is read as plain names",
          columns(lambda q: ["sym", "time"]), ["sym", "time"])

    check("the probe asks for all five time columns at once",
          all(f in probe_q() for f in TIME_FIELDS), True)
    check("equity_master is asked for the four cross-references",
          all(f in MASTER_BPIPE_Q for f in MASTER_FIELDS), True)

    print("\nresolving the equity_master date, both ways")

    class FakeConn:
        """Answers by query text, so a test can fail one way and not the
        other - which is the whole point of there being two."""
        def __init__(self, answers):
            self.answers, self.asked = answers, []
        def __call__(self, query, *args):
            self.asked.append(query)
            got = self.answers.get(query)
            if isinstance(got, Exception):
                raise got
            return got

    day = dt.date(2026, 9, 4)
    c = FakeConn({MAXDATE_CLIENT_Q: day})
    check("the client form answers, and is asked first",
          (resolve_master_date(c, day), len(c.asked)), (day, 1))

    c = FakeConn({MAXDATE_CLIENT_Q: RuntimeError("type"),
                  MAXDATE_SERVER_Q: day})
    check("a 'type on the client form falls through to the server form",
          resolve_master_date(c, day), day)

    c = FakeConn({MAXDATE_CLIENT_Q: None, MAXDATE_SERVER_Q: day})
    check("so does a null answer, which is not an error but is not a date",
          resolve_master_date(c, day), day)

    later = dt.date(2026, 9, 10)
    c = FakeConn({MAXDATE_CLIENT_Q: None, MAXDATE_SERVER_Q: None,
                  MINDATE_CLIENT_Q: later})
    check("no date on or before a past day: the oldest date after it",
          resolve_master_date(c, day), later)

    c = FakeConn({MAXDATE_CLIENT_Q: None, MAXDATE_SERVER_Q: None,
                  MINDATE_CLIENT_Q: RuntimeError("type"),
                  MINDATE_SERVER_Q: later})
    check("and that is asked both ways too", resolve_master_date(c, day),
          later)

    c = FakeConn({MAXDATE_CLIENT_Q: RuntimeError("type"),
                  MAXDATE_SERVER_Q: RuntimeError("type"),
                  MINDATE_CLIENT_Q: RuntimeError("type"),
                  MINDATE_SERVER_Q: RuntimeError("type")})
    try:
        resolve_master_date(c, day)
        got = "no exit"
    except SystemExit as e:
        got = "schema" if "not be a q date column" in str(e) else str(e)
    check("both failing says SCHEMA, and names the probe that settles it",
          got, "schema")

    print("\na query sent with no arguments must not be a lambda")
    check("both partition queries are expressions - a lambda literal would "
          "come back unapplied, and its characters are not dates",
          [q for q in (PARTITIONS_Q, PARTITIONS_ALT_Q)
           if q.startswith("{")], [])
    check("and they are the only two sent bare; every other query takes an "
          "argument, which is what makes pykx apply it",
          [q for q in (MAXDATE_CLIENT_Q, MAXDATE_SERVER_Q,
                       MINDATE_CLIENT_Q, MINDATE_SERVER_Q, MASTER_BPIPE_Q,
                       MASTER_MBPIPE_Q, MASTER_SYM_Q, ticks_q(),
                       live_ticks_q(), ticks_q(None, list(("sym", TIME_FIELD)
                                                          + TICK_FIELDS)),
                       live_ticks_q(None, list(("sym", TIME_FIELD)
                                               + TICK_FIELDS)),
                       probe_q(), ANY_ON_DATE_Q,
                       SAMPLE_SYMS_Q, ANY_SYM_Q)
           if not q.startswith("{[")], [])

    print("\nreading qatt's real column names")

    class OneRow:
        def __call__(self, q, *args):
            return [{"sym": "7203.JP", "time": 1, "price": 2,
                     "size": 3, "cond": "T", "ex": "T"}]

    class NoRow:
        def __call__(self, q, *args):
            return []

    cols = sample_columns(OneRow(), dt.date(2026, 9, 4))
    check("the names come back in order, so a placeholder can be checked "
          "against them", cols,
          ["sym", "time", "price", "size", "cond", "ex"])
    check("the ones this module assumes are all there, in this sample",
          [f for f in (TIME_FIELD,) + TICK_FIELDS if f not in cols], [])
    check("an empty partition names nothing rather than raising",
          sample_columns(NoRow(), dt.date(2026, 9, 4)), [])

    print("\nnarrowing an empty answer")

    class Narrow:
        """A qatt that answers each diagnostic query differently."""

        def __init__(self, on_date, matched, sample=None):
            self.on_date, self.matched = on_date, matched
            self.sample = sample or []

        def __call__(self, q, *args):
            if q == ANY_ON_DATE_Q:
                return self.on_date
            if q == ANY_SYM_Q:
                return self.matched
            if q == SAMPLE_SYMS_Q:
                return [{"sym": x} for x in self.sample]
            raise AssertionError(f"unexpected query {q}")

    day = dt.date(2026, 9, 4)

    found = dict(diagnose(Narrow(0, 0), day, ["7203.JP"]))
    check("an empty partition blames the date, and stops there",
          "NONE" in found["rows on that date"], True)
    check("and does not go on to accuse the syms",
          "those syms on that date" in found, False)

    found = dict(diagnose(Narrow(1, 0, ["7203.T", "6758.T"]),
                          day, ["7203.JP"]))
    check("a populated partition clears the date",
          found["rows on that date"], "yes, so the date matches")
    check("no sym match blames the sym",
          "NONE" in found["those syms on that date"], True)
    check("and shows what shape qatt actually uses, which is the answer",
          found["syms qatt holds there"], "7203.T, 6758.T")

    found = dict(diagnose(Narrow(1, 1, ["7203.JP"]), day, ["7203.JP"]))
    check("a sym that matches clears the query and points downstream",
          "downstream" in found["those syms on that date"], True)

    class Raises:
        def __call__(self, q, *args):
            raise RuntimeError("type")

    found = dict(diagnose(Raises(), day, ["7203.JP"]))
    check("a query that raises is reported, not swallowed",
          "RAISED" in found["rows on that date"], True)
    check("and the q types are reported first, so they survive a raise",
          "date sent as" in found and "syms sent as" in found, True)

    print("\ntext out of kdb")
    check("a symbol", text("7203.JP"), "7203.JP")
    check("bytes", text(b"7203.JP"), "7203.JP")
    check("kdb's null symbol is a blank, and reads as one", text(""), "")
    check("so does a null", text(None), "")
    check("whitespace is trimmed", text("  XSHG  "), "XSHG")

    print("\nnumbers out of kdb")
    check("a price", to_decimal(0.105), D("0.105"))
    check("a size", to_decimal(1000), D("1000"))
    check("bytes", to_decimal(b"2500"), D("2500"))
    check("a null is None", to_decimal(None), None)
    check("nan is None", to_decimal(float("nan")), None)
    check("a bool is not a number", to_decimal(True), None)
    check("garbage is None", to_decimal("N/A"), None)
    check("zero is KEPT here, unlike LimitUpDown's reader - q already "
          "filtered it, so a zero arriving means the filter did not run",
          to_decimal(0), D("0"))

    print("\ntimes out of kdb, in all three shapes pykx uses")
    check("a datetime.time passes through",
          to_time(T(9, 31, 33)), T(9, 31, 33))
    check("a timedelta becomes one",
          to_time(dt.timedelta(hours=9, minutes=31, seconds=33)),
          T(9, 31, 33))
    check("and a bare count of milliseconds does too",
          to_time((9 * 3600 + 31 * 60 + 33) * 1000), T(9, 31, 33))
    check("milliseconds survive the trip",
          to_time(34_293_250), T(9, 31, 33, 250_000))
    check("a datetime is reduced to its time",
          to_time(dt.datetime(2026, 9, 4, 9, 31, 33)), T(9, 31, 33))
    check("kdb's null time is not a time", to_time(-9223372036854775808), None)
    check("nor is a negative", to_time(-1), None)
    check("nor is anything past midnight", to_time(86_400_000), None)
    check("nor is None", to_time(None), None)
    check("nor a bool", to_time(True), None)

    print("\na condensed read's q second, in every shape pykx uses")

    class Atom:
        """A pykx atom as far as to_time looks: .t and .py()."""

        def __init__(self, t, py):
            self.t, self._v = t, py

        def py(self):
            return self._v

    NINE = 9 * 3600 + 31 * 60 + 33
    check("a SecondAtom, whose .py() is a timedelta",
          to_time(Atom(-18, dt.timedelta(seconds=NINE))), T(9, 31, 33))
    check("a SecondAtom that hands back a bare count is read as seconds, "
          "because it says it is a second - whatever int_unit claims",
          to_time(Atom(-18, NINE)), T(9, 31, 33))
    check("and a TimeAtom's bare count as milliseconds, likewise",
          to_time(Atom(-19, NINE * 1000), "s"), T(9, 31, 33))
    check("its .py() form, a datetime.timedelta of whole seconds",
          to_time(dt.timedelta(seconds=NINE), "s"), T(9, 31, 33))
    check("a bare integer number of seconds, when the read was condensed",
          to_time(NINE, "s"), T(9, 31, 33))
    check("the same integer as a q time is milliseconds - unchanged",
          to_time(NINE), T(0, 0, 34, 293_000))
    check("the last second of the day", to_time(86_399, "s"), T(23, 59, 59))
    check("a whole day of seconds is past midnight", to_time(86_400, "s"),
          None)
    check("0Nv, a null second, as a raw int is no time",
          to_time(-2147483648, "s"), None)
    check("and as a SecondAtom whose .py() is None", to_time(Atom(-18, None)),
          None)
    check("seconds of day, and the clock, from each of them",
          ([_seconds_of(v, "s") for v in (dt.timedelta(seconds=NINE), NINE,
                                          Atom(-18, NINE), None,
                                          -2147483648)],
           clock(NINE, 3600, "s"), clock(-2147483648, 0, "s")),
          ([NINE, NINE, NINE, None, None], "10:31:33", ""))
    try:
        import pandas as _pd
        check("a pandas Timedelta, what .pd() boxes a second as",
              (to_time(_pd.Timedelta(seconds=NINE), "s"),
               _seconds_of(_pd.Timedelta(seconds=NINE), "s")),
              (T(9, 31, 33), NINE))
        check("and NaT, what .pd() makes of 0Nv, is no time",
              (to_time(_pd.NaT, "s"), _seconds_of(_pd.NaT, "s"),
               clock(_pd.NaT, 0, "s")), (None, None, ""))
    except ImportError:
        pass
    try:
        import numpy as _np
        check("a bare numpy timedelta64, in each unit kdb sends, is a time "
              "(numpy 2 will not int() one, which blanked every line)",
              [to_time(_np.timedelta64(NINE * 1000 + 250, "ms")),
               to_time(_np.timedelta64(NINE, "s"), "s"),
               to_time(_np.timedelta64(NINE * 10**9 + 7, "ns"))],
              [T(9, 31, 33, 250_000), T(9, 31, 33), T(9, 31, 33)])
        check("and whatever int_unit claims, for it knows its own unit",
              to_time(_np.timedelta64(NINE, "s"), "ms"), T(9, 31, 33))
        check("timedelta64 NaT, a negative and a whole day are no time",
              [to_time(_np.timedelta64("NaT")),
               to_time(_np.timedelta64("NaT", "s"), "s"),
               to_time(_np.timedelta64(-1, "ms")),
               to_time(_np.timedelta64(86_400, "s"))],
              [None, None, None, None])
        check("a numpy datetime64 keeps its time of day; NaT is no time",
              [to_time(_np.datetime64("2026-09-25T09:31:33.250")),
               to_time(_np.datetime64("NaT"))],
              [T(9, 31, 33, 250_000), None])
        check("the seconds of day and the clock from a timedelta64",
              (_seconds_of(_np.timedelta64(NINE, "s"), "s"),
               clock(_np.timedelta64(NINE, "s"), 3600, "s"),
               clock(_np.timedelta64("NaT", "s"), 0, "s")),
              (NINE, "10:31:33", ""))
    except ImportError:
        pass

    print("\nthe clock the CSV writes")
    check("zero padded, to the second", clock(T(9, 31, 33)), "09:31:33")
    check("milliseconds are dropped, as the sample file has them",
          clock(T(9, 31, 33, 250_000)), "09:31:33")
    check("midnight", clock(T(0, 0, 0)), "00:00:00")
    check("no time writes an empty cell, not the word None", clock(None), "")

    print("\nresolving syms against equity_master")

    class Conn:
        """One name per pass: Toyota on sym_bpipe, BHP on sym_mbpipe, and a
        Shanghai line that only the composite finds."""

        def __init__(self):
            self.calls = []

        def __call__(self, q, *args):
            self.calls.append((q, args))
            if "sym_bpipe in" in q:
                return [{"sym_bpipe": "7203.JT", "sym": "7203.JP",
                         "EQY_PRIM_EXCH_SHRT": "JT",
                         "COMPOSITE_EXCH_CODE": "JP",
                         "ID_MIC_PRIM_EXCH": "XTKS"}]
            if "sym_mbpipe in" in q:
                return [{"sym_mbpipe": "BHP AU EQUITY", "sym": "BHP.AU",
                         "EQY_PRIM_EXCH_SHRT": "AU",
                         "COMPOSITE_EXCH_CODE": "AU",
                         "ID_MIC_PRIM_EXCH": "XASX"}]
            if "sym in" in q:
                return [{"sym": "600000.CH",
                         "EQY_PRIM_EXCH_SHRT": "C1",
                         "COMPOSITE_EXCH_CODE": "CH",
                         "ID_MIC_PRIM_EXCH": "XSHG"}]
            return []

    c = Conn()
    got = fetch_master(c, dt.date(2026, 9, 4), {
        "7203 JT": ("7203.JT", "7203 JT EQUITY", "7203.JP"),
        "BHP AU": ("BHP.AU", "BHP AU EQUITY", "BHP.AU"),
        "600000 C1": ("600000.C1", "600000 C1 EQUITY", "600000.CH"),
        "ZZZ XX": ("ZZZ.XX", "ZZZ XX EQUITY", "")})

    check("three passes, and only three round trips", len(c.calls), 3)
    check("the first pass answers Toyota",
          got["rows"]["7203 JT"]["sym"], "7203.JP")
    check("the crosscode's JT becomes qatt's JP, which is the whole point",
          got["rows"]["7203 JT"]["COMPOSITE_EXCH_CODE"], "JP")
    check("the second pass picks up what the first missed",
          got["rows"]["BHP AU"]["sym"], "BHP.AU")
    check("the third finds Shanghai, whose C1 matches nothing but whose "
          "600000.CH does - the whole reason the pass exists",
          got["rows"]["600000 C1"]["sym"], "600000.CH")
    check("and it comes back with its MIC",
          got["rows"]["600000 C1"]["ID_MIC_PRIM_EXCH"], "XSHG")
    check("the MIC comes back for Japan too",
          got["rows"]["7203 JT"]["ID_MIC_PRIM_EXCH"], "XTKS")
    check("a name in none of the three is simply absent, for the caller "
          "to report", "ZZZ XX" in got["rows"], False)
    check("and which pass answered is counted",
          got["hits"], {"sym_bpipe": 1, "sym_mbpipe": 1, "sym": 1})
    check("the second pass is asked only about the leftovers, not the "
          "whole universe again - and in sym_mbpipe's shape, not sym_bpipe's",
          sorted(c.calls[1][1][1]),
          ["600000 C1 EQUITY", "BHP AU EQUITY", "ZZZ XX EQUITY"])
    check("and the third only about what is still missing, in composite "
          "shape - a name with no composite candidate is not asked about "
          "at all",
          sorted(c.calls[2][1][1]), ["600000.CH"])
    check("nothing to resolve means no round trip at all",
          fetch_master(c, dt.date(2026, 9, 4), {}), {})
    check("and no extra call", len(c.calls), 3)

    print("\nfetching ticks")

    class TickConn:
        def __init__(self):
            self.calls = []

        def __call__(self, q, *args):
            self.calls.append((q, args))
            return [{"sym": "7203.JP", "time": T(9, 31, 33),
                     "price": 2500.0, "size": 100, "cond": "T", "ex": "T"},
                    {"sym": "7203.JP", "time": T(9, 31, 34),
                     "price": 2501.0, "size": 200, "cond": "", "ex": "H"},
                    {"sym": "BHP.AU", "time": T(10, 0, 0),
                     "price": 40.5, "size": 300, "cond": "OA", "ex": "T"}]

    tc = TickConn()
    ticks = fetch_ticks(tc, dt.date(2026, 9, 4), ["7203.JP", "BHP.AU"])
    check("one round trip for the whole chunk", len(tc.calls), 1)
    check("grouped by sym, so one read becomes many files",
          sorted(ticks), ["7203.JP", "BHP.AU"])
    check("both of Toyota's prints", len(ticks["7203.JP"]), 2)
    check("the row carries what the CSV needs and nothing else",
          sorted(ticks["7203.JP"][0]),
          ["cond", "ex", "price", "size", "time"])
    check("the time is already a clock string",
          ticks["7203.JP"][0]["time"], "09:31:33")
    check("an empty condition stays empty rather than becoming None",
          ticks["7203.JP"][1]["cond"], "")
    check("no syms means no round trip",
          fetch_ticks(tc, dt.date(2026, 9, 4), []), {})
    check("and no extra call", len(tc.calls), 1)

    class SecondConn:
        """A condensed answer as raw pykx would give it: the time a bare
        count of seconds, the size already summed, 0Nv as a raw null."""

        def __init__(self):
            self.calls = []

        def __call__(self, q, *args):
            self.calls.append((q, args))
            return [{"sym": "7203.JP", "time": 34_293, "price": 2500.0,
                     "size": 300, "cond": "T", "ex": "T"},
                    {"sym": "7203.JP", "time": -2147483648,
                     "price": 2501.0, "size": 5, "cond": "", "ex": "T"}]

    full = ["sym", "time", "price", "size", "cond", "ex"]
    sc = SecondConn()
    got = fetch_ticks(sc, dt.date(2026, 9, 4), ["7203.JP"], cols=full,
                      shift=3600)
    check("a condensed read asks the condensed query",
          sc.calls[0][0], ticks_q(None, full))
    check("and reads its bare-integer time as seconds, shifted, with 0Nv "
          "blank", [r["time"] for r in got["7203.JP"]], ["10:31:33", ""])
    got = fetch_live_ticks(sc, ["7203.JP"], cols=full)
    check("so does today's", (sc.calls[-1][0],
                              [r["time"] for r in got["7203.JP"]]),
          (live_ticks_q(None, full), ["09:31:33", ""]))
    check("shape() with the read's columns reads the same seconds",
          [r[0] for r in shape(sc(None), cols=full)["7203.JP"]],
          [34_293, None])
    check("and without them - an uncondensed read - milliseconds, as before",
          [r[0] for r in shape(sc(None))["7203.JP"]], [34, None])

    print("\nthe partitions that cap a backfill")

    class PartConn:
        def __call__(self, q, *args):
            return [dt.date(2026, 9, 4), dt.date(2026, 9, 2),
                    dt.date(2026, 9, 3)]

    check("sorted oldest first, so a caller can take the last N",
          partitions(PartConn()),
          [dt.date(2026, 9, 2), dt.date(2026, 9, 3), dt.date(2026, 9, 4)])

    class EmptyConn:
        def __call__(self, q, *args):
            return None

    check("an empty store is an empty list, not a crash",
          partitions(EmptyConn()), [])
    class Refuses:
        """.Q.pv is not defined here, and `exec distinct` is 'nyi."""

        def __call__(self, q, *args):
            raise RuntimeError("nyi")

    class OnlyPV:
        """.Q.pv missing, .Q.PV present - a par.txt database."""

        def __call__(self, q, *args):
            if q == PARTITIONS_Q:
                raise RuntimeError("nyi")
            return [dt.date(2026, 9, 4)]

    check("the partition list is asked for as .Q.pv, not with distinct - "
          "distinct across partitions is 'nyi and always was",
          (PARTITIONS_Q, "distinct" in PARTITIONS_Q), (".Q.pv", False))
    check("a par.txt database answers on .Q.PV instead, and that is tried",
          partitions(OnlyPV()), [dt.date(2026, 9, 4)])
    try:
        partitions(Refuses())
        got = "no exit"
    except SystemExit as e:
        got = "explained" if "not the HDB" in str(e) else str(e)
    check("both ways refused says so, and names the likely cause, rather "
          "than reporting an empty store", got, "explained")

    print("\nthe fast transform writes the same bytes as the slow one")
    import tempfile
    from pathlib import Path
    import ticksfile
    F = TIME_FIELD
    awkward = [
        {"sym": "A.JP", F: dt.timedelta(hours=9, seconds=1, milliseconds=5),
         "price": 0.105, "size": 1000, "cond": "T", "ex": b"T"},
        {"sym": "A.JP", F: dt.timedelta(hours=9, seconds=1, milliseconds=5),
         "price": 0.105, "size": 1000.0, "cond": "a,b", "ex": "T"},
        {"sym": "B.JP", F: dt.time(15, 0, 0), "price": 1e-05,
         "size": 2.5, "cond": None, "ex": ""},
        {"sym": "A.JP", F: None, "price": 1e10, "size": None,
         "cond": 'q"x', "ex": None},
        {"sym": "B.JP", F: 34_200_000, "price": float("nan"),
         "size": float("inf"), "cond": "", "ex": "X"},
        {"sym": "A.JP", F: dt.datetime(2026, 9, 3, 10, 0, 0),
         "price": 3833.0, "size": 7, "cond": "T", "ex": "T"},
        {"sym": b"C.JP", F: -1, "price": True, "size": "12", "cond": 5,
         "ex": "T"}]

    class Table:
        """A pykx table: .py() a dict of column lists when built from a
        frame, a list of row dicts when built from rows - pykx builds give
        either - and a .pd() that FAILS, so any use of it is caught."""

        def __init__(self, rows):
            self.rows = rows

        def py(self):
            if isinstance(self.rows, list):
                return [dict(r) for r in self.rows]
            return {c: self.rows[c].tolist() for c in self.rows.columns}

        def pd(self):
            raise AssertionError(".pd() on a qatt answer: pandas shares "
                                 "pykx's memory, and crashed live")

    def stamp(rows, shift=0):
        """What the load stage makes of shape()'s rows."""
        fmt = clock_maker(shift)
        return [(fmt(r[0]),) + r[1:] + ("XTKS",) for r in rows]

    def both(raw, label, shift=0):
        with tempfile.TemporaryDirectory() as d:
            old = fetch_ticks(lambda q, *a: raw, None, ["x"], shift=shift)
            new = shape(raw)
            check(f"{label}: the same syms", sorted(new), sorted(old))
            same = True
            for sym in old:
                a, b = Path(d) / "old.csv", Path(d) / "new.csv"
                ticksfile.write(a, old[sym], "XTKS", "Tokyo Standard Time")
                ticksfile.write_rows(b, stamp(new[sym], shift),
                                     "Tokyo Standard Time")
                same = same and a.read_bytes() == b.read_bytes()
            check(f"{label}: and every file byte for byte", same, True)

    both(awkward, "rows as a list")
    try:
        import pandas  # noqa: F401
        both(Table(awkward), "rows through .py(), as row dicts")
        both(Table([{k: v for k, v in r.items() if k != "cond"}
                    for r in awkward]),
             "a column the table lacks")
        numeric = [dict(r, price=float(r["price"]) if r["price"] is not True
                        else 1.0) for r in awkward]
        both(Table([dict(r, **{F: dt.timedelta(milliseconds=i * 997)})
                    for i, r in enumerate(numeric)]),
             "a pure float64 and timedelta64 table, as kdb sends one")
        odd = [None, dt.timedelta(milliseconds=-1),
               dt.timedelta(microseconds=-500), dt.timedelta(hours=24),
               dt.timedelta(hours=23, minutes=59, seconds=59,
                            milliseconds=999),
               dt.timedelta(0), dt.timedelta(hours=9, microseconds=1)]
        both(Table([dict(r, **{F: t}) for r, t in zip(numeric, odd)]),
             "timedelta64 with NaT, negatives and a whole day")
        both(Table([dict(r, **{F: t}) for r, t in zip(numeric, [
            dt.datetime(2026, 9, 3, 9, 0, 1), None,
            dt.datetime(1969, 12, 31, 23, 59, 59),
            dt.datetime(2026, 9, 3, 23, 59, 59, 999000),
            dt.datetime(2026, 9, 4), dt.datetime(2026, 9, 3, 12),
            dt.datetime(2026, 9, 3, 12, 0, 0, 1)])]),
             "a datetime64 column - a kdb timestamp - with a NaT")
    except ImportError:
        print("  (pandas not installed - the pykx path was not checked)")
    try:
        import numpy as np
        import pandas as pd

        print("\nthe time column, in every unit pandas may hand back")
        #  THE BUG THIS EXISTS FOR.  pandas 2 keeps the unit the data came
        #  in - pykx gives a kdb time column as timedelta64[ms] - and
        #  _clock_column read those counts as nanoseconds.  Every print in
        #  every file came out 00:00:00.
        want = ["09:15:00", "12:00:00", ""]
        base = (np.array([33_300_000, 43_200_000, 0], dtype="int64")
                * 1_000_000).astype("timedelta64[ns]")
        base[2] = np.timedelta64("NaT")
        stamps = pd.to_datetime(["2026-09-04 09:15:00", "2026-09-04 12:00:00",
                                 None]).values

        def times(col, shift=0):
            fmt = clock_maker(shift)
            return [fmt(r[0]) for r in shape(Table(pd.DataFrame(
                {"sym": ["A"] * 3, F: col, "price": [1.0] * 3,
                 "size": [1] * 3, "cond": [""] * 3, "ex": [""] * 3})))["A"]]

        for unit in ("ns", "us", "ms", "s"):
            check(f"a kdb time as timedelta64[{unit}]",
                  times(base.astype(f"timedelta64[{unit}]")), want)
            check(f"a kdb timestamp as datetime64[{unit}]",
                  times(stamps.astype(f"datetime64[{unit}]")), want)
        full = ["sym", F, "price", "size", "cond", "ex"]

        def secs(col, cols=None):
            return [r[0] for r in shape(Table(pd.DataFrame(
                {"sym": ["A"] * 3, F: col, "price": [1.0] * 3,
                 "size": [1] * 3, "cond": [""] * 3, "ex": [""] * 3})),
                cols=cols)["A"]]

        print("\na condensed read's q second, through pandas")
        want_s = [33_300, 43_200, None]
        check("a second column's values: timedelta64[s], 0Nv as NaT",
              secs(base.astype("timedelta64[s]"), full), want_s)
        check("the same in pandas' default nanoseconds",
              secs(base, full), want_s)
        check("an object column of pandas Timedeltas and a NaT",
              secs(pd.Series([pd.Timedelta(seconds=33_300),
                              pd.Timedelta(seconds=43_200), pd.NaT],
                             dtype=object), full), want_s)
        check("an object column of datetime.timedeltas and a None",
              secs(pd.Series([dt.timedelta(seconds=33_300),
                              dt.timedelta(seconds=43_200), None],
                             dtype=object), full), want_s)
        check("an integer column, raw seconds, when the read was condensed",
              secs([33_300, 43_200, -2147483648], full), want_s)
        check("the same integers from an uncondensed read are a q time's "
              "milliseconds, as they always were",
              secs([33_300_000, 43_200_000, -2147483648]), want_s)

        #  THE ORDER A `by` GIVES: sym, second, price, cond, ex.  Each sym
        #  together, and in a shared second the higher price last.
        by_rows = pd.DataFrame(
            {"sym": ["A", "A", "A", "B", "B"],
             F: np.array([36_000, 57_600, 57_600, 36_000, 36_001],
                         dtype="int64").astype("timedelta64[s]"),
             "price": [10.0, 11.0, 12.0, 5.0, 5.0],
             "cond": ["", "C", "C", "", ""], "ex": ["T"] * 5,
             "size": [300, 100, 200, 5, 7]})
        got = shape(Table(by_rows), cols=full)
        check("a condensed answer shapes one line per row, in kdb's order, "
              "each sym's lines together",
              {k: [(r[0], r[1], r[2]) for r in v] for k, v in got.items()},
              {"A": [(36_000, "10.0", "300"), (57_600, "11.0", "100"),
                     (57_600, "12.0", "200")],
               "B": [(36_000, "5.0", "5"), (36_001, "5.0", "7")]})

        print("\nkdb's clock moved into the market's")
        check("Hong Kong to Tokyo is an hour on", times(base, 3600),
              ["10:15:00", "13:00:00", ""])
        check("and to Mumbai, two and a half back",
              times(base, -9000), ["06:45:00", "09:30:00", ""])
        check("a print near midnight wraps rather than running off the "
              "end of the day",
              times(np.array([82_800_000_000_000, 3_600_000_000_000,
                              0], dtype="timedelta64[ns]"), 7200),
              ["01:00:00", "03:00:00", "02:00:00"])
        both(Table(awkward), "a shifted file, both paths", shift=3600)
    except ImportError:
        pass

    check("an empty answer is no syms", shape([]), {})
    check("a shift moves the slow path's clock the same way",
          clock(dt.timedelta(hours=9), 3600), "10:00:00")
    check("and wraps at midnight there too",
          clock(dt.time(23, 30), 3600), "00:30:00")
    check("nothing is still nothing, shifted or not",
          (clock(None, 3600), clock_maker(3600)(None)), ("", ""))
    m = _memo(repr)
    check("the memo tells 1 from 1.0", (m(1), m(1.0), m(1)),
          ("1", "1.0", "1"))

    print("\nthe fast close query")
    check("dated, for the HDB",
          last_q("time"),
          "{[d;s] select from (0!select price:max price by sym, cond, "
          "time:\"i\"$time.second from qatt where date=d, "
          "sym in s) where time=(max;time) fby ([]sym;cond)}")
    check("with a cut, a third argument bounds the second",
          last_q("time", cut=True),
          "{[d;s;c] select from (0!select price:max price by sym, cond, "
          "time:\"i\"$time.second from qatt where date=d, "
          "sym in s, time.second<=c) where time=(max;time) "
          "fby "
          "([]sym;cond)}")
    asked = []
    fetch_last_raw(lambda q, *a: asked.append(a) or [], None, ["A"], 52200)
    check("and the RDB form takes the syms, then the cut",
          asked, [(["A"], 52200)])
    check("undated, for the RDB", last_q("time", dated=False)
          .startswith("{[s] select from (0!select price:max price by sym, "
                      "cond, time:\"i\"$time.second from qatt "
                      "where "
                      "sym in s)"), True)
    got = shape_last([
        {"sym": "A", "cond": "", "time": dt.time(9, 0, 5),
         "price": 10.5},
        {"sym": "A", "cond": "R,S", "time": dt.time(9, 0, 5),
         "price": 10.25},
        {"sym": "A", "cond": "CA", "time": None, "price": 11},
        {"sym": "B", "cond": "CA", "time": dt.time(9, 0, 1),
         "price": 3}], "time")
    check("shaped as condensed lines: a null second first, then second and "
          "price; cond formatted as shape() does",
          got["A"], [(None, "11", "", "CA", ""),
                     (32405, "10.25", "", "R@S", ""),
                     (32405, "10.5", "", "#N/A N.A.", "")])
    check("each sym apart", list(got), ["A", "B"])

    print("\n" + ("all checks passed" if ok else "SOME CHECKS FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--self-test" in sys.argv[1:]:
        sys.exit(self_test())
    print(__doc__)
