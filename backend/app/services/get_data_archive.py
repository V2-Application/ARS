"""
Get Data — dated archive copies of a sync job's local table.

A job with "Keep archive" on copies its whole local table into <TABLE>__ARCH at
the end of every SUCCESSFUL run, under one date (_GD_SNAP_DATE), and deletes the
dates older than the job's "keep N days". So MSA_STOCK (GD_SF_MSA, one day of
stock) keeps the last 30 days in GD_SF_MSA__ARCH, to look back at and validate
back-dated data.

    snapshot date   the newest value of the job's date column (MSA: DATE — the
                    stock date, the day before the run), else the run day (IST)
    one per date    a re-run with the same date replaces that date's copy
    retention       dates <= newest date - N days are deleted after each copy;
                    a job that stops running keeps its last copies
    failed run      archives nothing (the archive only holds loads whose row
                    count matched Snowflake's)
    archive fails   the load stays; the run says "Archive failed: …"
    storage         clustered columnstore (page-compressed heap if a column type
                    can't go in a columnstore); columns follow the local table —
                    new ones are added, wider ones widened, dropped ones kept
    times           IST: _GD_ARCHIVED_AT = when the copy was made, _GD_LOADED_AT =
                    the load's time (the local table keeps it in UTC; +5:30 here)

The Archive page (Get Data › Archive) reads it: dates with row counts and totals,
one date grouped or as rows, two dates compared by key (new / gone / changed),
Excel downloads. Spec: frontend/public/docs/manual/get_data.md › Archive.
"""
from __future__ import annotations

import csv
import io
import re
import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from loguru import logger
from sqlalchemy import text

from app.core import ist_time
from app.core.ist_time import ist_iso
from app.database.session import get_data_engine
from app.services.get_data_schema import JOB_TABLE, RUN_TABLE, ensure_tables
from app.services.get_data_snowflake import GetDataError, json_safe

ARCH_SUFFIX = "__ARCH"
SNAP_COL = "_GD_SNAP_DATE"
ARCHIVED_AT_COL = "_GD_ARCHIVED_AT"
AUDIT = ("_GD_RUN_ID", "_GD_LOADED_AT")
META_COLS = {SNAP_COL, ARCHIVED_AT_COL, *AUDIT}
DAYS_MIN, DAYS_MAX, DAYS_DEFAULT = 1, 366, 30
MAX_GROUPS = 20000          # grouped answers on the page
MAX_ROWS = 2000             # row answers on the page (the rest via download)
MAX_MEASURES = 8            # numbers summed by default
MAX_DISTINCT_COLS = 25      # text columns measured for the default grouping
XLSX_MAX = 1_000_000        # more rows than this → CSV
META_CACHE_SEC = 600
ONE_THREAD = "OPTION (MAXDOP 1)"   # archive writes run serial — see _copy_once
# Archive times are IST, exact whatever the server's own clock zone (India has no DST).
IST_NOW = "SYSDATETIME()"          # HOPC871's clock is IST (Time Standard (IST).md)
UTC_IN_TABLE = {"_GD_LOADED_AT"}   # local-table load stamps: UTC if written before the IST switch — copied as IST
NEVER = datetime(9999, 12, 31)     # "not switched yet": every stamp counts as UTC
COPY_ATTEMPTS = 3                  # a copy that is a deadlock victim is tried again …
DEADLOCK_WAIT_SEC = 2              # … after 2 s, then 4 s

_INT_DIGITS = {"tinyint": 3, "smallint": 5, "int": 10, "bigint": 19}
_STR = {"varchar", "nvarchar", "char", "nchar"}
_DT = {"datetime2", "datetime", "smalldatetime", "datetimeoffset"}
_KEYISH = re.compile(r"(^|_)(ID|CD|CODE|NO|NUM|NBR|KEY)$", re.I)
_COL_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]{0,127}$")


# ── names & settings ─────────────────────────────────────────────────────────
def archive_table(target: str) -> str:
    return f"{target}{ARCH_SUFFIX}"


def q(name: str) -> str:
    return "[" + str(name).replace("]", "]]") + "]"


def ref(table: str) -> str:
    """How a table is named in SQL (tests point this at #temp tables)."""
    return f"dbo.{q(table)}"


def clean_settings(p: Dict[str, Any]) -> Dict[str, Any]:
    """The archive part of a job form: {arch_on, arch_days, arch_col}."""
    raw = p.get("archive_days")
    try:
        days = int(raw) if raw not in (None, "") else DAYS_DEFAULT
    except (TypeError, ValueError):
        raise GetDataError("Keep archive: days must be a whole number.")
    if not DAYS_MIN <= days <= DAYS_MAX:
        raise GetDataError(f"Keep archive: days must be between {DAYS_MIN} and {DAYS_MAX}.")
    col = str(p.get("archive_date_col") or "").strip().strip('"').strip("[]").strip() or None
    if col and not _COL_NAME.match(col):
        raise GetDataError(f"Keep archive: '{col}' is not a column name.")
    if col and col.upper() in META_COLS:
        raise GetDataError(f"Keep archive: {col} is a load column — pick the data's own date column.")
    return {"arch_on": 1 if p.get("archive_on") else 0, "arch_days": days, "arch_col": col}


# ── column types ─────────────────────────────────────────────────────────────
def kind(col: Dict[str, Any]) -> str:
    t = col["type"]
    if t in _STR:
        return "str"
    if t in _INT_DIGITS:
        return "int"
    if t in ("decimal", "numeric", "money", "smallmoney"):
        return "dec"
    if t in ("float", "real"):
        return "float"
    if t == "date":
        return "date"
    if t in _DT:
        return "dt"
    if t == "bit":
        return "bit"
    return "other"


def _chars(col: Dict[str, Any]) -> Optional[int]:
    """Character width of a text column, None = MAX."""
    ml = col.get("len")
    if ml in (None, -1):
        return None
    return int(ml) // 2 if col["type"] in ("nvarchar", "nchar") else int(ml)


def ddl(col: Dict[str, Any]) -> str:
    t = col["type"]
    if t in ("varchar", "char", "varbinary", "binary"):
        return f"{t.upper()}({'MAX' if col.get('len') == -1 else col['len']})"
    if t in ("nvarchar", "nchar"):
        w = _chars(col)
        return f"{t.upper()}({'MAX' if w is None else w})"
    if t in ("decimal", "numeric"):
        return f"DECIMAL({col['p']},{col['s']})"
    if t in ("money", "smallmoney"):
        return t.upper()
    if t in ("datetime2", "time", "datetimeoffset"):
        return f"{t.upper()}({col['s']})"
    return t.upper()


def _num_shape(col: Dict[str, Any]) -> Tuple[int, int]:
    """(integer digits, scale) of an int / decimal column."""
    t = col["type"]
    if t in _INT_DIGITS:
        return _INT_DIGITS[t], 0
    if t in ("money", "smallmoney"):
        return (15 if t == "money" else 6), 4
    return int(col["p"]) - int(col["s"]), int(col["s"])


def widen(arch: Dict[str, Any], tgt: Dict[str, Any]) -> Optional[str]:
    """The type an archive column must take so today's column fits in it, or
    None when it fits already. Never narrows: old copies keep their values."""
    if ddl(arch) == ddl(tgt):
        return None
    ka, kt = kind(arch), kind(tgt)
    if ka == "str" and kt == "str":
        uni = arch["type"] in ("nvarchar", "nchar") or tgt["type"] in ("nvarchar", "nchar")
        wa, wt = _chars(arch), _chars(tgt)
        if wa is None or wt is None:
            width = "MAX"
        else:
            w = max(wa, wt)
            width = "MAX" if w > (4000 if uni else 8000) else str(w)
        new = f"{'NVARCHAR' if uni else 'VARCHAR'}({width})"
        same_family = arch["type"] in ("varchar", "nvarchar")
        if same_family and new == ddl(arch):
            return None
        if not same_family and wa is not None and wt is not None and wt <= wa and not (
                tgt["type"] in ("nvarchar", "nchar") and arch["type"] == "char"):
            return None                      # CHAR(n) already holds it
        return new
    if ka == "str":
        return None if _chars(arch) is None else "NVARCHAR(MAX)"   # text holds anything
    if ka == "int" and kt == "int":
        return ddl(tgt) if _INT_DIGITS[tgt["type"]] > _INT_DIGITS[arch["type"]] else None
    if kt == "bit" and ka in ("int", "dec", "float", "bit"):
        return None
    if ka == "bit" and kt == "int":
        return ddl(tgt)
    if ka in ("int", "dec") and kt in ("int", "dec"):
        ia, sa = _num_shape(arch)
        it, st = _num_shape(tgt)
        ip, sc = max(ia, it), max(sa, st)
        if ka == "dec" and ip <= ia and sc <= sa:
            return None
        sc = min(sc, 38)
        return f"DECIMAL({min(ip + sc, 38)},{sc})"
    if ka in ("int", "dec", "float", "bit") and kt in ("int", "dec", "float"):
        return None if arch["type"] == "float" else "FLOAT"
    if ka == "dt" and kt in ("dt", "date"):
        if arch["type"] == "datetime2":
            s = max(int(arch["s"] or 0), int(tgt["s"] or 0) if tgt["type"] == "datetime2" else 0)
            return None if s == int(arch["s"] or 0) else f"DATETIME2({s})"
        return f"DATETIME2({int(tgt['s'] or 0) if tgt['type'] == 'datetime2' else 3})"
    if ka == "date" and kt == "date":
        return None
    if ka == "date" and kt == "dt":
        return f"DATETIME2({int(tgt['s'] or 0) if tgt['type'] == 'datetime2' else 3})"
    return "NVARCHAR(MAX)"                   # different kinds: keep both as text


def columns(c, table: str) -> List[Dict[str, Any]]:
    """[{name, type, len, p, s}] in column order; [] when the table is missing."""
    rows = c.execute(text("""
        SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.precision, c.scale
        FROM sys.columns c WHERE c.object_id = OBJECT_ID(:t) ORDER BY c.column_id
    """), {"t": ref(table)}).fetchall()
    return [{"name": r[0], "type": str(r[1]).lower(), "len": r[2], "p": r[3], "s": r[4]} for r in rows]


# ── writing a copy ───────────────────────────────────────────────────────────
def ensure_archive(c, arch: str, tcols: List[Dict[str, Any]]) -> List[str]:
    """Create the archive table, or bring its columns up to today's table."""
    have = {a["name"].upper(): a for a in columns(c, arch)}
    if not have:
        body = ",\n".join(f"    {q(t['name'])} {ddl(t)} NULL" for t in tcols)
        c.execute(text(f"""
            CREATE TABLE {ref(arch)} (
                {q(SNAP_COL)} DATE NOT NULL,
                {q(ARCHIVED_AT_COL)} DATETIME2(0) NOT NULL,
            {body}
            )"""))
        try:
            c.execute(text("SAVE TRANSACTION gd_arch_cci"))
            c.execute(text(f"CREATE CLUSTERED COLUMNSTORE INDEX {q('CCX_' + arch)} ON {ref(arch)}"))
            return [f"created {arch}"]
        except Exception as e:
            c.execute(text("ROLLBACK TRANSACTION gd_arch_cci"))
            logger.warning(f"[get-data] {arch}: no columnstore ({e}); page compression instead")
            c.execute(text(f"ALTER TABLE {ref(arch)} REBUILD WITH (DATA_COMPRESSION = PAGE)"))
            return [f"created {arch} (page-compressed — a column type can't go in a columnstore)"]
    changes = []
    for t in tcols:
        a = have.get(t["name"].upper())
        if a is None:
            c.execute(text(f"ALTER TABLE {ref(arch)} ADD {q(t['name'])} {ddl(t)} NULL"))
            changes.append(f"added {t['name']}")
            continue
        new = widen(a, t)
        if new:
            c.execute(text(f"ALTER TABLE {ref(arch)} ALTER COLUMN {q(a['name'])} {new} NULL"))
            changes.append(f"{a['name']} → {new}")
    return changes


def run_day(c) -> date:
    return c.execute(text(f"SELECT CAST({IST_NOW} AS DATE)")).scalar()


def snapshot_date(c, target: str, tcols: List[Dict[str, Any]],
                  date_col: Optional[str]) -> Tuple[date, Optional[str]]:
    """(the date this copy is filed under, note when the date column didn't give one)."""
    if not date_col:
        return run_day(c), None
    col = next((t["name"] for t in tcols if t["name"].upper() == date_col.upper()), None)
    if not col:
        return run_day(c), f"date column {date_col} is not in {target} — filed under the run day"
    d = c.execute(text(f"SELECT MAX(TRY_CONVERT(DATE, {q(col)})) FROM {ref(target)}")).scalar()
    if d is None:
        return run_day(c), f"{col} has no dates — filed under the run day"
    return d, None


def purge(arch: str, days: int) -> Tuple[int, Optional[date]]:
    """Delete dates <= newest - days. (dates removed, newest date)."""
    eng = get_data_engine()
    with eng.begin() as c:
        newest = c.execute(text(f"SELECT MAX({q(SNAP_COL)}) FROM {ref(arch)}")).scalar()
        if not newest:
            return 0, None
        cutoff = newest - timedelta(days=int(days))
        n = int(c.execute(text(f"SELECT COUNT(DISTINCT {q(SNAP_COL)}) FROM {ref(arch)} "
                               f"WHERE {q(SNAP_COL)} <= :cut"), {"cut": cutoff}).scalar() or 0)
        if n:
            c.execute(text(f"DELETE FROM {ref(arch)} WHERE {q(SNAP_COL)} <= :cut {ONE_THREAD}"), {"cut": cutoff})
    if n:
        try:                                  # hand the deleted rows' space back
            with eng.begin() as c:
                c.execute(text(f"IF EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(:t) "
                               f"AND type = 5) ALTER INDEX ALL ON {ref(arch)} REORGANIZE"), {"t": ref(arch)})
        except Exception as e:
            logger.debug(f"[get-data] {arch}: reorganize skipped: {e}")
    return n, newest


def _record(run_id: int, snap: Optional[date], rows: Optional[int], status: str,
            ms: Optional[int] = None) -> None:
    """The archive step's result on the run: date, rows, done | failed, and how long
    it took (ARCHIVE_MS: copy + clean-up, also when it failed)."""
    try:
        with get_data_engine().begin() as c:
            c.execute(text(f"""
                UPDATE {RUN_TABLE} SET ARCHIVE_DATE=:d, ARCHIVE_ROWS=:n, ARCHIVE_STATUS=:s, ARCHIVE_MS=:ms
                WHERE RUN_ID=:id
            """), {"d": snap, "n": rows, "s": status, "ms": ms, "id": run_id})
    except Exception as e:
        logger.warning(f"[get-data] run {run_id}: archive result not recorded: {e}")


def _short(e: Exception) -> str:
    s = str(e).split("\n")[0]
    m = re.search(r"\]([^\[\]]+)\s*\(\d+\)\s*\(SQL", s)      # pyodbc: keep SQL Server's own words
    return (m.group(1).strip() if m else s)[:300]


def _is_deadlock(e: Exception) -> bool:
    """SQL Server error 1205: chosen as the deadlock victim (the transaction was rolled back)."""
    s = str(e)
    return "1205" in s or "deadlock" in s.lower()


def _copy_once(job: Dict[str, Any], target: str, arch: str) -> Tuple[date, Optional[str], List[str], int]:
    """One transaction: make / align the archive table, replace the date's copy.
    (date, note, column changes, rows copied). Rolls back as a whole on error."""
    with get_data_engine().begin() as c:
        tcols = columns(c, target)
        if not tcols:
            raise GetDataError(f"{target} is not there")
        clash = [t["name"] for t in tcols if t["name"].upper() in (SNAP_COL, ARCHIVED_AT_COL)]
        if clash:
            raise GetDataError(f"{target} has a column named {clash[0]}, which the archive uses itself")
        snap, note = snapshot_date(c, target, tcols, job.get("ARCHIVE_DATE_COL"))
        changes = ensure_archive(c, arch, tcols)
        c.execute(text(f"DELETE FROM {ref(arch)} WHERE {q(SNAP_COL)} = :d {ONE_THREAD}"), {"d": snap})
        names = ", ".join(q(t["name"]) for t in tcols)
        # Times in the archive are IST (user, 2026-11-17): _GD_ARCHIVED_AT is IST now, and the
        # local table's _GD_LOADED_AT is moved +5:30 on the way in when it was written in UTC —
        # before Get Data's IST switch (ist_time STEP1); a stamp written after it is IST already.
        values = ", ".join(f"CASE WHEN {q(t['name'])} < :ist_from THEN DATEADD(MINUTE, 330, {q(t['name'])}) "
                           f"ELSE {q(t['name'])} END" if t["name"].upper() in UTC_IN_TABLE
                           else q(t["name"]) for t in tcols)
        ist_from = ist_time.switched_at(ist_time.STEP1) or NEVER
        # One thread (ONE_THREAD): on HOPC866 (MAXDOP 8, cost threshold 5) the parallel
        # INSERT … WITH (TABLOCK) into the new columnstore deadlocked its own threads on
        # ROWGROUP_FLUSH on every run of 13–16 Nov 2026 (system_health deadlock reports:
        # one spid, ecid 0–8), so no copy was ever kept. Serial, a few lakh rows take seconds.
        c.execute(text(f"""
            INSERT INTO {ref(arch)} WITH (TABLOCK) ({q(SNAP_COL)}, {q(ARCHIVED_AT_COL)}, {names})
            SELECT :d, {IST_NOW}, {values} FROM {ref(target)}
            {ONE_THREAD}
        """), {"d": snap, "ist_from": ist_from})
        rows = int(c.execute(text(f"SELECT COUNT_BIG(*) FROM {ref(arch)} WHERE {q(SNAP_COL)} = :d"),
                             {"d": snap}).scalar() or 0)
    return snap, note, changes, rows


def archive_after_run(job: Dict[str, Any], run_id: int, hb: Any = None) -> str:
    """Copy the job's local table into its archive after a successful run.
    Never raises: returns the sentence the run's message gets ('' when off)."""
    if not job.get("ARCHIVE_ON"):
        return ""
    target = job["TARGET_TABLE"]
    arch = archive_table(target)
    days = int(job.get("ARCHIVE_DAYS") or DAYS_DEFAULT)
    t0 = time.time()
    try:
        if hb is not None:
            hb.step("Archiving")
        for attempt in range(1, COPY_ATTEMPTS + 1):
            try:
                snap, note, changes, rows = _copy_once(job, target, arch)
                break
            except Exception as e:                 # the whole copy rolled back — try again
                if attempt < COPY_ATTEMPTS and _is_deadlock(e):
                    logger.warning(f"[get-data] run {run_id}: archive into {arch} was a deadlock victim "
                                   f"(try {attempt} of {COPY_ATTEMPTS}) — trying again")
                    time.sleep(DEADLOCK_WAIT_SEC * attempt)
                    continue
                raise
        removed, _ = purge(arch, days)
        ms = int((time.time() - t0) * 1000)
        _record(run_id, snap, rows, "done", ms)
        _meta_cache.pop(arch, None)
        gone = f", {removed} older date{'s' if removed != 1 else ''} removed" if removed else ""
        msg = (f"Archived as {snap:%d %b %Y}: {rows:,} rows in {arch} "
               f"(keeps {days} day{'s' if days != 1 else ''}{gone}; {ms / 1000:.0f}s).")
        if note:
            msg += f" Archive: {note}."
        if changes and not changes[0].startswith("created"):
            msg += " Archive columns: " + "; ".join(changes[:5]) + "."
        if attempt > 1:
            msg += f" Archive: copied on try {attempt} (deadlock before)."
        return msg
    except Exception as e:
        logger.warning(f"[get-data] run {run_id}: archive into {arch} failed: {e}")
        _record(run_id, None, None, "failed", int((time.time() - t0) * 1000))
        return f"Archive failed: {_short(e)} — the load itself is done."


def follow_rename(c, old_target: str, new_target: str) -> Optional[str]:
    """A job whose local table is renamed takes its archive along (when the new
    name has none yet). Returns the new archive name, or None."""
    old, new = archive_table(old_target), archive_table(new_target)
    if old == new:
        return None
    has_old = c.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": ref(old)}).scalar()
    has_new = c.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": ref(new)}).scalar()
    if not has_old or has_new:
        return None
    c.execute(text("EXEC sp_rename :o, :n"), {"o": f"dbo.{old}", "n": new})
    return new


def drop_archive(c, target: str) -> None:
    arch = archive_table(target)
    c.execute(text(f"IF OBJECT_ID(:t, 'U') IS NOT NULL DROP TABLE {ref(arch)}"), {"t": ref(arch)})


# ── reading ──────────────────────────────────────────────────────────────────
_meta_cache: Dict[str, Tuple[float, Any, Dict[str, Any]]] = {}
_meta_lock = threading.Lock()


def _sizes(c, tables: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """{NAME: {mb}} of the tables that exist; mb is None when this login may not
    read the size view (VIEW DATABASE STATE) — the archive still shows."""
    if not tables:
        return {}
    marks = ", ".join(f":t{i}" for i in range(len(tables)))
    params = {f"t{i}": t for i, t in enumerate(tables)}
    out = {r[0].upper(): {"mb": None} for r in c.execute(text(f"""
        SELECT name FROM sys.objects WHERE type = 'U' AND schema_id = SCHEMA_ID('dbo') AND name IN ({marks})
    """), params).fetchall()}
    if out:
        try:
            for name, mb in c.execute(text(f"""
                SELECT o.name, SUM(ps.reserved_page_count) * 8 / 1024.0
                FROM sys.objects o JOIN sys.dm_db_partition_stats ps ON ps.object_id = o.object_id
                WHERE o.type = 'U' AND o.schema_id = SCHEMA_ID('dbo') AND o.name IN ({marks})
                GROUP BY o.name
            """), params).fetchall():
                out[name.upper()]["mb"] = round(float(mb or 0), 1)
        except Exception as e:
            logger.debug(f"[get-data] archive sizes not readable: {e}")
    return out


def archive_jobs() -> List[Dict[str, Any]]:
    """Jobs with Keep archive or Keep change history on, or with copies / changes left from before."""
    from app.services import get_data_history as gdh     # it imports this module
    ensure_tables()
    with get_data_engine().connect() as c:
        jobs = [dict(r) for r in c.execute(text(f"""
            SELECT JOB_ID, JOB_NAME, TARGET_TABLE, LOAD_MODE, ENABLED, ARCHIVE_ON, ARCHIVE_DAYS,
                   ARCHIVE_DATE_COL, LAST_STATUS, LAST_RUN_AT, HISTORY_ON, HISTORY_DAYS
            FROM {JOB_TABLE} ORDER BY JOB_NAME
        """)).mappings().fetchall()]
        sizes = _sizes(c, [archive_table(j["TARGET_TABLE"]) for j in jobs])
        hist = gdh.summaries(c)
        out = []
        for j in jobs:
            arch = archive_table(j["TARGET_TABLE"])
            sz = sizes.get(arch.upper())
            h = hist.get(int(j["JOB_ID"]))
            if not (j["ARCHIVE_ON"] or sz or j["HISTORY_ON"] or h):
                continue
            item = {"job_id": j["JOB_ID"], "job_name": j["JOB_NAME"], "target_table": j["TARGET_TABLE"],
                    "archive_table": arch, "archive_on": bool(j["ARCHIVE_ON"]),
                    "keep_days": int(j["ARCHIVE_DAYS"] or DAYS_DEFAULT), "date_col": j["ARCHIVE_DATE_COL"],
                    "load_mode": j["LOAD_MODE"], "enabled": bool(j["ENABLED"]),
                    "exists": bool(sz), "rows": (sz or {}).get("rows"), "mb": (sz or {}).get("mb"),
                    "dates": 0, "oldest": None, "newest": None,
                    "history_on": bool(j["HISTORY_ON"]), "history_days": int(j["HISTORY_DAYS"] or gdh.DAYS_DEFAULT),
                    "changes": (h or {}).get("changes", 0), "last_change": (h or {}).get("last")}
            if sz:
                r = c.execute(text(f"SELECT COUNT(DISTINCT {q(SNAP_COL)}), MIN({q(SNAP_COL)}), "
                                   f"MAX({q(SNAP_COL)}), COUNT_BIG(*) FROM {ref(arch)}")).fetchone()
                item.update(dates=int(r[0] or 0), oldest=json_safe(r[1]), newest=json_safe(r[2]),
                            rows=int(r[3] or 0))
            out.append(item)
    return out


def date_candidates(table: str) -> List[str]:
    """Columns of a local table that can date an archive copy: date / datetime
    columns, and text columns whose name says DATE / DT."""
    with get_data_engine().connect() as c:
        cols = columns(c, table)
    return [x["name"] for x in cols if x["name"].upper() not in META_COLS and (
        kind(x) in ("date", "dt") or (kind(x) == "str" and re.search(r"DATE|(^|_)DT($|_)", x["name"], re.I)))]


def _job(job_id: int) -> Dict[str, Any]:
    ensure_tables()
    with get_data_engine().connect() as c:
        j = c.execute(text(f"""
            SELECT JOB_ID, JOB_NAME, TARGET_TABLE, KEY_COLS, APPLIED_COLUMN_MAP, ARCHIVE_ON, ARCHIVE_DAYS,
                   ARCHIVE_DATE_COL
            FROM {JOB_TABLE} WHERE JOB_ID = :id
        """), {"id": job_id}).mappings().fetchone()
    if not j:
        raise KeyError(job_id)
    return dict(j)


def _job_keys(job: Dict[str, Any]) -> List[str]:
    """The job's key columns under their local names."""
    import json
    try:
        keys = json.loads(job["KEY_COLS"]) if job.get("KEY_COLS") else []
        applied = json.loads(job["APPLIED_COLUMN_MAP"]) if job.get("APPLIED_COLUMN_MAP") else {}
    except Exception:
        return []
    up = {str(k).upper(): v for k, v in (applied or {}).items()}
    return [up.get(str(k).upper()) or str(k) for k in keys]


def defaults(cols: List[Dict[str, Any]], date_col: Optional[str], job_keys: Sequence[str],
             distinct: Dict[str, int]) -> Dict[str, List[str]]:
    """Default keys (what a row is), measures (numbers to sum) and grouping."""
    data = [c for c in cols if c["name"].upper() not in META_COLS]
    dcol = (date_col or "").upper()
    by_up = {c["name"].upper(): c["name"] for c in data}
    keys = [by_up[k.upper()] for k in job_keys if k.upper() in by_up]
    numeric = [c for c in data if kind(c) in ("int", "dec", "float")]
    keyish = {c["name"] for c in numeric if kind(c) == "int" and _KEYISH.search(c["name"])}
    if not keys:
        keys = [c["name"] for c in data
                if (kind(c) == "str" or c["name"] in keyish) and c["name"].upper() != dcol]
    measures = [c["name"] for c in numeric if c["name"] not in keys and c["name"] not in keyish][:MAX_MEASURES]
    ranked = sorted((k for k in keys if 0 < distinct.get(k, 10 ** 9) <= 2000), key=lambda k: distinct[k])
    return {"keys": keys, "measures": measures, "group_by": ranked[:2]}


def _arch_of(job_id: int) -> Tuple[Dict[str, Any], str]:
    job = _job(job_id)
    arch = archive_table(job["TARGET_TABLE"])
    with get_data_engine().connect() as c:
        if not c.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": ref(arch)}).scalar():
            raise GetDataError(f"{job['JOB_NAME']} has no archive yet — tick Keep archive on the job; "
                               f"the next successful run makes the first copy.")
    return job, arch


def meta(job_id: int) -> Dict[str, Any]:
    """The archive's columns (with kind), dates and the default keys / measures / grouping."""
    job, arch = _arch_of(job_id)
    with get_data_engine().connect() as c:
        cols = columns(c, arch)
        r = c.execute(text(f"SELECT COUNT(DISTINCT {q(SNAP_COL)}), MIN({q(SNAP_COL)}), MAX({q(SNAP_COL)}), "
                           f"COUNT_BIG(*) FROM {ref(arch)}")).fetchone()
        n_dates, oldest, newest, n_rows = int(r[0] or 0), r[1], r[2], int(r[3] or 0)
        size = _sizes(c, [arch]).get(arch.upper(), {})
        distinct: Dict[str, int] = {}
        hit = _meta_cache.get(arch)
        if hit and hit[1] == newest and time.time() - hit[0] < META_CACHE_SEC:
            distinct = hit[2]
        elif newest:
            texts = [x["name"] for x in cols if x["name"].upper() not in META_COLS
                     and kind(x) in ("str", "int")][:MAX_DISTINCT_COLS]
            if texts:
                row = c.execute(text("SELECT " + ", ".join(f"COUNT_BIG(DISTINCT {q(t)})" for t in texts)
                                     + f" FROM {ref(arch)} WHERE {q(SNAP_COL)} = :d"), {"d": newest}).fetchone()
                distinct = {t: int(v or 0) for t, v in zip(texts, row)}
            with _meta_lock:
                _meta_cache[arch] = (time.time(), newest, distinct)
    out_cols = [{"name": x["name"], "type": ddl(x), "kind": kind(x),
                 "meta": x["name"].upper() in META_COLS, "distinct": distinct.get(x["name"])} for x in cols]
    return {"job_id": job["JOB_ID"], "job_name": job["JOB_NAME"], "target_table": job["TARGET_TABLE"],
            "archive_table": arch, "archive_on": bool(job["ARCHIVE_ON"]),
            "keep_days": int(job["ARCHIVE_DAYS"] or DAYS_DEFAULT), "date_col": job["ARCHIVE_DATE_COL"],
            "dates": n_dates, "oldest": json_safe(oldest), "newest": json_safe(newest),
            "rows": n_rows, "mb": size.get("mb"), "columns": out_cols,
            "defaults": defaults(cols, job["ARCHIVE_DATE_COL"], _job_keys(job), distinct)}


def _pick(cols: List[Dict[str, Any]], names: Any, kinds: Optional[Sequence[str]] = None,
          what: str = "column") -> List[str]:
    """Validate user-chosen column names against the archive (case-insensitive)."""
    if names is None:
        return []
    if isinstance(names, str):
        names = [n for n in (x.strip() for x in names.split(",")) if n]
    by_up = {c["name"].upper(): c for c in cols if c["name"].upper() not in META_COLS}
    out = []
    for n in names:
        c = by_up.get(str(n).upper())
        if not c:
            raise GetDataError(f"{n} is not a {what} of this archive.")
        if kinds and kind(c) not in kinds:
            raise GetDataError(f"{n} is not a number, so it can't be summed.")
        if c["name"] not in out:
            out.append(c["name"])
    return out


def _date(v: Any, what: str = "date") -> date:
    try:
        return date.fromisoformat(str(v)[:10])
    except Exception:
        raise GetDataError(f"Pick a {what} (yyyy-mm-dd).")


def _sum(col: Dict[str, Any]) -> str:
    """SUM of a measure that can't overflow: ints as BIGINT."""
    return f"SUM(CAST({q(col['name'])} AS BIGINT))" if kind(col) in ("int", "bit") else f"SUM({q(col['name'])})"


def _rows(res) -> List[Dict[str, Any]]:
    return [{k: json_safe(v) for k, v in dict(r).items()} for r in res.mappings().fetchall()]


def days(job_id: int, measures: Any = None) -> Dict[str, Any]:
    """One line per archived date: rows, the measures' totals, the run that made it."""
    job, arch = _arch_of(job_id)
    with get_data_engine().connect() as c:
        cols = columns(c, arch)
        ms = _pick(cols, measures, ("int", "dec", "float"), "number column") if measures is not None else \
            defaults(cols, job["ARCHIVE_DATE_COL"], _job_keys(job), {})["measures"]
        by = {x["name"]: x for x in cols}
        sums = "".join(f", {_sum(by[m])} AS {q(m)}" for m in ms)
        run = "MAX([_GD_RUN_ID])" if "_GD_RUN_ID" in by else "CAST(NULL AS BIGINT)"
        items = _rows(c.execute(text(f"""
            SELECT {q(SNAP_COL)} AS [date], COUNT_BIG(*) AS [rows]{sums},
                   {run} AS [run_id], MAX({q(ARCHIVED_AT_COL)}) AS [archived_at]
            FROM {ref(arch)} GROUP BY {q(SNAP_COL)} ORDER BY {q(SNAP_COL)} DESC
        """)))
    for it in items:
        if it.get("archived_at"):
            it["archived_at"] = ist_iso(it["archived_at"])   # stored in IST → "…+05:30"
    return {"archive_table": arch, "measures": ms, "items": items}


def day(job_id: int, on: Any, group_by: Any = None, measures: Any = None) -> Dict[str, Any]:
    """One date: grouped (rows + totals per group) or, with no grouping, its first rows."""
    job, arch = _arch_of(job_id)
    d = _date(on)
    with get_data_engine().connect() as c:
        cols = columns(c, arch)
        by = {x["name"]: x for x in cols}
        gb = _pick(cols, group_by)
        ms = _pick(cols, measures, ("int", "dec", "float"), "number column") if measures is not None else \
            defaults(cols, job["ARCHIVE_DATE_COL"], _job_keys(job), {})["measures"]
        total = int(c.execute(text(f"SELECT COUNT_BIG(*) FROM {ref(arch)} WHERE {q(SNAP_COL)} = :d"),
                              {"d": d}).scalar() or 0)
        if gb:
            g = ", ".join(q(x) for x in gb)
            sums = "".join(f", {_sum(by[m])} AS {q(m)}" for m in ms)
            items = _rows(c.execute(text(f"""
                SELECT TOP ({MAX_GROUPS + 1}) {g}, COUNT_BIG(*) AS [_ROWS]{sums}
                FROM {ref(arch)} WHERE {q(SNAP_COL)} = :d GROUP BY {g} ORDER BY {g}
            """), {"d": d}))
            mode = "groups"
            limit = MAX_GROUPS
        else:
            data = [x["name"] for x in cols if x["name"].upper() not in META_COLS]
            sel = ", ".join(q(x) for x in data)
            items = _rows(c.execute(text(f"""
                SELECT TOP ({MAX_ROWS + 1}) {sel} FROM {ref(arch)} WHERE {q(SNAP_COL)} = :d
            """), {"d": d}))
            mode = "rows"
            limit = MAX_ROWS
    truncated = len(items) > limit
    return {"archive_table": arch, "date": d.isoformat(), "mode": mode, "group_by": gb, "measures": ms,
            "total_rows": total, "items": items[:limit], "truncated": truncated, "limit": limit}


def _compare_sql(arch_ref: str, cols: List[Dict[str, Any]], keys: List[str], ms: List[str],
                 date_col: Optional[str], da: date, db: date) -> str:
    """SELECT … INTO #gdcmp: one row per key with each side's row count, measure
    totals and a checksum of the other columns, plus _STATUS
    (NEW / GONE / CHANGED / SAME). UNION + GROUP BY, so NULL keys match.
    The dates are written in, not bound: a parameterised statement runs in its
    own scope (sp_prepexec) and its #temp table would be gone when it returns."""
    a, b = f"'{da.isoformat()}'", f"'{db.isoformat()}'"     # date objects — nothing else gets in
    by = {x["name"]: x for x in cols}
    others = [x["name"] for x in cols if x["name"].upper() not in META_COLS and x["name"] not in keys
              and x["name"] not in ms and x["name"].upper() != (date_col or "").upper()
              and kind(x) != "other"]
    k = ", ".join(q(x) for x in keys)
    cast_ms = "".join(f", CAST({q(m)} AS BIGINT) AS {q(m)}" if kind(by[m]) == "int" else f", {q(m)}" for m in ms)
    hsh = (f", CAST(BINARY_CHECKSUM({', '.join(q(o) for o in others)}) AS BIGINT) AS [_H]" if others
           else ", CAST(0 AS BIGINT) AS [_H]")
    side_sums = "".join(f", SUM(CASE WHEN [_S] = 1 THEN {q(m)} END) AS {q(m + '__A')}"
                        f", SUM(CASE WHEN [_S] = 2 THEN {q(m)} END) AS {q(m + '__B')}" for m in ms)
    differ = " OR ".join([f"ISNULL(g.{q(m + '__A')}, 0) <> ISNULL(g.{q(m + '__B')}, 0)" for m in ms]
                         + ["g.[_N_A] <> g.[_N_B]", "ISNULL(g.[_H_A], 0) <> ISNULL(g.[_H_B], 0)"])
    return f"""
        SELECT g.*, CASE WHEN g.[_N_A] IS NULL THEN 'NEW' WHEN g.[_N_B] IS NULL THEN 'GONE'
                         WHEN {differ} THEN 'CHANGED' ELSE 'SAME' END AS [_STATUS]
        INTO #gdcmp
        FROM (
            SELECT {k},
                   SUM(CASE WHEN [_S] = 1 THEN 1 END) AS [_N_A], SUM(CASE WHEN [_S] = 2 THEN 1 END) AS [_N_B]
                   {side_sums},
                   SUM(CASE WHEN [_S] = 1 THEN [_H] END) AS [_H_A], SUM(CASE WHEN [_S] = 2 THEN [_H] END) AS [_H_B]
            FROM (
                SELECT CASE WHEN {q(SNAP_COL)} = {a} THEN 1 ELSE 2 END AS [_S], {k}{cast_ms}{hsh}
                FROM {arch_ref} WHERE {q(SNAP_COL)} IN ({a}, {b})
            ) u
            GROUP BY {k}
        ) g"""


def _compare_setup(job: Dict[str, Any], cols: List[Dict[str, Any]], a: Any, b: Any, keys: Any,
                   measures: Any) -> Tuple[date, date, List[str], List[str]]:
    da, db = _date(a, "first date"), _date(b, "second date")
    if da == db:
        raise GetDataError("Pick two different dates.")
    dflt = defaults(cols, job["ARCHIVE_DATE_COL"], _job_keys(job), {})
    ks = _pick(cols, keys) if keys else dflt["keys"]
    if not ks:
        raise GetDataError("Pick the key column(s) — what makes a row the same row on both dates.")
    ms = _pick(cols, measures, ("int", "dec", "float"), "number column") if measures is not None else \
        [m for m in dflt["measures"] if m not in ks]
    ms = [m for m in ms if m not in ks]
    return da, db, ks, ms


def compare(job_id: int, a: Any, b: Any, keys: Any = None, group_by: Any = None,
            measures: Any = None) -> Dict[str, Any]:
    """Two dates by key: counts and totals per status, per group, and the
    biggest differences row by row (A = first date, B = second)."""
    job, arch = _arch_of(job_id)
    with get_data_engine().connect() as c:
        cols = columns(c, arch)
        da, db, ks, ms = _compare_setup(job, cols, a, b, keys, measures)
        gb = [g for g in _pick(cols, group_by) if g in ks]
        try:
            c.execute(text("IF OBJECT_ID('tempdb..#gdcmp') IS NOT NULL DROP TABLE #gdcmp"))
            c.execute(text(_compare_sql(ref(arch), cols, ks, ms, job["ARCHIVE_DATE_COL"], da, db)))
            msum = "".join(f", SUM({q(m + '__A')}) AS {q(m + '__A')}, SUM({q(m + '__B')}) AS {q(m + '__B')}"
                           for m in ms)
            summary = _rows(c.execute(text(f"""
                SELECT [_STATUS], COUNT_BIG(*) AS [keys], SUM(ISNULL([_N_A], 0)) AS [rows_A],
                       SUM(ISNULL([_N_B], 0)) AS [rows_B]{msum}
                FROM #gdcmp GROUP BY [_STATUS]
            """)))
            groups: List[Dict[str, Any]] = []
            if gb:
                g = ", ".join(q(x) for x in gb)
                groups = _rows(c.execute(text(f"""
                    SELECT TOP ({MAX_GROUPS + 1}) {g}, COUNT_BIG(*) AS [keys],
                        SUM(CASE WHEN [_STATUS] = 'NEW' THEN 1 ELSE 0 END) AS [new],
                        SUM(CASE WHEN [_STATUS] = 'GONE' THEN 1 ELSE 0 END) AS [gone],
                        SUM(CASE WHEN [_STATUS] = 'CHANGED' THEN 1 ELSE 0 END) AS [changed]{msum}
                    FROM #gdcmp GROUP BY {g} ORDER BY {g}
                """)))
            order = (f"ABS(ISNULL({q(ms[0] + '__B')}, 0) - ISNULL({q(ms[0] + '__A')}, 0)) DESC"
                     if ms else "[_STATUS]")
            mcols = "".join(f", {q(m + '__A')}, {q(m + '__B')}" for m in ms)
            rows = _rows(c.execute(text(f"""
                SELECT TOP ({MAX_ROWS + 1}) {', '.join(q(k) for k in ks)}, [_STATUS], [_N_A], [_N_B]{mcols}
                FROM #gdcmp WHERE [_STATUS] <> 'SAME' ORDER BY {order}
            """)))
            changed_total = sum(int(s["keys"]) for s in summary if s["_STATUS"] != "SAME")
        finally:
            c.execute(text("IF OBJECT_ID('tempdb..#gdcmp') IS NOT NULL DROP TABLE #gdcmp"))
            c.commit()
    return {"archive_table": arch, "a": da.isoformat(), "b": db.isoformat(), "keys": ks, "measures": ms,
            "group_by": gb, "summary": summary, "groups": groups[:MAX_GROUPS],
            "groups_truncated": len(groups) > MAX_GROUPS, "rows": rows[:MAX_ROWS],
            "rows_truncated": len(rows) > MAX_ROWS, "differences": changed_total}


# ── downloads ────────────────────────────────────────────────────────────────
def _write(header: List[str], rows_iter, title: str, n: int) -> Tuple[str, bytes, str]:
    """(extension, bytes, media type): Excel up to XLSX_MAX rows, else CSV."""
    if n > XLSX_MAX:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(header)
        for r in rows_iter:
            w.writerow(["" if v is None else v for v in r])
        return "csv", buf.getvalue().encode("utf-8-sig"), "text/csv"
    from openpyxl import Workbook
    wb = Workbook(write_only=True)
    ws = wb.create_sheet(title[:31])
    ws.append(header)
    for r in rows_iter:
        ws.append([float(v) if hasattr(v, "as_tuple") else v for v in r])
    out = io.BytesIO()
    wb.save(out)
    return "xlsx", out.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _stream(c, sql: str, params: Dict[str, Any], batch: int = 20000):
    res = c.execute(text(sql), params)
    while True:
        chunk = res.fetchmany(batch)
        if not chunk:
            break
        for r in chunk:
            yield tuple(r)


def export_day(job_id: int, on: Any) -> Tuple[str, bytes, str]:
    job, arch = _arch_of(job_id)
    d = _date(on)
    with get_data_engine().connect() as c:
        cols = [x["name"] for x in columns(c, arch) if x["name"].upper() not in (SNAP_COL, ARCHIVED_AT_COL)]
        n = int(c.execute(text(f"SELECT COUNT_BIG(*) FROM {ref(arch)} WHERE {q(SNAP_COL)} = :d"),
                          {"d": d}).scalar() or 0)
        if not n:
            raise GetDataError(f"{arch} has no copy for {d:%d %b %Y}.")
        ext, data, media = _write(cols, _stream(c, f"SELECT {', '.join(q(x) for x in cols)} FROM {ref(arch)} "
                                                   f"WHERE {q(SNAP_COL)} = :d", {"d": d}),
                                  f"{d:%d %b %Y}", n)
    return f"{job['TARGET_TABLE']}_{d:%Y%m%d}.{ext}", data, media


def export_compare(job_id: int, a: Any, b: Any, keys: Any = None, measures: Any = None) -> Tuple[str, bytes, str]:
    job, arch = _arch_of(job_id)
    with get_data_engine().connect() as c:
        cols = columns(c, arch)
        da, db, ks, ms = _compare_setup(job, cols, a, b, keys, measures)
        try:
            c.execute(text("IF OBJECT_ID('tempdb..#gdcmp') IS NOT NULL DROP TABLE #gdcmp"))
            c.execute(text(_compare_sql(ref(arch), cols, ks, ms, job["ARCHIVE_DATE_COL"], da, db)))
            n = int(c.execute(text("SELECT COUNT_BIG(*) FROM #gdcmp WHERE [_STATUS] <> 'SAME'")).scalar() or 0)
            header = ks + ["STATUS", f"ROWS {da:%d %b}", f"ROWS {db:%d %b}"]
            sel = [q(k) for k in ks] + ["[_STATUS]", "[_N_A]", "[_N_B]"]
            for m in ms:
                header += [f"{m} {da:%d %b}", f"{m} {db:%d %b}", f"{m} CHANGE"]
                sel += [q(m + "__A"), q(m + "__B"), f"ISNULL({q(m + '__B')}, 0) - ISNULL({q(m + '__A')}, 0)"]
            ext, data, media = _write(header, _stream(c, f"SELECT {', '.join(sel)} FROM #gdcmp "
                                                         f"WHERE [_STATUS] <> 'SAME' ORDER BY [_STATUS]", {}),
                                      "Differences", n)
        finally:
            c.execute(text("IF OBJECT_ID('tempdb..#gdcmp') IS NOT NULL DROP TABLE #gdcmp"))
            c.commit()
    return f"{job['TARGET_TABLE']}_{da:%Y%m%d}_vs_{db:%Y%m%d}.{ext}", data, media
