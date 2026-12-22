"""
Get Data — sync jobs, the run engine, and run history.

A sync job copies one Snowflake view or table into a local table in Rep_data
(GD_SF_<NAME> by default; per job the prefix can be changed or switched off,
see sanitize_target / target_status), manually, on a schedule (times in IST), or when its source changes
(get_data_watch). Every run is recorded in GD_RUN as AUTO or MANUAL with the
Snowflake row count and the rows loaded.

One run:
  1. read the source's columns and map Snowflake types to SQL Server types
     (wide VARCHARs and NUMBER(38,0) are measured first so widths are real)
  2. run the SELECT; Snowflake's row count for THAT result is SOURCE_ROWS
  3. stream it in batches into <table>__STG
  4. verify: rows in the stage table must equal SOURCE_ROWS, else the run
     fails and the live table is left untouched
  5. apply — replace: swap the stage table in (one transaction, readers never
     see a half-loaded table) · incremental: MERGE on the key columns ·
     append: INSERT the batch
  6. record counts, the Snowflake query id, and the new watermark

A job runs at most once at a time (GD_JOB.LOCK_RUN_ID + heartbeat), across all
uvicorn workers.

Stop: stop_run() marks GD_RUN.STOP_REQUESTED_AT. The worker running it (any
uvicorn worker — its heartbeat polls the row every few seconds) cancels the
Snowflake query, kills bcp, drops the stage table and records the run as
'stopped'. Before the apply step the live table is untouched, so a stopped run
changes nothing; once the swap / MERGE / INSERT has begun the run finishes.
Spec: frontend/public/docs/manual/get_data.md.
"""
import json
import math
import re
import threading
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.core import ist_time
from app.core.ist_time import STEP1
from app.database.session import get_data_engine
from app.services import get_data_archive as gda
from app.services import get_data_bulk as gdb
from app.services import get_data_history as gdh
from app.services import get_data_notify as gdn
from app.services import get_data_snowflake as gsf
from app.services import get_data_view_guard as gvg
from app.services import get_data_watch as gw
from app.services import job_queue
from app.services.get_data_schema import ensure_tables, JOB_TABLE, RUN_TABLE, SETTING_TABLE
from app.services.get_data_snowflake import GetDataError
from app.services.report_scheduler_service import compute_next_run

IST = timedelta(hours=5, minutes=30)
TARGET_PREFIX = "GD_SF_"          # built-in default; GD_SETTING.DEFAULT_PREFIX overrides
PREFIX_MAX = 30
PREFIX_CACHE_SEC = 30             # other servers see a changed default within this
# Tables a job may never load into: the module's own bookkeeping (Get Data and
# SAP Pull) — and anything starting ARS_, which belongs to the ARS app itself.
RESERVED_TABLES = ("GD_VIEW", "GD_VIEW_VERSION", "GD_JOB", "GD_RUN", "GD_SETTING",
                   "GD_FAIL_REVIEW", "GD_FAIL_REVIEW_LOG", "GD_CHANGE_LOG", "SAP_PULL_DEF", "SAP_PULL_RUN")
RESERVED_PREFIXES = ("ARS_",)
VALID_MODES = ("replace", "incremental", "append")
VALID_LOADERS = ("bulk", "classic")
VALID_TRIGGERS = ("manual", "schedule", "on_change")
VALID_FREQ = ("daily", "weekly", "monthly", "every_n_hours")
FETCH_BATCH = 20000
LOCK_STALE_MIN = 10
HEARTBEAT_SEC = 30
STOP_POLL_SEC = 3          # how often a running run looks for a Stop request
STOP_ORPHAN_SEC = 180      # a run asked to stop with no heartbeat this long is closed
MODE_LABEL = {"replace": "full replace", "incremental": "incremental", "append": "append"}


class AlreadyRunning(GetDataError):
    def __init__(self, message: str, run_id: Optional[int] = None):
        super().__init__(message)
        self.run_id = run_id


class RunStopped(GetDataError):
    """Raised inside a run once someone pressed Stop."""


# ── Small helpers ────────────────────────────────────────────────────────────
PART = STEP1      # Get Data times: UTC until the IST switch, IST after (ist_time, Time Standard (IST).md)


def _db_now() -> str:
    """The SQL clock Get Data writes and compares with: SYSDATETIME() (IST) once
    switched, the old UTC clock before."""
    return ist_time.db_now(PART)


def _now() -> datetime:
    """SQL Server's clock, on Get Data's stored clock (IST once switched). Every due /
    stale check runs in SQL against the same clock, so times computed here must come
    from it. The app server (HOPC575) and SQL Server (HOPC866) were 295 s apart on
    2026-09-30, which fired schedules early and re-fired them every tick."""
    with get_data_engine().connect() as c:
        return c.execute(text(f"SELECT {_db_now()}")).scalar().replace(microsecond=0)


def _iso(v: Any) -> Any:
    """Stored datetimes go out as zoned IST ISO (+05:30), whichever clock they were stored in."""
    if isinstance(v, datetime):
        return ist_time.stamp_iso(v.replace(microsecond=0), PART)
    return v


def _row(r) -> Dict[str, Any]:
    d = {k: _iso(v) for k, v in dict(r).items()}
    for jk in ("KEY_COLS", "SCHEDULE_CONFIG", "COLUMN_MAP", "APPLIED_COLUMN_MAP", "WATCH_CONFIG", "HISTORY_SKIP"):
        if isinstance(d.get(jk), str) and d[jk]:
            try:
                d[jk] = json.loads(d[jk])
            except Exception:
                pass
    return d


def _fmt_dur(ms: int) -> str:
    s = int(round(ms / 1000))            # rounded, as the screens show it (gdUtils fmtDur)
    return f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s"


# Runs before 19-Nov-2026 kept the archive step's seconds only in the message:
# "Archived as 19 Nov 2026: 38,902,700 rows in ET_STORE_STOCK__ARCH (keeps 10 days; 283s)."
_ARCH_SEC = re.compile(r"Archived as [^:]+:.*?\(keeps [^;()]*; (\d+)s\)")


def run_times(total_ms: Any, archive_ms: Any = None, wait_ms: Any = None,
              archive_status: Optional[str] = None, message: Optional[str] = None) -> Dict[str, Optional[int]]:
    """Where a run's time went (user, 2026-11-19: Get Data and archive time separate).
    TOTAL_MS = the whole run (GD_RUN.DURATION_MS); WAIT_MS = queued for a free run slot;
    ARCHIVE_MS = the archive step (copy + clean-up); LOAD_MS = Get Data's own time, the rest.
    All None while the run has no duration yet (running)."""
    if total_ms is None:
        return {"TOTAL_MS": None, "LOAD_MS": None, "ARCHIVE_MS": None, "WAIT_MS": None}
    total = int(total_ms)
    arch = int(archive_ms) if archive_ms is not None else None
    if arch is None and archive_status == "done" and message:
        m = _ARCH_SEC.search(message)
        arch = int(m.group(1)) * 1000 if m else None
    wait = int(wait_ms) if wait_ms else None           # 0 = no wait: not worth a mention
    load = max(0, total - (wait or 0) - (arch or 0))
    return {"TOTAL_MS": total, "LOAD_MS": load, "ARCHIVE_MS": arch, "WAIT_MS": wait}


def _took(times: Dict[str, Optional[int]]) -> str:
    """'Took 10m 41s: Get Data 5m 58s, archive 4m 43s.' — the split only when there is one."""
    parts = []
    if times.get("WAIT_MS") and times["WAIT_MS"] >= 1000:
        parts.append(f"waited {_fmt_dur(times['WAIT_MS'])} for a free slot")
    if times.get("ARCHIVE_MS") is not None:
        parts.append(f"Get Data {_fmt_dur(times['LOAD_MS'])}")
        parts.append(f"archive {_fmt_dur(times['ARCHIVE_MS'])}")
    elif parts:
        parts.append(f"Get Data {_fmt_dur(times['LOAD_MS'])}")
    return f"Took {_fmt_dur(times['TOTAL_MS'])}" + (": " + ", ".join(parts) if parts else "") + "."


def _ist_label(dt: Optional[datetime]) -> str:
    """A stored time as 'dd Mon HH:MM IST' for messages."""
    return (dt + ist_time.stored_offset(PART)).strftime("%d %b %H:%M IST") if dt else "—"


_prefix_cache: Dict[str, Any] = {"at": 0.0, "value": None}


def _read_setting(key: str) -> Optional[Dict[str, Any]]:
    ensure_tables()
    with get_data_engine().connect() as c:
        r = c.execute(text(f"""
            SELECT SETTING_VALUE, UPDATED_BY, UPDATED_AT FROM {SETTING_TABLE} WHERE SETTING_KEY = :k
        """), {"k": key}).mappings().fetchone()
    return dict(r) if r else None


def default_prefix() -> str:
    """The prefix a new job starts with: GD_SETTING.DEFAULT_PREFIX (set on the Sync
    Jobs page, shared by every server), else GD_SF_. Cached for 30 s; a bad or
    unreadable value falls back to GD_SF_ rather than breaking the page."""
    now = time.time()
    if _prefix_cache["value"] and now - _prefix_cache["at"] < PREFIX_CACHE_SEC:
        return _prefix_cache["value"]
    try:
        r = _read_setting("DEFAULT_PREFIX")
        val = clean_prefix(r["SETTING_VALUE"]) if r and r.get("SETTING_VALUE") else TARGET_PREFIX
    except Exception as e:
        logger.warning(f"[get-data] default prefix not read, using {TARGET_PREFIX}: {e}")
        val = TARGET_PREFIX
    _prefix_cache.update(at=now, value=val)
    return val


def module_settings() -> Dict[str, Any]:
    """Get Data settings for the page: the default prefix and who set it, and who
    gets a mail when a run fails (get_data_notify)."""
    r = None
    try:
        r = _read_setting("DEFAULT_PREFIX")
    except Exception as e:
        logger.warning(f"[get-data] settings not read: {e}")
    _prefix_cache["at"] = 0.0                     # the page shows the stored value now
    return {"default_prefix": default_prefix(), "builtin_prefix": TARGET_PREFIX,
            "updated_by": (r or {}).get("UPDATED_BY"), "updated_at": _iso((r or {}).get("UPDATED_AT")),
            **gdn.settings_view()}


def save_default_prefix(prefix: Any, user: str) -> Dict[str, Any]:
    """Change the prefix NEW jobs start with. Existing jobs keep their own."""
    p = clean_prefix(prefix)
    ensure_tables()
    with get_data_engine().begin() as c:
        c.execute(text(f"""
            MERGE {SETTING_TABLE} AS t
            USING (SELECT CAST(:k AS NVARCHAR(64)) AS SETTING_KEY) AS s ON t.SETTING_KEY = s.SETTING_KEY
            WHEN MATCHED THEN UPDATE SET SETTING_VALUE = :v, UPDATED_BY = :u, UPDATED_AT = {_db_now()}
            WHEN NOT MATCHED THEN INSERT (SETTING_KEY, SETTING_VALUE, UPDATED_BY, UPDATED_AT)
                VALUES (:k, :v, :u, {_db_now()});
        """), {"k": "DEFAULT_PREFIX", "v": p, "u": user})
    _prefix_cache.update(at=0.0, value=None)
    logger.info(f"[get-data] default prefix for new jobs set to {p} by {user}")
    return module_settings()


def clean_prefix(prefix: Any) -> str:
    """A job's table prefix: letters, digits and _, starting with a letter, ≤ 30."""
    s = re.sub(r"[^A-Za-z0-9_]", "_", str(prefix or "").strip()).upper()
    if not s:
        raise GetDataError("Type a prefix, or untick 'Add prefix'.")
    if not re.match(r"^[A-Z][A-Z0-9_]*$", s):
        raise GetDataError("Prefix must start with a letter (letters, digits and _ only).")
    if len(s) > PREFIX_MAX:
        raise GetDataError(f"Prefix is too long ({PREFIX_MAX} characters at most).")
    for p in RESERVED_PREFIXES:
        if s.startswith(p):
            raise GetDataError(f"Prefix can't start with {p} — {p} tables belong to the ARS app.")
    return s


def sanitize_target(name: Any, use_prefix: bool = True, prefix: Any = TARGET_PREFIX) -> str:
    """The local table a job loads. With use_prefix the prefix is added when the
    name doesn't already start with it; without it the name is used as typed
    (upper-cased, other characters turned into _)."""
    s = re.sub(r"[^A-Za-z0-9_]", "_", str(name or "").strip()).upper().strip("_")
    if not s:
        raise GetDataError("Local table name is required.")
    if use_prefix:
        p = clean_prefix(prefix)
        if not s.startswith(p):
            s = p + s
    if not s[0].isalpha():
        raise GetDataError("Local table name must start with a letter.")
    if s.endswith("__STG") or s.endswith("__OLD"):
        raise GetDataError("Local table names may not end in __STG or __OLD (used during loads).")
    if s.endswith(gda.ARCH_SUFFIX):
        raise GetDataError(f"Local table names may not end in {gda.ARCH_SUFFIX} (used for a job's archive).")
    if len(s) > 100:
        raise GetDataError("Local table name is too long (100 characters at most).")
    if s in RESERVED_TABLES:
        raise GetDataError(f"{s} is one of Get Data's own tables — pick another name.")
    for p in RESERVED_PREFIXES:
        if s.startswith(p):
            raise GetDataError(f"{s}: tables starting {p} belong to the ARS app — pick another name.")
    return s


def target_status(target: str, job_id: Optional[int] = None) -> Dict[str, Any]:
    """What loading `target` would do to whatever is there now.

    state: new    — nothing by that name; the first run creates it
           own    — this job already loads it
           reuse  — a table Get Data made before (has _GD_RUN_ID), no job loads it now
           exists — a table Get Data did NOT make; the job may take it over only
                    with replace_existing (needs_confirm)
           taken  — another Get Data job or a SAP pull loads it      (refused)
           blocked — not a table, or other objects pin it          (refused)
    """
    out: Dict[str, Any] = {"table": target, "state": "new", "rows": None,
                           "needs_confirm": False, "ok": True}
    with get_data_engine().connect() as c:
        clash = c.execute(text(f"""
            SELECT JOB_NAME FROM {JOB_TABLE}
            WHERE TARGET_TABLE = :t AND (:id IS NULL OR JOB_ID <> :id)
        """), {"t": target, "id": job_id}).scalar()
        if clash:
            out.update(state="taken", ok=False,
                       message=f"{target} is already loaded by job '{clash}'. Each local table has one job.")
            return out
        if c.execute(text("SELECT OBJECT_ID('dbo.SAP_PULL_DEF','U')")).scalar():
            pull = c.execute(text("SELECT TOP 1 NAME FROM dbo.SAP_PULL_DEF WHERE TARGET_TABLE = :t"),
                             {"t": target}).scalar()
            if pull:
                out.update(state="taken", ok=False,
                           message=f"{target} is loaded by the SAP pull '{pull}' — pick another name.")
                return out
        own = job_id is not None and bool(c.execute(text(f"""
            SELECT 1 FROM {JOB_TABLE} WHERE JOB_ID = :id AND TARGET_TABLE = :t
        """), {"t": target, "id": job_id}).scalar())
        o = c.execute(text("""
            SELECT o.type, o.type_desc,
                (SELECT SUM(p.rows) FROM sys.partitions p
                  WHERE p.object_id = o.object_id AND p.index_id IN (0, 1)) AS row_count,
                (SELECT COUNT(*) FROM sys.foreign_keys f
                  WHERE f.referenced_object_id = o.object_id AND f.parent_object_id <> o.object_id) AS fk_in,
                (SELECT COUNT(*) FROM sys.sql_expression_dependencies d
                  WHERE d.referenced_id = o.object_id AND d.is_schema_bound_reference = 1) AS bound,
                (SELECT COUNT(*) FROM sys.indexes i
                  WHERE i.object_id = o.object_id AND i.index_id > 0) AS idx,
                (SELECT COUNT(*) FROM sys.triggers t WHERE t.parent_id = o.object_id) AS trg,
                COL_LENGTH('dbo.' + QUOTENAME(o.name), '_GD_RUN_ID') AS gd_col
            FROM sys.objects o
            WHERE o.object_id = OBJECT_ID('dbo.' + QUOTENAME(:t))
        """), {"t": target}).mappings().fetchone()
    if not o:
        out["message"] = (f"{target} doesn't exist yet — the first run creates it."
                          if not own else f"{target} doesn't exist yet — the next run creates it.")
        return out
    if str(o["type"]).strip() != "U":
        out.update(state="blocked", ok=False,
                   message=f"{target} already exists as a {str(o['type_desc']).replace('_', ' ').lower()}, "
                           f"not a table — pick another name.")
        return out
    rows = int(o["row_count"] or 0)
    out["rows"] = rows
    if own:
        out.update(state="own", message=f"This job already loads {target} ({rows:,} rows).")
        return out
    if o["fk_in"] or o["bound"]:
        why = (f"{o['fk_in']} foreign key(s) point at it" if o["fk_in"] else
               f"{o['bound']} schema-bound object(s) depend on it")
        out.update(state="blocked", ok=False,
                   message=f"{target} can't be loaded by Get Data: {why}, so its copy can't be swapped. "
                           f"Pick another name.")
        return out
    if o["gd_col"] is not None:
        out.update(state="reuse",
                   message=f"{target} ({rows:,} rows) was loaded by Get Data before and no job loads it now — "
                           f"this job takes it over.")
        return out
    extras = []
    if o["idx"]:
        extras.append(f"{o['idx']} index(es)")
    if o["trg"]:
        extras.append(f"{o['trg']} trigger(s)")
    out.update(
        state="exists", needs_confirm=True,
        idx=int(o["idx"] or 0), triggers=int(o["trg"] or 0),
        message=(f"{target} already exists ({rows:,} rows) and was not made by Get Data — another load, "
                 f"upload or the app may fill it. Full replace swaps in Snowflake's copy on the first run: "
                 f"its columns take Snowflake's types and its "
                 f"{', '.join(extras) + ' and ' if extras else ''}permissions go. Incremental / append keep "
                 f"its rows but add the _GD_RUN_ID / _GD_LOADED_AT columns and may widen columns."))
    return out


def next_run_utc(trigger: str, cfg: Optional[Dict[str, Any]],
                 now_utc: Optional[datetime] = None) -> Optional[datetime]:
    """Schedule times are IST wall-clock; NEXT_RUN_AT is stored on Get Data's clock
    (IST once switched, UTC before — IST has no daylight saving, so a fixed +05:30
    is exact). The name stays for callers. For an on_change job the schedule is its
    daily safety run."""
    if trigger not in ("schedule", "on_change") or not isinstance(cfg, dict):
        return None
    off = ist_time.stored_offset(PART)
    now_ist = (now_utc or _now()) + off
    nxt = compute_next_run(cfg, now=now_ist)
    return (nxt - off).replace(microsecond=0) if nxt else None


def _json_list(v: Any) -> List[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = [x for x in re.split(r"[,\s]+", v) if x]
    return [str(x).strip().strip('"').upper() for x in v if str(x).strip()]


def _validate_schedule(cfg: Any) -> Dict[str, Any]:
    if not isinstance(cfg, dict):
        raise GetDataError("A scheduled job needs a schedule.")
    freq = str(cfg.get("freq") or "daily").lower()
    if freq not in VALID_FREQ:
        raise GetDataError(f"Unknown frequency '{freq}'.")
    out: Dict[str, Any] = {"freq": freq}
    if freq == "every_n_hours":
        n = int(cfg.get("every_n_hours") or 0)
        if not 1 <= n <= 24:
            raise GetDataError("Every N hours must be between 1 and 24.")
        out["every_n_hours"] = n
        if cfg.get("start") and cfg.get("end"):
            out["start"], out["end"] = str(cfg["start"]), str(cfg["end"])
        return out
    times = cfg.get("times") or []
    if isinstance(times, str):
        times = [t for t in re.split(r"[,\s]+", times) if t]
    clean = []
    for t in times:
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(t).strip())
        if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
            raise GetDataError(f"'{t}' is not a valid time — use HH:MM (24-hour, IST).")
        clean.append(f"{int(m.group(1)):02d}:{m.group(2)}")
    if not clean:
        raise GetDataError("Add at least one run time (HH:MM, IST).")
    out["times"] = sorted(set(clean))
    if freq == "weekly":
        wds = sorted({int(w) % 7 for w in (cfg.get("weekdays") or [])})
        if not wds:
            raise GetDataError("Pick at least one weekday.")
        out["weekdays"] = wds
    if freq == "monthly":
        days = sorted({int(d) for d in (cfg.get("days") or []) if 1 <= int(d) <= 31})
        if not days:
            raise GetDataError("Pick at least one day of the month (1–31).")
        out["days"] = days
    return out


# ── Job CRUD ─────────────────────────────────────────────────────────────────
_JOB_COLS = """j.JOB_ID, j.JOB_NAME, j.DESCRIPTION, j.SOURCE_TYPE, j.SOURCE_OBJECT, j.TARGET_TABLE,
    j.LOAD_MODE, j.LOADER_PREF, j.ALLOW_EMPTY, j.COLUMN_MAP, j.APPLIED_COLUMN_MAP,
    j.KEY_COLS, j.WATERMARK_COL, j.WATERMARK_VALUE, j.TRIGGER_TYPE,
    j.SCHEDULE_CONFIG, j.RETRY_ON_FAIL, j.RETRY_DELAY_MIN, j.ENABLED, j.NEXT_RUN_AT,
    j.RETRY_AT, j.LOCK_RUN_ID, j.LOCK_HEARTBEAT, j.LAST_RUN_ID, j.LAST_RUN_AT,
    j.LAST_STATUS, j.LAST_ROWS, j.LAST_MESSAGE, j.CREATED_BY, j.CREATED_AT,
    j.UPDATED_BY, j.UPDATED_AT,
    j.WATCH_CONFIG, j.NEXT_CHECK_AT, j.CHANGE_TOKEN, j.CHANGE_AT, j.CHANGE_TABLE, j.SYNCED_TOKEN,
    j.CHECKED_AT, j.CHECK_STATE, j.CHECK_MESSAGE,
    j.USE_PREFIX, j.TARGET_PREFIX, j.TARGET_ADOPTED,
    j.ARCHIVE_ON, j.ARCHIVE_DAYS, j.ARCHIVE_DATE_COL, j.CATEGORY,
    j.HISTORY_ON, j.HISTORY_DAYS, j.HISTORY_SKIP,
    r.STEP AS RUN_STEP, r.SOURCE_ROWS AS RUN_SOURCE_ROWS, r.ROWS_LOADED AS RUN_ROWS_LOADED,
    r.STARTED_AT AS RUN_STARTED_AT, r.RUN_TYPE AS RUN_RUN_TYPE,
    r.STOP_REQUESTED_AT AS RUN_STOP_REQUESTED_AT, r.STOP_REQUESTED_BY AS RUN_STOP_REQUESTED_BY,
    lr.DURATION_MS AS LR_DURATION_MS, lr.ARCHIVE_MS AS LR_ARCHIVE_MS, lr.WAIT_MS AS LR_WAIT_MS,
    lr.ARCHIVE_STATUS AS LR_ARCHIVE_STATUS, lr.MESSAGE AS LR_MESSAGE"""
# r = the run going on now (if any); lr = the job's last run, for where its time went
_JOB_FROM = f"""{JOB_TABLE} j
    LEFT JOIN {RUN_TABLE} r ON r.RUN_ID = j.LOCK_RUN_ID AND r.STATUS = 'running'
    LEFT JOIN {RUN_TABLE} lr ON lr.RUN_ID = j.LAST_RUN_ID"""


def _job_row(r) -> Dict[str, Any]:
    """A job for the API: LAST_TOTAL_MS / LAST_LOAD_MS / LAST_ARCHIVE_MS / LAST_WAIT_MS =
    where the last finished run's time went (run_times), LAST_ARCHIVE_STATUS its archive step."""
    d = _row(r)
    t = run_times(d.pop("LR_DURATION_MS", None), d.pop("LR_ARCHIVE_MS", None), d.pop("LR_WAIT_MS", None),
                  d.get("LR_ARCHIVE_STATUS"), d.pop("LR_MESSAGE", None))
    d["LAST_ARCHIVE_STATUS"] = d.pop("LR_ARCHIVE_STATUS", None)
    d.update({f"LAST_{k}": v for k, v in t.items()})
    return d


def list_jobs() -> List[Dict[str, Any]]:
    ensure_tables()
    with get_data_engine().connect() as c:
        rows = c.execute(text(f"""
            SELECT {_JOB_COLS} FROM {_JOB_FROM}
            ORDER BY j.JOB_NAME
        """)).mappings().fetchall()
    return [_job_row(r) for r in rows]


def get_job(job_id: int, raw: bool = False) -> Optional[Dict[str, Any]]:
    ensure_tables()
    with get_data_engine().connect() as c:
        r = c.execute(text(f"""
            SELECT {_JOB_COLS} FROM {_JOB_FROM}
            WHERE j.JOB_ID = :id
        """), {"id": job_id}).mappings().fetchone()
    if not r:
        return None
    if raw:
        d = dict(r)
        d["KEY_COLS"] = json.loads(d["KEY_COLS"]) if d.get("KEY_COLS") else []
        d["SCHEDULE_CONFIG"] = json.loads(d["SCHEDULE_CONFIG"]) if d.get("SCHEDULE_CONFIG") else None
        d["COLUMN_MAP"] = json.loads(d["COLUMN_MAP"]) if d.get("COLUMN_MAP") else None
        d["APPLIED_COLUMN_MAP"] = json.loads(d["APPLIED_COLUMN_MAP"]) if d.get("APPLIED_COLUMN_MAP") else None
        d["WATCH_CONFIG"] = json.loads(d["WATCH_CONFIG"]) if d.get("WATCH_CONFIG") else None
        d["HISTORY_SKIP"] = json.loads(d["HISTORY_SKIP"]) if d.get("HISTORY_SKIP") else []
        return d
    return _job_row(r)


CATEGORY_MAX = 60


def clean_category(raw: Any, c=None) -> Optional[str]:
    """A job's category (user, 2026-11-19: group the jobs to manage them): free text,
    blank = none. One spelling per category — 'stock' joins an existing 'Stock'."""
    cat = " ".join(str(raw or "").split())
    if not cat:
        return None
    if len(cat) > CATEGORY_MAX:
        raise GetDataError(f"Category is too long ({CATEGORY_MAX} characters at most).")
    if any(ord(ch) < 32 for ch in cat):
        raise GetDataError("Category: use plain text.")

    def same(conn):
        return conn.execute(text(f"SELECT TOP 1 CATEGORY FROM {JOB_TABLE} WHERE UPPER(CATEGORY) = UPPER(:c) "
                                 f"ORDER BY CATEGORY"), {"c": cat}).scalar()
    if c is not None:
        hit = same(c)
    else:
        with get_data_engine().connect() as conn:
            hit = same(conn)
    return hit or cat


def categories() -> List[Dict[str, Any]]:
    """[{category, jobs}] — every category in use (None = jobs without one)."""
    ensure_tables()
    with get_data_engine().connect() as c:
        rows = c.execute(text(f"SELECT CATEGORY, COUNT(*) FROM {JOB_TABLE} GROUP BY CATEGORY "
                              f"ORDER BY CASE WHEN CATEGORY IS NULL THEN 1 ELSE 0 END, CATEGORY")).fetchall()
    return [{"category": r[0], "jobs": int(r[1])} for r in rows]


def set_category(job_id: int, category: Any, user: str) -> Dict[str, Any]:
    """Move one job to a category (blank = none) without opening the whole job."""
    ensure_tables()
    with get_data_engine().begin() as c:
        cat = clean_category(category, c)
        n = c.execute(text(f"UPDATE {JOB_TABLE} SET CATEGORY=:cat, UPDATED_BY=:u, UPDATED_AT={_db_now()} "
                           f"WHERE JOB_ID=:id"), {"cat": cat, "u": user, "id": job_id}).rowcount
    if not n:
        raise KeyError(job_id)
    return get_job(job_id)


def rename_category(old: Any, new: Any, user: str) -> Dict[str, Any]:
    """Rename a category on every job in it; a new name that exists already merges the
    two; a blank new name takes the jobs out of the category."""
    ensure_tables()
    src = " ".join(str(old or "").split())
    if not src:
        raise GetDataError("Pick the category to rename.")
    with get_data_engine().begin() as c:
        dst = clean_category(new, c)
        if dst and dst.upper() == src.upper():
            dst = " ".join(str(new).split())          # only the spelling changes
        n = c.execute(text(f"UPDATE {JOB_TABLE} SET CATEGORY=:dst, UPDATED_BY=:u, UPDATED_AT={_db_now()} "
                           f"WHERE UPPER(CATEGORY) = UPPER(:src)"), {"dst": dst, "src": src, "u": user}).rowcount
    logger.info(f"[get-data] category '{src}' → '{dst or '(none)'}' on {n} job(s) by {user}")
    return {"from": src, "to": dst, "jobs": int(n or 0)}


def _clean_payload(p: Dict[str, Any], job_id: Optional[int]) -> Dict[str, Any]:
    name = str(p.get("job_name") or "").strip()
    if not name:
        raise GetDataError("Job name is required.")
    if len(name) > 200:
        raise GetDataError("Job name is too long (200 characters at most).")
    source = gsf.normalize_object(p.get("source_object"))
    use_prefix = p.get("use_prefix", True) is not False
    # The prefix is remembered even while it's switched off, so ticking it again
    # brings it back; a blank one falls back to the default.
    prefix = clean_prefix(p.get("target_prefix") or default_prefix()) if use_prefix else (
        _soft_prefix(p.get("target_prefix")))
    target = sanitize_target(p.get("target_table"), use_prefix, prefix)
    mode = str(p.get("load_mode") or "replace").lower()
    if mode not in VALID_MODES:
        raise GetDataError(f"Load mode must be one of {', '.join(VALID_MODES)}.")
    keys = _json_list(p.get("key_cols"))
    wm = str(p.get("watermark_col") or "").strip().strip('"').upper() or None
    if mode == "incremental" and (not keys or not wm):
        raise GetDataError("Incremental loads need key column(s) and a watermark column.")
    if mode != "incremental":
        wm = None
    trig = str(p.get("trigger_type") or "manual").lower()
    if trig not in VALID_TRIGGERS:
        raise GetDataError("Trigger must be manual, schedule or on_change.")
    watch = gw.clean_watch_config(p.get("watch_config")) if trig == "on_change" else None
    if trig == "schedule":
        sched = _validate_schedule(p.get("schedule_config"))
    else:
        sched = gw.safety_schedule(watch) if watch else None   # on_change: the safety run
    delay = int(p.get("retry_delay_min") or 15)
    if not 5 <= delay <= 240:
        raise GetDataError("Retry delay must be between 5 and 240 minutes.")
    loader = str(p.get("loader") or "bulk").lower()
    if loader not in VALID_LOADERS:
        raise GetDataError("Loader must be bulk or classic.")
    cmap = _clean_column_map(p.get("column_map"), keys, wm)

    # The control is here, not in the form: a table Get Data didn't make is
    # taken over only when the user ticked "Replace this existing table".
    st = target_status(target, job_id)
    if not st["ok"]:
        raise GetDataError(st["message"])
    if st["needs_confirm"] and not p.get("replace_existing"):
        raise GetDataError(st["message"] + " Tick 'Replace this existing table' to go ahead.")

    enabled = bool(p.get("enabled", True))
    return {
        "name": name, "desc": (str(p.get("description") or "").strip() or None),
        "src": source, "tgt": target, "mode": mode,
        "keys": json.dumps(keys) if keys else None, "wm": wm,
        "trig": trig, "sched": json.dumps(sched) if sched else None,
        "retry": 1 if p.get("retry_on_fail", True) else 0, "delay": delay,
        "en": 1 if enabled else 0,
        "next": next_run_utc(trig, sched) if enabled else None,
        "loader": loader, "allow_empty": 1 if p.get("allow_empty") else 0,
        "cmap": json.dumps(cmap) if cmap else None,
        "watch": json.dumps(watch) if watch else None,
        "use_prefix": 1 if use_prefix else 0, "prefix": prefix,
        # 1 = the job took over a table it didn't make (state 'exists');
        # 'own' keeps whatever the job had (update_job).
        "adopted": 1 if st["state"] == "exists" else 0, "target_state": st["state"],
        "cat": clean_category(p.get("category")),
        **gda.clean_settings(p),           # arch_on, arch_days, arch_col
        **gdh.clean_settings(p, mode, keys),   # hist_on, hist_days, hist_skip
    }


def _check_history_key(v: Dict[str, Any], cur: Optional[Dict[str, Any]] = None) -> None:
    """Keep change history switched on, or its key / table changed: the key must be one row each in the
    table there is now (get_data_history.check_keys). An unchanged job is saved without that read."""
    if not v["hist_on"]:
        return
    keys = json.loads(v["keys"])
    if (cur and cur.get("HISTORY_ON") and cur["TARGET_TABLE"] == v["tgt"]
            and [k.upper() for k in cur["KEY_COLS"]] == [k.upper() for k in keys]):
        return
    gdh.check_keys(v["tgt"], gdh.local_keys({"KEY_COLS": keys, "COLUMN_MAP": v["cmap"]}))


def _soft_prefix(raw: Any) -> str:
    """The remembered prefix of a job saved without one: kept when it's valid,
    else the default — it isn't used, so a bad value shouldn't block the save."""
    try:
        return clean_prefix(raw) if raw else default_prefix()
    except GetDataError:
        return default_prefix()


_LOCAL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,119}$")


def _clean_column_map(raw: Any, keys: List[str], wm: Optional[str]) -> Optional[List[Dict[str, Any]]]:
    """Validate the job's column mapping: [{source, name, load}, ...].
    Returns None when it changes nothing (every column loaded under its own
    name), so an untouched form stores no mapping at all."""
    if not raw:
        return None
    if not isinstance(raw, list):
        raise GetDataError("Columns: the mapping must be a list.")
    out: List[Dict[str, Any]] = []
    seen_src, seen_name, errs = set(), {}, []
    for e in raw:
        if not isinstance(e, dict):
            continue
        src = str(e.get("source") or "").strip()
        if not src:
            continue
        if src.upper() in seen_src:
            errs.append(f"{src} is listed twice")
            continue
        seen_src.add(src.upper())
        load = e.get("load", True) is not False
        name = str(e.get("name") or "").strip() or src
        if load:
            if not _LOCAL_NAME.match(name):
                errs.append(f"'{name}' for {src} — use letters, digits and _, starting with a letter")
            elif name.upper() in seen_name:
                errs.append(f"'{name}' is used for both {seen_name[name.upper()]} and {src}")
            else:
                seen_name[name.upper()] = src
        out.append({"source": src, "name": name, "load": load})
    protected = {k.upper() for k in keys} | ({wm.upper()} if wm else set())
    blocked = [e["source"] for e in out if not e["load"] and e["source"].upper() in protected]
    if blocked:
        errs.append("key and watermark columns can't be skipped: " + ", ".join(blocked))
    if out and not any(e["load"] for e in out):
        errs.append("at least one column must be loaded")
    if errs:
        raise GetDataError("Columns: " + "; ".join(errs[:5]) + ".")
    if all(e["load"] and e["name"] == e["source"] for e in out):
        return None
    return out


def _apply_column_map(metas: List[Dict[str, Any]], cmap: Optional[List[Dict[str, Any]]],
                      applied: Optional[Dict[str, str]] = None):
    """(loaded metas, {source: local name} for renamed ones, notes). Columns the
    mapping doesn't list load under their own name, so nothing goes missing
    silently. A column is reported as new only if the last good run didn't
    load it either (`applied`), so a short mapping doesn't flag old columns."""
    if not cmap:
        return metas, {}, []
    by_src = {e["source"].upper(): e for e in cmap}
    known = {str(k).upper() for k in (applied or {})}
    loaded, rename, new_cols = [], {}, []
    for m in metas:
        e = by_src.get(str(m["name"]).upper())
        if e is None:
            if known and str(m["name"]).upper() not in known:
                new_cols.append(m["name"])
            loaded.append(m)
        elif e.get("load", True) is not False:
            loaded.append(m)
            if e["name"] != m["name"]:
                rename[m["name"]] = e["name"]
    present = {str(m["name"]).upper() for m in metas}
    gone = [e["source"] for e in cmap if e["source"].upper() not in present]
    notes = []
    if new_cols:
        notes.append("not in the job's Columns list, loaded under its own name: " + ", ".join(new_cols[:5]))
    if gone:
        notes.append("mapped but no longer in Snowflake: " + ", ".join(gone[:5]))
    return loaded, rename, notes


def create_job(p: Dict[str, Any], user: str) -> Dict[str, Any]:
    ensure_tables()
    v = _clean_payload(p, None)
    _check_history_key(v)
    v["user"] = user
    with get_data_engine().begin() as c:
        new_id = c.execute(text(f"""
            INSERT INTO {JOB_TABLE} (JOB_NAME, DESCRIPTION, SOURCE_TYPE, SOURCE_OBJECT,
                TARGET_TABLE, USE_PREFIX, TARGET_PREFIX, TARGET_ADOPTED,
                LOAD_MODE, LOADER_PREF, ALLOW_EMPTY, COLUMN_MAP, KEY_COLS,
                WATERMARK_COL, TRIGGER_TYPE, SCHEDULE_CONFIG, WATCH_CONFIG, RETRY_ON_FAIL,
                RETRY_DELAY_MIN, ENABLED, NEXT_RUN_AT, ARCHIVE_ON, ARCHIVE_DAYS, ARCHIVE_DATE_COL,
                HISTORY_ON, HISTORY_DAYS, HISTORY_SKIP,
                CATEGORY, CREATED_BY, UPDATED_BY, CREATED_AT, UPDATED_AT)
            OUTPUT INSERTED.JOB_ID
            VALUES (:name, :desc, 'SNOWFLAKE', :src, :tgt, :use_prefix, :prefix, :adopted,
                :mode, :loader, :allow_empty, :cmap,
                :keys, :wm, :trig, :sched, :watch, :retry, :delay, :en, :next,
                :arch_on, :arch_days, :arch_col, :hist_on, :hist_days, :hist_skip, :cat, :user, :user, {_db_now()}, {_db_now()})
        """), v).scalar()
    logger.info(f"[get-data] job {new_id} '{v['name']}' created by {user} → {v['tgt']}"
                f"{' (took over an existing table)' if v['adopted'] else ''}")
    return get_job(int(new_id))


def update_job(job_id: int, p: Dict[str, Any], user: str) -> Dict[str, Any]:
    cur = get_job(job_id, raw=True)
    if not cur:
        raise KeyError(job_id)
    if p.get("history_on") is None:           # not sent (an older page): keep the job's change history settings
        p = {**p, "history_on": bool(cur.get("HISTORY_ON")), "history_days": cur.get("HISTORY_DAYS"),
             "history_skip": cur.get("HISTORY_SKIP")}
    v = _clean_payload(p, job_id)
    _check_history_key(v, cur)
    # A different source, table, mode or watermark column invalidates the
    # stored watermark — the next incremental run starts with a full load.
    reset_wm = (v["src"] != cur["SOURCE_OBJECT"] or v["tgt"] != cur["TARGET_TABLE"]
                or v["mode"] != cur["LOAD_MODE"] or v["wm"] != cur["WATERMARK_COL"])
    # The change token is the newest change over the watched tables, so a
    # different table list (or a new source / target) makes the stored tokens
    # meaningless. They start over; the first check re-seeds SYNCED_TOKEN from
    # the last successful run when that run clearly came after the change.
    old_tables = sorted((cur.get("WATCH_CONFIG") or {}).get("tables") or [])
    new_tables = sorted((json.loads(v["watch"]) if v["watch"] else {}).get("tables") or [])
    reset_change = (old_tables != new_tables or v["src"] != cur["SOURCE_OBJECT"]
                    or v["tgt"] != cur["TARGET_TABLE"])
    v.update({"id": job_id, "user": user, "reset": 1 if reset_wm else 0,
              "reset_chg": 1 if reset_change else 0})
    if v["target_state"] == "own":            # same table as before: keep what we knew
        v["adopted"] = 1 if cur.get("TARGET_ADOPTED") else 0
    if p.get("category") is None:             # not sent (an older page): keep it; "" clears it
        v["cat"] = cur.get("CATEGORY")
    with get_data_engine().begin() as c:
        c.execute(text(f"""
            UPDATE {JOB_TABLE} SET JOB_NAME=:name, DESCRIPTION=:desc, SOURCE_OBJECT=:src,
                TARGET_TABLE=:tgt, USE_PREFIX=:use_prefix, TARGET_PREFIX=:prefix,
                TARGET_ADOPTED=:adopted, LOAD_MODE=:mode, LOADER_PREF=:loader, ALLOW_EMPTY=:allow_empty,
                COLUMN_MAP=:cmap,
                KEY_COLS=:keys, WATERMARK_COL=:wm,
                WATERMARK_VALUE = CASE WHEN :reset = 1 THEN NULL ELSE WATERMARK_VALUE END,
                TRIGGER_TYPE=:trig, SCHEDULE_CONFIG=:sched, RETRY_ON_FAIL=:retry,
                RETRY_DELAY_MIN=:delay, ENABLED=:en, NEXT_RUN_AT=:next,
                RETRY_AT = CASE WHEN :en = 1 THEN RETRY_AT ELSE NULL END,
                WATCH_CONFIG=:watch, NEXT_CHECK_AT=NULL,
                CHANGE_TOKEN = CASE WHEN :reset_chg = 1 THEN NULL ELSE CHANGE_TOKEN END,
                CHANGE_AT = CASE WHEN :reset_chg = 1 THEN NULL ELSE CHANGE_AT END,
                CHANGE_TABLE = CASE WHEN :reset_chg = 1 THEN NULL ELSE CHANGE_TABLE END,
                SYNCED_TOKEN = CASE WHEN :reset_chg = 1 THEN NULL ELSE SYNCED_TOKEN END,
                CHECK_STATE = CASE WHEN :trig = 'on_change' THEN 'pending' ELSE NULL END,
                CHECK_MESSAGE = CASE WHEN :trig = 'on_change' THEN 'Checking soon' ELSE NULL END,
                ARCHIVE_ON=:arch_on, ARCHIVE_DAYS=:arch_days, ARCHIVE_DATE_COL=:arch_col,
                HISTORY_ON=:hist_on, HISTORY_DAYS=:hist_days, HISTORY_SKIP=:hist_skip,
                CATEGORY=:cat,
                UPDATED_BY=:user, UPDATED_AT={_db_now()}
            WHERE JOB_ID=:id
        """), v)
        # A renamed local table takes its archive along (the copies are this job's history).
        if v["tgt"] != cur["TARGET_TABLE"]:
            moved = gda.follow_rename(c, cur["TARGET_TABLE"], v["tgt"])
            if moved:
                logger.info(f"[get-data] job {job_id}: archive renamed to {moved}")
    return get_job(job_id)


def set_enabled(job_id: int, enabled: bool, user: str) -> Dict[str, Any]:
    job = get_job(job_id, raw=True)
    if not job:
        raise KeyError(job_id)
    nxt = next_run_utc(job["TRIGGER_TYPE"], job["SCHEDULE_CONFIG"]) if enabled else None
    with get_data_engine().begin() as c:
        c.execute(text(f"""
            UPDATE {JOB_TABLE} SET ENABLED=:en, NEXT_RUN_AT=:nr,
                RETRY_AT = CASE WHEN :en = 1 THEN RETRY_AT ELSE NULL END,
                NEXT_CHECK_AT = NULL,
                UPDATED_BY=:u, UPDATED_AT={_db_now()}
            WHERE JOB_ID=:id
        """), {"en": 1 if enabled else 0, "nr": nxt, "u": user, "id": job_id})
    return get_job(job_id)


def delete_job(job_id: int, drop_table: bool, user: str, confirm_table: Optional[str] = None) -> Dict[str, Any]:
    job = get_job(job_id, raw=True)
    if not job:
        raise KeyError(job_id)
    if job.get("LOCK_RUN_ID") and not _lock_is_stale(job.get("LOCK_HEARTBEAT")):
        raise GetDataError("The job is running — stop the run or wait for it to finish, then delete it.")
    # A table the job took over existed before Get Data (often an input other
    # parts of ARS read), so dropping it needs its name typed back.
    if (drop_table and job.get("TARGET_ADOPTED")
            and str(confirm_table or "").strip().upper() != str(job["TARGET_TABLE"]).upper()):
        raise GetDataError(f"{job['TARGET_TABLE']} existed before this job took it over. Type its name "
                           f"to drop it, or delete the job and keep the table.")
    with get_data_engine().begin() as c:
        c.execute(text(f"DELETE FROM {JOB_TABLE} WHERE JOB_ID=:id"), {"id": job_id})
        if drop_table:
            t = job["TARGET_TABLE"]
            c.execute(text(f"IF OBJECT_ID('dbo.[{t}]','U') IS NOT NULL DROP TABLE dbo.[{t}]"))
            gda.drop_archive(c, t)           # its archive goes with it; kept when the table is kept
            gdh.drop_history(c, job_id)      # and its change history
    logger.info(f"[get-data] job {job_id} '{job['JOB_NAME']}' deleted by {user}"
                f"{' (table and archive dropped)' if drop_table else ''}")
    return {"deleted": True, "table_dropped": bool(drop_table), "target_table": job["TARGET_TABLE"],
            "archive_table": gda.archive_table(job["TARGET_TABLE"])}


# ── Test (count only, nothing loaded) ────────────────────────────────────────
def _resolve_col(names: List[str], wanted: str) -> Optional[str]:
    for n in names:
        if n.upper() == wanted.upper():
            return n
    return None


def test_job(p: Dict[str, Any]) -> Dict[str, Any]:
    fq = gsf.normalize_object(p.get("source_object"))
    mode = str(p.get("load_mode") or "replace").lower()
    keys = _json_list(p.get("key_cols"))
    wm = str(p.get("watermark_col") or "").strip().strip('"').upper() or None
    checks: List[Dict[str, Any]] = []
    conn = gsf.connect()
    try:
        cur = conn.cursor()
        t0 = time.time()
        try:
            metas = gsf.describe(cur, f"SELECT * FROM {gsf.quote_object(fq)}")
        except Exception as e:
            checks.append({"label": "Source readable", "ok": False, "detail": gsf.sf_message(e)})
            return {"ok": False, "checks": checks, "columns": [], "row_count": None}
        checks.append({"label": "Source readable", "ok": True, "detail": f"{len(metas)} columns"})
        names = [m["name"] for m in metas]
        dups = gsf._dup_names(metas)
        reserved = [n for n in names if n.upper() in gsf.AUDIT_COLS]
        if dups or reserved:
            checks.append({"label": "Column names", "ok": False,
                           "detail": "Duplicate (case-insensitive): " + ", ".join(dups) if dups
                           else f"{', '.join(reserved)} is reserved for load audit columns"})
        if mode == "incremental" or keys:
            missing = [k for k in keys if not _resolve_col(names, k)]
            checks.append({"label": "Key columns", "ok": bool(keys) and not missing,
                           "detail": ("not in source: " + ", ".join(missing)) if missing
                           else (", ".join(keys) if keys else "none given")})
        if mode == "incremental":
            wm_real = _resolve_col(names, wm) if wm else None
            wm_meta = next((m for m in metas if m["name"] == wm_real), None)
            ok = bool(wm_meta) and wm_meta["sf_type"] in ("FIXED", "DATE", "TIMESTAMP",
                                                         "TIMESTAMP_NTZ", "TIMESTAMP_LTZ",
                                                         "TIMESTAMP_TZ", "TEXT")
            checks.append({"label": "Watermark column", "ok": ok,
                           "detail": (f"{wm_real} · {gsf.sf_type_label(wm_meta)}" if wm_meta
                                      else f"{wm or '—'} not in source")})
        cur.execute(f"SELECT COUNT(*) FROM {gsf.quote_object(fq)}")
        rows = int(cur.fetchone()[0])
        checks.append({"label": "Row count", "ok": True,
                       "detail": f"{rows:,} rows · {time.time() - t0:.1f}s"})
        for m in metas:
            m["sf_type_label"] = gsf.sf_type_label(m)
            m["sql_type"] = gsf.preview_sql_type(m)
        return {"ok": all(c["ok"] for c in checks), "checks": checks,
                "columns": metas, "row_count": rows}
    finally:
        conn.close()


# ── Locking, heartbeat, run rows ─────────────────────────────────────────────
def _lock_is_stale(hb: Optional[datetime]) -> bool:
    if isinstance(hb, str):
        hb = datetime.fromisoformat(hb.rstrip("Z"))
    return hb is None or hb < _now() - timedelta(minutes=LOCK_STALE_MIN)


def start_run(job_id: int, run_type: str, user: Optional[str], attempt: int = 1,
              full_reload: bool = False) -> int:
    """Take the job's lock and open a run row. Raises AlreadyRunning when a
    live run holds the lock; a lock whose heartbeat stopped is taken over and
    that run is marked failed."""
    ensure_tables()
    keep_waiting_alive()
    taken_over = None
    with get_data_engine().begin() as c:
        job = c.execute(text(f"""
            SELECT JOB_ID, JOB_NAME, SOURCE_TYPE, SOURCE_OBJECT, TARGET_TABLE, LOAD_MODE,
                   LOCK_RUN_ID, LOCK_HEARTBEAT
            FROM {JOB_TABLE} WITH (UPDLOCK, HOLDLOCK) WHERE JOB_ID = :id
        """), {"id": job_id}).mappings().fetchone()
        if not job:
            raise GetDataError(f"Job {job_id} not found.")
        if job["LOCK_RUN_ID"] is not None:
            if not _lock_is_stale(job["LOCK_HEARTBEAT"]):
                raise AlreadyRunning(f"'{job['JOB_NAME']}' is already running "
                                     f"(run #{job['LOCK_RUN_ID']}).", int(job["LOCK_RUN_ID"]))
            hit = c.execute(text(f"""
                UPDATE {RUN_TABLE} SET STATUS='failed', COMPLETED_AT={_db_now()},
                    MESSAGE='Stopped responding (server restart or crash) — lock taken over by a new run.'
                OUTPUT INSERTED.RUN_ID
                WHERE RUN_ID=:rid AND STATUS='running'
            """), {"rid": job["LOCK_RUN_ID"]}).fetchone()
            taken_over = int(hit[0]) if hit else None
        run_id = int(c.execute(text(f"""
            INSERT INTO {RUN_TABLE} (JOB_ID, JOB_NAME, SOURCE_TYPE, SOURCE_OBJECT, TARGET_TABLE,
                LOAD_MODE, RUN_TYPE, TRIGGERED_BY, ATTEMPT, FULL_RELOAD, STATUS, STEP, HEARTBEAT_AT,
                STARTED_AT)
            OUTPUT INSERTED.RUN_ID
            VALUES (:jid, :jn, :st, :src, :tgt, :mode, :rt, :by, :att, :full, 'running',
                'Queued', {_db_now()}, {_db_now()})
        """), {"jid": job_id, "jn": job["JOB_NAME"], "st": job["SOURCE_TYPE"],
               "src": job["SOURCE_OBJECT"], "tgt": job["TARGET_TABLE"], "mode": job["LOAD_MODE"],
               "rt": run_type, "by": user, "att": attempt, "full": 1 if full_reload else 0}).scalar())
        c.execute(text(f"""
            UPDATE {JOB_TABLE} SET LOCK_RUN_ID=:rid, LOCK_HEARTBEAT={_db_now()},
                LAST_RUN_ID=:rid WHERE JOB_ID=:id
        """), {"rid": run_id, "id": job_id})
    if taken_over:
        _mail(gdn.runs_failed, [taken_over])
    return run_id


def _mail(fn: Callable[..., None], *args: Any) -> None:
    """Queue a failure / recovered mail (get_data_notify). Never raises."""
    try:
        fn(*args)
    except Exception as e:
        logger.warning(f"[get-data] mail not queued: {e}")


def record_skipped(job_id: int, job_name: str, reason: str, run_type: str = "AUTO",
                   user: Optional[str] = "scheduler") -> None:
    with get_data_engine().begin() as c:
        c.execute(text(f"""
            INSERT INTO {RUN_TABLE} (JOB_ID, JOB_NAME, RUN_TYPE, TRIGGERED_BY, STATUS,
                STARTED_AT, COMPLETED_AT, DURATION_MS, MESSAGE)
            VALUES (:jid, :jn, :rt, :by, 'skipped', {_db_now()}, {_db_now()}, 0, :m)
        """), {"jid": job_id, "jn": job_name, "rt": run_type, "by": user, "m": reason[:4000]})


# Runs executing in this process, so a Stop that lands on the same worker acts
# at once; a Stop on another worker is seen by the run's own poll.
_LIVE: Dict[int, "_Heartbeat"] = {}
_LIVE_LOCK = threading.Lock()


class _Heartbeat:
    """Keeps the job lock and the run row alive while a run works, publishes
    its step and row progress for the UI, and carries Stop into the run:
    check() raises RunStopped at the next checkpoint, and the on_stop()
    callbacks break the blocking call in progress (Snowflake query, bcp)."""

    def __init__(self, run_id: int, job_id: int):
        self.run_id, self.job_id = run_id, job_id
        self.step_text = "Queued"
        self.source_rows: Optional[int] = None
        self.rows_loaded: Optional[int] = None
        self.stopped_by: Optional[str] = None     # Stop applied (before the commit point)
        self.late_stop_by: Optional[str] = None   # Stop that came after it — run finishes
        self._stop = threading.Event()
        self._stopped = threading.Event()
        self._committed = False
        self._aborts: List[Callable[[], None]] = []
        self._lock = threading.Lock()
        self._t = threading.Thread(target=self._loop, name=f"GdHeartbeat-{run_id}", daemon=True)

    def start(self) -> "_Heartbeat":
        with _LIVE_LOCK:
            _LIVE[self.run_id] = self
        self._t.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        with _LIVE_LOCK:
            _LIVE.pop(self.run_id, None)

    def step(self, s: str) -> None:
        self.check()
        self.step_text = s
        self.flush()

    # ── Stop ────────────────────────────────────────────────────────────────
    @property
    def stopped(self) -> bool:
        return self._stopped.is_set()

    def check(self) -> None:
        if self._stopped.is_set():
            raise RunStopped(f"Stopped by {self.stopped_by}.")

    def commit(self) -> None:
        """The point of no return: the live table is about to change. A Stop
        after this is noted on the run, but the run finishes."""
        with self._lock:
            self.check()
            self._committed = True

    def on_stop(self, fn: Callable[[], None]) -> Callable[[], None]:
        """Call fn (on another thread) if Stop is pressed, to break a long
        blocking call. Returns the undo."""
        with self._lock:
            self._aborts.append(fn)

        def undo() -> None:
            with self._lock:
                if fn in self._aborts:
                    self._aborts.remove(fn)
        return undo

    def request_stop(self, by: Optional[str]) -> None:
        by = by or "a user"
        with self._lock:
            if self._committed:
                self.late_stop_by = self.late_stop_by or by
                return
            if self._stopped.is_set():
                return
            self.stopped_by = by
            self._stopped.set()
            aborts = list(self._aborts)
        logger.info(f"[get-data] run {self.run_id}: stop requested by {by} during '{self.step_text}'")
        if aborts:
            threading.Thread(target=self._run_aborts, args=(aborts,),
                             name=f"GdStop-{self.run_id}", daemon=True).start()

    def _run_aborts(self, aborts: List[Callable[[], None]]) -> None:
        for fn in aborts:
            try:
                fn()
            except Exception as e:
                logger.warning(f"[get-data] run {self.run_id}: stop action failed: {e}")

    def _poll_stop(self) -> None:
        try:
            with get_data_engine().connect() as c:
                r = c.execute(text(f"""
                    SELECT STOP_REQUESTED_BY FROM {RUN_TABLE}
                    WHERE RUN_ID=:rid AND STOP_REQUESTED_AT IS NOT NULL
                """), {"rid": self.run_id}).fetchone()
            if r:
                self.request_stop(r[0])
        except Exception as e:
            logger.debug(f"[get-data] stop poll for run {self.run_id} failed: {e}")

    # ── Heartbeat ───────────────────────────────────────────────────────────
    def flush(self) -> None:
        try:
            with get_data_engine().begin() as c:
                c.execute(text(f"""
                    UPDATE {RUN_TABLE} SET HEARTBEAT_AT={_db_now()}, STEP=:s,
                        SOURCE_ROWS=COALESCE(:src, SOURCE_ROWS),
                        ROWS_LOADED=COALESCE(:n, ROWS_LOADED)
                    WHERE RUN_ID=:rid AND STATUS='running'
                """), {"s": self.step_text[:200], "src": self.source_rows,
                       "n": self.rows_loaded, "rid": self.run_id})
                c.execute(text(f"""
                    UPDATE {JOB_TABLE} SET LOCK_HEARTBEAT={_db_now()}
                    WHERE JOB_ID=:jid AND LOCK_RUN_ID=:rid
                """), {"jid": self.job_id, "rid": self.run_id})
        except Exception as e:
            logger.warning(f"[get-data] heartbeat for run {self.run_id} failed: {e}")

    def _loop(self) -> None:
        last = time.time()
        while not self._stop.wait(STOP_POLL_SEC):
            if not self._stopped.is_set() and not self.late_stop_by:
                self._poll_stop()
            if time.time() - last >= HEARTBEAT_SEC:
                self.flush()
                last = time.time()


def keep_waiting_alive() -> None:
    """A run waiting in the job queue has nobody to write its heartbeat yet (the jobs process takes it within seconds,
    or is being started again): it is alive, not stale."""
    try:
        ids = job_queue.waiting_refs("GD_RUN")
        if not ids:
            return
        of = ", ".join(str(i) for i in ids)
        with get_data_engine().begin() as c:
            c.execute(text(f"UPDATE {RUN_TABLE} SET HEARTBEAT_AT={_db_now()} WHERE STATUS='running' AND RUN_ID IN ({of})"))
            c.execute(text(f"UPDATE {JOB_TABLE} SET LOCK_HEARTBEAT={_db_now()} WHERE LOCK_RUN_ID IN ({of})"))
    except Exception as e:
        logger.warning(f"[get-data] waiting runs not refreshed: {e}")


def restart_lost_run(run_id: int, tries: int, max_tries: int) -> Tuple[Optional[int], str]:
    """The jobs process stopped while this run was loading. Close it and open a new run of the job: (new run id, what
    happened), or (None, why not) — tried often enough, a Stop was asked, the job is gone, or an append load had
    started adding its rows: a second one could put them in the table twice."""
    with get_data_engine().connect() as c:
        run = c.execute(text(f"SELECT * FROM {RUN_TABLE} WHERE RUN_ID=:id"), {"id": run_id}).mappings().fetchone()
    if not run or run["STATUS"] != "running":
        return None, f"Run #{run_id} was already closed."
    job = get_job(int(run["JOB_ID"]), raw=True)
    step = run["STEP"] or "Queued"
    lost = f"The jobs process stopped during “{step}”."
    again = False
    if run["STOP_REQUESTED_AT"] is not None:
        status, msg = "stopped", f"Stopped by {run['STOP_REQUESTED_BY'] or 'a user'}. {lost}"
    elif not job:
        status, msg = "failed", f"{lost} The job was deleted."
    elif step == "Appending rows":
        status = "failed"
        msg = (f"{lost} It was not started again by itself: the rows may already be in {run['TARGET_TABLE']}, and a "
               "second load could add them twice. Check the table, then run the job.")
    elif tries >= max_tries:
        status, msg = "failed", f"{lost} It was tried {tries} times and is not started again."
    else:
        status, again, msg = "failed", True, f"{lost} Started again (try {tries + 1} of {max_tries})."
    with get_data_engine().begin() as c:
        c.execute(text(f"""
            UPDATE {RUN_TABLE} SET STATUS=:st, STEP=NULL, COMPLETED_AT={_db_now()}, MESSAGE=:m
            WHERE RUN_ID=:rid AND STATUS='running'"""), {"st": status, "m": msg, "rid": run_id})
        c.execute(text(f"""
            UPDATE {JOB_TABLE} SET LOCK_RUN_ID=NULL, LOCK_HEARTBEAT=NULL, LAST_RUN_AT={_db_now()},
                LAST_STATUS=:st, LAST_ROWS=NULL, LAST_MESSAGE=:m
            WHERE JOB_ID=:jid AND LOCK_RUN_ID=:rid"""),
            {"st": status, "m": msg[:1000], "jid": int(run["JOB_ID"]), "rid": run_id})
    if not again:
        if status == "failed":
            _mail(gdn.run_failed, run_id, None)
        return None, msg
    try:
        new = start_run(int(run["JOB_ID"]), run["RUN_TYPE"], run["TRIGGERED_BY"], attempt=int(run["ATTEMPT"] or 1),
                        full_reload=bool(run["FULL_RELOAD"]))
    except AlreadyRunning as e:
        return None, f"{lost} The job is running again already (run #{e.run_id})."
    return new, f"Run #{run_id}: {lost} Started again as run #{new} (try {tries + 1} of {max_tries})."


def reconcile_stale() -> int:
    """Runs whose heartbeat stopped (worker crashed or restarted) → failed,
    and their job locks released. Safe with several workers: a live run keeps
    its heartbeat fresh, so only dead runs match. A run someone asked to stop
    is closed as 'stopped' sooner (STOP_ORPHAN_SEC) — no worker is left to
    stop it."""
    try:
        ensure_tables()
        keep_waiting_alive()
        # OUTPUT, not rowcount: rowcount is -1 on a pooled connection that some
        # other code left with SET NOCOUNT ON.
        with get_data_engine().begin() as c:
            closed = c.execute(text(f"""
                UPDATE {RUN_TABLE} SET COMPLETED_AT={_db_now()}, STEP=NULL,
                    STATUS = CASE WHEN STOP_REQUESTED_AT IS NULL THEN 'failed' ELSE 'stopped' END,
                    MESSAGE = CASE WHEN STOP_REQUESTED_AT IS NULL
                        THEN 'Stopped responding (server restart or crash). The live table was not changed unless the swap had already finished.'
                        ELSE CONCAT('Stopped by ', COALESCE(STOP_REQUESTED_BY, 'a user'),
                            '. The run had stopped responding, so it was closed. The live table was not changed unless the swap had already finished.')
                        END
                OUTPUT INSERTED.RUN_ID, INSERTED.JOB_ID, INSERTED.STATUS, INSERTED.MESSAGE
                WHERE STATUS='running'
                  AND (COALESCE(HEARTBEAT_AT, STARTED_AT) < DATEADD(MINUTE, -{LOCK_STALE_MIN}, {_db_now()})
                       OR (STOP_REQUESTED_AT IS NOT NULL
                           AND COALESCE(HEARTBEAT_AT, STARTED_AT) < DATEADD(SECOND, -{STOP_ORPHAN_SEC}, {_db_now()})))
            """)).fetchall()
            n = len(closed)
            for rid, jid, st, msg in closed:
                if st == "stopped":
                    c.execute(text(f"""
                        UPDATE {JOB_TABLE} SET LOCK_RUN_ID=NULL, LOCK_HEARTBEAT=NULL,
                            LAST_RUN_AT={_db_now()}, LAST_STATUS='stopped', LAST_ROWS=NULL,
                            LAST_MESSAGE=:m
                        WHERE JOB_ID=:jid AND LOCK_RUN_ID=:rid
                    """), {"m": (msg or "")[:1000], "jid": jid, "rid": rid})
            c.execute(text(f"""
                UPDATE {JOB_TABLE} SET LOCK_RUN_ID=NULL, LOCK_HEARTBEAT=NULL,
                    LAST_STATUS = CASE WHEN LAST_STATUS='running' THEN 'failed' ELSE LAST_STATUS END
                WHERE LOCK_RUN_ID IS NOT NULL
                  AND (LOCK_HEARTBEAT IS NULL
                       OR LOCK_HEARTBEAT < DATEADD(MINUTE, -{LOCK_STALE_MIN}, {_db_now()}))
            """))
        if n:
            logger.warning(f"[get-data] reconciled {n} stale run(s): "
                           + ", ".join(f"#{r[0]} {r[2]}" for r in closed))
            failed = [int(r[0]) for r in closed if r[2] == "failed"]
            if failed:
                _mail(gdn.runs_failed, failed)
        return n
    except Exception as e:
        logger.warning(f"[get-data] reconcile skipped: {e}")
        return 0


def stop_run(run_id: int, user: str) -> Dict[str, Any]:
    """Ask a running run to stop. The worker running it acts within
    STOP_POLL_SEC (at once if it is this process): it cancels the Snowflake
    query, kills bcp, drops the stage table and records the run 'stopped' —
    the live table keeps its rows. A Stop after the apply step began is noted
    and the run finishes. A run whose worker is gone is closed here."""
    ensure_tables()
    with get_data_engine().begin() as c:
        hit = c.execute(text(f"""
            UPDATE {RUN_TABLE}
            SET STOP_REQUESTED_AT = COALESCE(STOP_REQUESTED_AT, {_db_now()}),
                STOP_REQUESTED_BY = COALESCE(STOP_REQUESTED_BY, :u)
            OUTPUT INSERTED.RUN_ID
            WHERE RUN_ID = :rid AND STATUS = 'running'
        """), {"u": user, "rid": run_id}).fetchone()
    if not hit:
        run = get_run(run_id)
        if not run:
            raise KeyError(run_id)
        raise GetDataError(f"Run #{run_id} is not running any more (status: {run['STATUS']}).")
    with _LIVE_LOCK:
        hb = _LIVE.get(run_id)
    if hb:
        hb.request_stop(user)
    elif job_queue.cancel_waiting_run(run_id, user):     # it still waits for the jobs process: ends here
        with get_data_engine().begin() as c:
            c.execute(text(f"""
                UPDATE {RUN_TABLE} SET STATUS='stopped', STEP=NULL, COMPLETED_AT={_db_now()}, MESSAGE=:m
                WHERE RUN_ID=:rid AND STATUS='running'"""),
                {"rid": run_id, "m": f"Stopped by {user} before it started."})
            c.execute(text(f"""
                UPDATE {JOB_TABLE} SET LOCK_RUN_ID=NULL, LOCK_HEARTBEAT=NULL, LAST_RUN_AT={_db_now()},
                    LAST_STATUS='stopped', LAST_ROWS=NULL, LAST_MESSAGE=:m
                WHERE LOCK_RUN_ID=:rid"""), {"rid": run_id, "m": f"Stopped by {user} before it started."})
    reconcile_stale()
    logger.info(f"[get-data] run {run_id}: stop requested by {user}"
                f"{' (this worker)' if hb else ''}")
    return get_run(run_id)


# ── SQL Server side of a load ────────────────────────────────────────────────
def _pyodbc():
    import pyodbc
    return pyodbc


def _input_size(spec: Dict[str, Any]):
    po = _pyodbc()
    k = spec["kind"]
    if k == "int":
        return (po.SQL_INTEGER, 0, 0)
    if k == "bigint":
        return (po.SQL_BIGINT, 0, 0)
    if k == "dec":
        return (po.SQL_DECIMAL, spec["precision"], spec["scale"])
    if k == "float":
        return (po.SQL_DOUBLE, 0, 0)
    if k in ("str", "time", "json"):
        # 0 = (N)VARCHAR(MAX); VARCHAR only when every value was plain ASCII
        return (po.SQL_VARCHAR if spec.get("varchar") else po.SQL_WVARCHAR, spec.get("width") or 0, 0)
    if k == "date":
        return (po.SQL_TYPE_DATE, 0, 0)
    if k == "datetime":
        return (po.SQL_TYPE_TIMESTAMP, 26, 6)
    if k == "bit":
        return (po.SQL_BIT, 0, 0)
    return (po.SQL_VARBINARY, 0, 0)


def _converter(spec: Dict[str, Any]) -> Callable[[Any], Any]:
    k = spec["kind"]
    if k in ("int", "bigint"):
        return lambda v: None if v is None else int(v)
    if k == "dec":
        return lambda v: None if v is None else (v if isinstance(v, Decimal) else Decimal(str(v)))
    if k == "float":
        return lambda v: None if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))) else float(v)
    if k == "str":
        return lambda v: None if v is None else (v if isinstance(v, str) else str(v))
    if k == "date":
        return lambda v: v.date() if isinstance(v, datetime) else v
    if k == "datetime":
        # a zoned Snowflake time → naive on Get Data's clock (IST once switched)
        return lambda v: (ist_time.aware_to_stored(v, PART)
                          if isinstance(v, datetime) and v.tzinfo else v)
    if k == "time":   # always with microseconds — the bulk loader writes the same text
        return lambda v: None if v is None else (
            v.isoformat(timespec="microseconds") if isinstance(v, dtime) else str(v))
    if k == "bit":
        return lambda v: None if v is None else bool(v)
    if k == "json":
        return lambda v: None if v is None else (v if isinstance(v, str) else json.dumps(v, default=str))
    return lambda v: None if v is None else bytes(v)


def _sql_ident(name: str) -> str:
    return "[" + str(name).replace("]", "]]") + "]"


def _table_exists(conn, table: str) -> bool:
    return bool(conn.execute(text("SELECT OBJECT_ID('dbo.' + :t, 'U')"), {"t": table}).scalar())


def _count(table: str) -> Optional[int]:
    with get_data_engine().connect() as c:
        if not _table_exists(c, table):
            return None
        return int(c.execute(text(f"SELECT COUNT_BIG(*) FROM dbo.[{table}]")).scalar())


def _drop(table: str) -> None:
    with get_data_engine().begin() as c:
        c.execute(text(f"IF OBJECT_ID('dbo.[{table}]','U') IS NOT NULL DROP TABLE dbo.[{table}]"))


def _drop_stage_if_owner(job_id: int, run_id: int, stage: str) -> None:
    """Drop a failed / stopped run's stage table — only while the run still
    holds the job lock. If its lock was taken over (it stopped responding),
    the stage now belongs to the newer run."""
    with get_data_engine().begin() as c:
        c.execute(text(f"""
            IF EXISTS (SELECT 1 FROM {JOB_TABLE} WHERE JOB_ID=:jid AND LOCK_RUN_ID=:rid)
               AND OBJECT_ID('dbo.[{stage}]','U') IS NOT NULL
                DROP TABLE dbo.[{stage}]
        """), {"jid": job_id, "rid": run_id})


def _build_specs(metas: List[Dict[str, Any]], profiles: Dict[str, Dict[str, Any]],
                 rename: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """One spec per loaded column. `rename` = {source: local name} from the
    job's mapping; those names are reserved first, so a column that turns up
    later under the same name gets the _2 suffix, not the mapped one."""
    rename = rename or {}
    specs, used = [], {v.upper() for v in rename.values()}
    for m in metas:
        if m["name"] in rename:
            sql_name = rename[m["name"]]
        else:
            base = str(m["name"])[:120]
            sql_name, i = base, 2
            while sql_name.upper() in used:   # SQL Server compares names case-insensitively
                sql_name = f"{base}_{i}"
                i += 1
            used.add(sql_name.upper())
        prof = profiles.get(m["name"]) or {}
        spec = gsf.map_column(m, prof)
        spec.update({"sf_name": m["name"], "sql_name": sql_name,
                     "nn": prof.get("nn"), "max_len": prof.get("max_len")})
        specs.append(spec)
    return specs


def _create_stage(stage: str, specs: List[Dict[str, Any]]) -> None:
    """A fresh, empty stage table (a heap — bulk loads into it take TABLOCK)."""
    cols_ddl = ",\n  ".join(f"{_sql_ident(s['sql_name'])} {s['sql_type']} NULL" for s in specs)
    with get_data_engine().begin() as c:
        c.execute(text(f"IF OBJECT_ID('dbo.[{stage}]','U') IS NOT NULL DROP TABLE dbo.[{stage}]"))
        c.execute(text(f"""CREATE TABLE dbo.[{stage}] (
  {cols_ddl},
  [_GD_RUN_ID] BIGINT NULL,
  [_GD_LOADED_AT] DATETIME2(0) NOT NULL DEFAULT {_db_now()}
)"""))


def _profile(sf_conn, qid: str, metas: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """One pass over the data query's own result (RESULT_SCAN — the view is
    not computed again). Per column: non-null count; text: max length, values
    that aren't plain printable ASCII, values with 0x1E/0x1F/NUL; numbers:
    sum (and max |x| for NUMBER(>18,0)); floats: finite count and sum.
    These size and type the stage table, pick the loader, and are the
    figures the loaded stage table must reproduce (_verify_stage)."""
    exprs, plan = [], []
    nan = "('NaN'::FLOAT, 'inf'::FLOAT, '-inf'::FLOAT)"
    for i, m in enumerate(metas):
        q, t = gsf.qcol(m["name"]), m["sf_type"]
        exprs.append(f"COUNT({q}) AS NN_{i}")
        if t == "TEXT":
            exprs += [f"MAX(LENGTH({q})) AS ML_{i}",
                      # printable ASCII plus tab / CR / LF — all safe in VARCHAR
                      f"COUNT_IF(NOT ({q} RLIKE '[ -~\\t\\r\\n]*')) AS NA_{i}",
                      # the bulk files' own separators — line breaks are fine
                      f"COUNT_IF(CONTAINS({q}, CHR(30)) OR CONTAINS({q}, CHR(31)) OR "
                      f"CONTAINS({q}, CHR(0))) AS UN_{i}"]
        elif t == "FIXED":
            exprs.append(f"SUM({q}) AS SM_{i}")
            if not (m.get("scale") or 0) and int(m.get("precision") or 38) > 18:
                exprs.append(f"MAX(ABS({q})) AS MA_{i}")
        elif t == "REAL":
            exprs += [f"COUNT_IF({q} IS NOT NULL AND {q} NOT IN {nan}) AS NF_{i}",
                      f"SUM(IFF({q} IN {nan}, NULL, {q})) AS SF_{i}",
                      f"SUM(ABS(IFF({q} IN {nan}, NULL, {q}))) AS SA_{i}"]
        plan.append((i, m))
    cur = sf_conn.cursor()
    try:
        cur.execute(f"SELECT {', '.join(exprs)} FROM TABLE(RESULT_SCAN('{qid}'))")
        row = cur.fetchone()
        names = [d[0].upper() for d in cur.description]
    finally:
        cur.close()
    v = dict(zip(names, row))
    out: Dict[str, Dict[str, Any]] = {}
    for i, m in plan:
        p = {"nn": v.get(f"NN_{i}")}
        if m["sf_type"] == "TEXT":
            p.update(max_len=v.get(f"ML_{i}"), non_ascii=int(v.get(f"NA_{i}") or 0),
                     unsafe=int(v.get(f"UN_{i}") or 0))
        elif m["sf_type"] == "FIXED":
            p["sum"] = v.get(f"SM_{i}")
            if f"MA_{i}" in v:
                p["max_abs"] = v.get(f"MA_{i}")
        elif m["sf_type"] == "REAL":
            p.update(nn=v.get(f"NF_{i}"), fsum=v.get(f"SF_{i}"), fabs=v.get(f"SA_{i}"))
        out[m["name"]] = p
    return out


def _verify_stage(stage: str, specs: List[Dict[str, Any]], profiles: Dict[str, Dict[str, Any]],
                  expected_rows: int) -> str:
    """The loaded stage table must reproduce Snowflake's own figures: row count,
    non-null count of every column, exact sum of every number column (floats
    within 1e-8 × Σ|x|). Any difference fails the run before the live table is
    touched."""
    exprs = ["COUNT_BIG(*)"]
    for s in specs:
        col = _sql_ident(s["sql_name"])
        exprs.append(f"COUNT_BIG({col})")
        if s["kind"] in ("int", "bigint"):
            exprs.append(f"SUM(CAST({col} AS DECIMAL(38,0)))")
        elif s["kind"] == "dec":
            exprs.append(f"SUM({col})")
        elif s["kind"] == "float":
            exprs.append(f"SUM({col})")
    with get_data_engine().connect() as c:
        try:
            row = list(c.execute(text(f"SELECT {', '.join(exprs)} FROM dbo.[{stage}]")).fetchone())
        except Exception as e:
            if "overflow" not in str(e).lower():
                raise
            return "checksums skipped (a column sum overflows DECIMAL(38))"
    got_rows, i, bad = int(row[0]), 1, []
    if got_rows != expected_rows:
        bad.append(f"rows {got_rows:,} vs {expected_rows:,}")
    for s in specs:
        p = profiles.get(s["sf_name"]) or {}
        nn = row[i]; i += 1
        if p.get("nn") is not None and int(nn) != int(p["nn"]):
            bad.append(f"{s['sf_name']}: {int(nn):,} values vs {int(p['nn']):,} in Snowflake")
        if s["kind"] in ("int", "bigint", "dec", "float"):
            got = row[i]; i += 1
            want = p.get("fsum") if s["kind"] == "float" else p.get("sum")
            if want is None and got is None:
                continue
            if s["kind"] == "float":
                # Float sums depend on addition order; the drift is bounded by
                # n·ε·Σ|x|, so the tolerance scales with Σ|x|, not with the total.
                a, b = float(got or 0), float(want or 0)
                tol = max(1e-6, 1e-8 * float(p.get("fabs") or abs(b)))
                if abs(a - b) > tol:
                    bad.append(f"{s['sf_name']}: sum {a!r} vs {b!r}")
            elif Decimal(str(got or 0)) != Decimal(str(want or 0)):
                bad.append(f"{s['sf_name']}: sum {got} vs {want}")
    if bad:
        raise GetDataError("Checksum mismatch — " + "; ".join(bad[:5]) +
                           ". The load was cancelled and the live table was left unchanged.")
    n_sums = sum(1 for s in specs if s["kind"] in ("int", "bigint", "dec", "float"))
    return f"verified: rows, {len(specs)} column counts, {n_sums} column sums"


def _load_stage(sf_cur, stage: str, specs: List[Dict[str, Any]], run_id: int,
                hb: _Heartbeat) -> int:
    """Classic loader: stream the open Snowflake result into a fresh stage
    table with parameterised inserts. Commits per batch — the stage table is
    private to this run. Used when the bulk path can't take the data."""
    _create_stage(stage, specs)
    raw = get_data_engine().raw_connection()
    try:
        mc = raw.cursor()
        col_list = ", ".join(_sql_ident(s["sql_name"]) for s in specs) + ", [_GD_RUN_ID]"
        insert = (f"INSERT INTO dbo.[{stage}] ({col_list}) "
                  f"VALUES ({', '.join('?' for _ in range(len(specs) + 1))})")
        sizes = [_input_size(s) for s in specs] + [(_pyodbc().SQL_BIGINT, 0, 0)]
        convs = [_converter(s) for s in specs]
        mc.fast_executemany = True
        total, last_flush = 0, time.time()
        while True:
            hb.check()
            batch = sf_cur.fetchmany(FETCH_BATCH)
            if not batch:
                break
            rows = [tuple(f(v) for f, v in zip(convs, r)) + (run_id,) for r in batch]
            mc.setinputsizes(sizes)
            mc.executemany(insert, rows)
            raw.commit()
            total += len(rows)
            hb.rows_loaded = total
            if time.time() - last_flush > 5:
                hb.flush()
                last_flush = time.time()
        return total
    except Exception:
        try:
            raw.rollback()
        except Exception:
            pass
        raise
    finally:
        raw.close()


def _swap(stage: str, target: str, recheck: Optional[List[str]] = None,
          before_drop: Optional[Callable[[str], Any]] = None) -> Any:
    """Stage becomes the live table in one transaction; the old copy is dropped
    after commit. Readers see either yesterday's table or today's — never half.
    `recheck` = SQL views that read the table and worked before the load: each must
    still compile on the new table, or the swap is rolled back (get_data_view_guard).
    `before_drop(old)` is called after the commit, while the old copy is still there (the
    change history compares the two); its answer is returned."""
    old = f"{target}__OLD"
    with get_data_engine().begin() as c:
        c.execute(text(f"IF OBJECT_ID('dbo.[{old}]','U') IS NOT NULL DROP TABLE dbo.[{old}]"))
        if _table_exists(c, target):
            c.execute(text(f"EXEC sp_rename 'dbo.{target}', '{old}'"))
        c.execute(text(f"EXEC sp_rename 'dbo.{stage}', '{target}'"))
        broken = gvg.bind_test(c, recheck or [])
        if broken:                     # leaving the block with an error rolls both renames back
            raise GetDataError(
                f"Not loaded: the new {target} breaks view {broken}. The swap was rolled back and "
                f"{target} was left unchanged. Change the view so it works with the new columns, "
                f"then run the job again.")
    try:
        return before_drop(old) if before_drop else None
    finally:
        _drop(old)


def _index_keys(table: str, target: str, key_sql: List[str]) -> None:
    try:
        with get_data_engine().begin() as c:
            c.execute(text(f"CREATE CLUSTERED INDEX [CX_{target}] ON dbo.[{table}] "
                           f"({', '.join(_sql_ident(k) for k in key_sql)})"))
    except Exception as e:
        logger.warning(f"[get-data] could not index {target} on {key_sql}: {e}")


# Extra indexes a loaded table must always have (2026-12-11 manual-upload speed fix). A full reload builds a new
# table and swaps it in, so an index made by hand on the old one is lost: the loader adds these on the new table
# BEFORE the swap (readers never see it without), and checks them after an incremental / append load.
# ET_C_ARTICLE_DATA (580k rows, heap) is joined by ARTICLE_CD in vw_master_product: without the index every
# article lookup scanned the whole table (4,434 articles x 580k = 2.57 billion rows read in 45 min on prod).
# key = target table (upper case) -> [(index name, [columns])]
EXTRA_INDEXES: Dict[str, List[Tuple[str, List[str]]]] = {
    "ET_C_ARTICLE_DATA": [("IX_ET_C_ARTICLE_DATA_ARTICLE_CD", ["ARTICLE_CD"])],
}


# Text columns ARS reads as a date (ET_STORE_STOCK.DATE is VARCHAR(20)).
DATE_TEXT_COLUMNS = {"DATE"}


def _bad_dates(stage: str) -> str:
    """The run's warning when a text DATE column of the loaded rows holds values that are no date (user 2026-12-15:
    load them, show the count). '' = nothing to say. Never fails a run."""
    out: List[str] = []
    try:
        with get_data_engine().connect() as c:
            for col in (v for k, v in _target_columns(c, stage).items() if k in DATE_TEXT_COLUMNS and "char" in v["type"]):
                q = _sql_ident(col["name"])
                rows = c.execute(text(f"""
                    SELECT x.v, x.n, CASE WHEN TRY_CAST(NULLIF(LTRIM(x.v), '') AS DATE) IS NULL THEN 1 ELSE 0 END
                    FROM (SELECT {q} AS v, COUNT_BIG(*) AS n FROM dbo.[{stage}] GROUP BY {q}) x""")).fetchall()
                bad = sorted((r for r in rows if r[2]), key=lambda r: -r[1])
                if bad:
                    shown = ", ".join("blank" if not str(r[0] or "").strip() else f"'{r[0]}'" for r in bad[:3])
                    out.append(f"{sum(r[1] for r in bad):,} of {sum(r[1] for r in rows):,} row(s) have no valid date in "
                               f"{col['name']} ({shown}{', …' if len(bad) > 3 else ''})")
    except Exception as e:
        logger.warning(f"[get-data] dates of {stage} not checked: {e}")
    return "; ".join(out)


def _extra_indexes(table: str, target: str) -> List[str]:
    """Create the EXTRA_INDEXES of `target` on dbo.`table` (the stage before a swap, or the live table) when they
    are missing. Index names are per table, so the stage's index keeps its name after the swap. Never fails a run:
    a missing column or an error is logged and noted. Returns notes for the run message."""
    notes: List[str] = []
    for name, cols in EXTRA_INDEXES.get((target or "").upper(), []):
        try:
            with get_data_engine().begin() as c:
                have = _target_columns(c, table)
                missing = [k for k in cols if k.upper() not in have]
                if missing:
                    notes.append(f"index {name} not made (no column {', '.join(missing)})")
                    continue
                exists = c.execute(text(
                    "SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(:t) AND name = :n"),
                    {"t": f"dbo.[{table}]", "n": name}).scalar()
                if exists:
                    continue
                c.execute(text(f"CREATE NONCLUSTERED INDEX {_sql_ident(name)} ON dbo.[{table}] "
                               f"({', '.join(_sql_ident(have[k.upper()]['name']) for k in cols)})"))
                notes.append(f"index {name} added")
        except Exception as e:
            logger.warning(f"[get-data] could not add index {name} on {table}: {e}")
            notes.append(f"index {name} not made ({str(e)[:120]})")
    return notes


def _target_columns(c, table: str) -> Dict[str, Dict[str, Any]]:
    rows = c.execute(text("""
        SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, NUMERIC_PRECISION, NUMERIC_SCALE
        FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = 'dbo' AND TABLE_NAME = :t
    """), {"t": table}).fetchall()
    return {r[0].upper(): {"name": r[0], "type": r[1].lower(), "len": r[2],
                           "p": r[3], "s": r[4]} for r in rows}


def _align_schema(target: str, specs: List[Dict[str, Any]]) -> List[str]:
    """Incremental / append into an existing table: add new source columns and
    widen text and integer columns that the new batch needs. Returns changes."""
    changes = []
    with get_data_engine().begin() as c:
        have = _target_columns(c, target)
        for s in specs:
            col = have.get(s["sql_name"].upper())
            ident = _sql_ident(col["name"] if col else s["sql_name"])
            if not col:
                c.execute(text(f"ALTER TABLE dbo.[{target}] ADD {ident} {s['sql_type']} NULL"))
                changes.append(f"added {s['sql_name']}")
                continue
            if s["kind"] in ("str", "time", "json") and col["type"] in ("varchar", "nvarchar"):
                if s.get("nn") == 0:         # all NULL in this batch — nothing to fit
                    continue
                cur_w = col["len"]           # -1 = MAX
                need = s.get("width")        # None = MAX
                longest = s.get("max_len")   # measured in this batch (None = not measured)
                # A VARCHAR column must become NVARCHAR the first time a batch
                # carries non-ASCII text, or SQL Server would turn it into '?'.
                to_unicode = col["type"] == "varchar" and not s.get("varchar")
                wider = cur_w != -1 and (
                    (longest is not None and int(longest) > cur_w) or
                    (longest is None and (need is None or need > cur_w)))
                if to_unicode or wider:
                    base = "NVARCHAR" if (col["type"] == "nvarchar" or to_unicode) else "VARCHAR"
                    width = "MAX" if (cur_w == -1 or need is None) else str(max(cur_w, need))
                    c.execute(text(f"ALTER TABLE dbo.[{target}] ALTER COLUMN {ident} {base}({width}) NULL"))
                    changes.append(f"{'made Unicode' if to_unicode else 'widened'} {col['name']}")
            elif s["kind"] in ("bigint", "dec") and col["type"] in ("int", "bigint"):
                if s["kind"] == "bigint" and col["type"] == "int":
                    c.execute(text(f"ALTER TABLE dbo.[{target}] ALTER COLUMN {ident} BIGINT NULL"))
                    changes.append(f"widened {col['name']} to BIGINT")
                elif s["kind"] == "dec":
                    c.execute(text(f"ALTER TABLE dbo.[{target}] ALTER COLUMN {ident} {s['sql_type']} NULL"))
                    changes.append(f"widened {col['name']} to {s['sql_type']}")
            elif s["kind"] == "dec" and col["type"] == "decimal":
                ip = max((col["p"] or 0) - (col["s"] or 0), s["precision"] - s["scale"])
                sc = max(col["s"] or 0, s["scale"])
                if ip + sc > (col["p"] or 0) or sc > (col["s"] or 0):
                    c.execute(text(f"ALTER TABLE dbo.[{target}] ALTER COLUMN {ident} "
                                   f"DECIMAL({min(ip + sc, 38)},{sc}) NULL"))
                    changes.append(f"widened {col['name']}")
        for audit, ddl in (("_GD_RUN_ID", "BIGINT NULL"),
                           ("_GD_LOADED_AT", "DATETIME2(0) NULL")):
            if audit not in have:
                c.execute(text(f"ALTER TABLE dbo.[{target}] ADD [{audit}] {ddl}"))
    return changes


def _rename_in_place(target: str, specs: List[Dict[str, Any]],
                     applied: Optional[Dict[str, str]]) -> List[str]:
    """Incremental / append tables keep their rows, so a column renamed on the
    job is renamed in the table (sp_rename) rather than started afresh.
    `applied` = {source: local name} the table had after its last good run;
    a table loaded before mappings existed used the Snowflake names."""
    done = []
    with get_data_engine().begin() as c:
        for old, new in _planned_renames(_target_columns(c, target), specs, applied):
            c.execute(text("EXEC sp_rename @objname = :obj, @newname = :new, @objtype = 'COLUMN'"),
                      {"obj": f"dbo.{_sql_ident(target)}.{_sql_ident(old)}", "new": new})
            done.append(f"renamed {old} → {new}")
    return done


def _planned_renames(have: Dict[str, Dict[str, Any]], specs: List[Dict[str, Any]],
                     applied: Optional[Dict[str, str]]) -> List[Tuple[str, str]]:
    """[(column name in the table now, new name)] that _rename_in_place would do."""
    applied_up = {str(k).upper(): v for k, v in (applied or {}).items()}
    have = dict(have)
    out: List[Tuple[str, str]] = []
    for s in specs:
        new = s["sql_name"]
        old = applied_up.get(str(s["sf_name"]).upper(), s["sf_name"])
        if str(old).upper() == new.upper():
            continue                      # same name (SQL Server ignores case)
        if new.upper() in have:
            continue                      # the new name is already there
        col = have.get(str(old).upper())
        if not col:
            continue                      # nothing to rename; _align_schema adds the column
        out.append((col["name"], new))
        have[new.upper()] = dict(col, name=new)
        have.pop(str(old).upper(), None)
    return out


def _merge(stage: str, target: str, specs: List[Dict[str, Any]], key_sql: List[str],
           wm_sql: str) -> Tuple[int, int, int]:
    """Upsert the batch on the key columns. Duplicate keys inside the batch keep
    the row with the highest watermark. NULL keys match NULL keys."""
    cols = [s["sql_name"] for s in specs] + ["_GD_RUN_ID", "_GD_LOADED_AT"]
    keyset = {k.upper() for k in key_sql}
    on = " AND ".join(f"(t.{_sql_ident(k)} = s.{_sql_ident(k)} OR "
                      f"(t.{_sql_ident(k)} IS NULL AND s.{_sql_ident(k)} IS NULL))" for k in key_sql)
    upd = ", ".join(f"t.{_sql_ident(c)} = s.{_sql_ident(c)}" for c in cols if c.upper() not in keyset)
    ins_cols = ", ".join(_sql_ident(c) for c in cols)
    ins_vals = ", ".join(f"s.{_sql_ident(c)}" for c in cols)
    part = ", ".join(_sql_ident(k) for k in key_sql)
    # SET NOCOUNT persists on the pooled connection after the batch, which makes
    # rowcount -1 for whoever reuses it — so it is switched back off, and on any
    # error the connection is discarded rather than returned to the pool.
    with get_data_engine().begin() as c:
        dups = int(c.execute(text(f"""
            SELECT COUNT_BIG(*) FROM (SELECT ROW_NUMBER() OVER (PARTITION BY {part}
                ORDER BY {_sql_ident(wm_sql)} DESC) AS rn FROM dbo.[{stage}]) x WHERE rn > 1
        """)).scalar() or 0)
        try:
            res = _merge_batch(c, target, stage, part, wm_sql, on, upd, ins_cols, ins_vals)
            c.exec_driver_sql("SET NOCOUNT OFF")
        except Exception:
            c.invalidate()
            raise
    return int(res[0]), int(res[1]), dups


def _merge_batch(c, target: str, stage: str, part: str, wm_sql: str, on: str, upd: str,
                 ins_cols: str, ins_vals: str):
    return c.execute(text(f"""
            SET NOCOUNT ON;
            DECLARE @a TABLE (act NVARCHAR(10));
            MERGE dbo.[{target}] WITH (HOLDLOCK) AS t
            USING (SELECT * FROM (SELECT s0.*, ROW_NUMBER() OVER (PARTITION BY {part}
                        ORDER BY {_sql_ident(wm_sql)} DESC) AS [__GD_RN]
                   FROM dbo.[{stage}] s0) x WHERE [__GD_RN] = 1) AS s
            ON {on}
            WHEN MATCHED THEN UPDATE SET {upd}
            WHEN NOT MATCHED BY TARGET THEN INSERT ({ins_cols}) VALUES ({ins_vals})
            OUTPUT $action INTO @a;
            SELECT COALESCE(SUM(CASE WHEN act = 'INSERT' THEN 1 ELSE 0 END), 0),
                   COALESCE(SUM(CASE WHEN act = 'UPDATE' THEN 1 ELSE 0 END), 0) FROM @a;
        """)).fetchone()


def _append(stage: str, target: str, specs: List[Dict[str, Any]]) -> None:
    cols = ", ".join(_sql_ident(s["sql_name"]) for s in specs) + ", [_GD_RUN_ID], [_GD_LOADED_AT]"
    with get_data_engine().begin() as c:
        c.execute(text(f"INSERT INTO dbo.[{target}] ({cols}) SELECT {cols} FROM dbo.[{stage}]"))


def _wm_string(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S.%f")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return format(v, "f")
    return str(v)


# ── The engine ───────────────────────────────────────────────────────────────
def _sync(job: Dict[str, Any], run: Dict[str, Any], hb: _Heartbeat) -> Dict[str, Any]:
    fq = job["SOURCE_OBJECT"]
    src = gsf.quote_object(fq)
    target = job["TARGET_TABLE"]
    stage = f"{target}__STG"
    mode = job["LOAD_MODE"]
    full = bool(run.get("FULL_RELOAD"))
    keys = job.get("KEY_COLS") or []
    wm_col = job.get("WATERMARK_COL")
    run_id = int(run["RUN_ID"])

    with get_data_engine().connect() as c:
        target_exists = _table_exists(c, target)
    stats: Dict[str, Any] = {"TARGET_ROWS_BEFORE": _count(target) if target_exists else None}
    as_new_table = mode == "replace" or not target_exists or full

    hb.step("Reading source columns")
    sfconn = gsf.connect(long_running=True)
    # Stop cancels whatever this session is running (the data query, the profile).
    sf_session = getattr(sfconn, "session_id", None)
    undo_stop = hb.on_stop(lambda: gsf.cancel_session_queries(sf_session))
    try:
        cur = sfconn.cursor()
        try:
            metas_all = gsf.describe(cur, f"SELECT * FROM {src}")
        except Exception as e:
            raise GetDataError(f"Cannot read {fq}: {gsf.sf_message(e)}")
        # The job's column mapping: skipped columns are never read; renamed
        # ones get their local name. Keys and the watermark stay Snowflake names.
        cmap = job.get("COLUMN_MAP") or None
        metas, rename, map_notes = _apply_column_map(metas_all, cmap, job.get("APPLIED_COLUMN_MAP"))
        names = [m["name"] for m in metas]
        local = [rename.get(n, n) for n in names]
        seen, dups = set(), []
        for n in local:
            if n.upper() in seen:
                dups.append(n)
            seen.add(n.upper())
        if dups:
            raise GetDataError(f"Two loaded columns would share the name {', '.join(dups)} "
                               f"(names are case-insensitive) — rename one in the job's Columns.")
        reserved = [n for n in local if n.upper() in gsf.AUDIT_COLS]
        if reserved:
            raise GetDataError(f"Column {', '.join(reserved)} clashes with a load audit column — "
                               f"rename or skip it in the job's Columns.")
        key_sf = []
        for k in keys:
            real = _resolve_col(names, k)
            if not real:
                raise GetDataError(f"Key column {k} is not loaded from {fq}.")
            key_sf.append(real)
        wm_sf = None
        if mode == "incremental":
            wm_sf = _resolve_col(names, wm_col or "")
            if not wm_sf:
                raise GetDataError(f"Watermark column {wm_col} is not loaded from {fq}.")

        where, params = "", None
        wm_from = job.get("WATERMARK_VALUE") if (mode == "incremental" and not as_new_table) else None
        if wm_from is not None:
            # >= re-reads the boundary value; the MERGE makes that harmless and
            # it catches rows that arrived late for the last loaded day/time.
            where, params = f" WHERE {gsf.qcol(wm_sf)} >= %s", (wm_from,)
        stats["WATERMARK_FROM"] = wm_from

        # On-change jobs: the change token is read BEFORE the data query, so it
        # never claims more than the query saw; a change after it shows as a new
        # token and triggers another run. Saved as SYNCED_TOKEN on success.
        watch = job.get("WATCH_CONFIG") if job.get("TRIGGER_TYPE") == "on_change" else None
        if watch and watch.get("tables"):
            try:
                toks, errs = gw.read_tokens(cur, watch["tables"])
                tok, _, err = gw.job_token(watch["tables"], toks, errs)
                stats["SOURCE_TOKEN"] = str(tok) if tok is not None else None
                if err:
                    logger.warning(f"[get-data] run {run_id}: change token not read — {err}")
            except Exception as e:
                logger.warning(f"[get-data] run {run_id}: change token not read — {e}")

        # ONE pass over the source: the data query runs first, and the profile
        # (widths, ASCII-only, unsafe characters, checksums) reads that query's
        # stored result, so a heavy view is computed once, not twice.
        hb.step("Querying Snowflake")
        cur.execute(f"SELECT {', '.join(gsf.qcol(n) for n in names)} FROM {src}{where}", params)
        stats["SF_QUERY_ID"] = qid = getattr(cur, "sfqid", None)
        rc = getattr(cur, "rowcount", None)
        source_rows = int(rc) if rc is not None and rc >= 0 else None
        stats["SOURCE_ROWS"] = source_rows
        hb.source_rows = source_rows
        # Empty-source guard: a full replace that receives nothing while the
        # local table has data almost always means the source was emptied
        # upstream (2026-10-01: AKS_GOLD.GLD_MONTH_PLAN_APPROVED was emptied at
        # 09:31 IST and the next run wiped 3.7M local rows). Keep the data.
        before = stats.get("TARGET_ROWS_BEFORE") or 0
        if (source_rows == 0 and as_new_table and target_exists and before > 0
                and not job.get("ALLOW_EMPTY")):
            raise GetDataError(
                f"Snowflake returned 0 rows from {fq}, but {target} has {before:,}. The run was "
                f"stopped and the existing rows were kept. If the source is meant to be empty, tick "
                f"'Allow an empty Snowflake result' on the job.")
        hb.step("Profiling columns")
        profiles = _profile(sfconn, qid, metas)
        specs = _build_specs(metas, profiles, rename)
        by_sf = {s["sf_name"]: s for s in specs}

        if (job.get("LOADER_PREF") or "bulk") == "classic":
            fallback = "classic insert chosen on the job"
        else:
            fallback = gdb.fast_path_reason(specs, profiles)
        _create_stage(stage, specs)
        if fallback is None:
            hb.step(f"Bulk loading into SQL Server ({gdb.PARALLEL} parallel)")
            try:
                fetched = gdb.load_stage_bulk(cur, stage, specs, run_id,
                                              _now().strftime("%Y-%m-%d %H:%M:%S"), hb)
                stats["LOADER"] = "bulk"
            except gdb.FastPathUnsupported as e:
                # An Arrow batch the bulk path can't encode losslessly. The stage
                # is rebuilt empty, so no partial rows survive, and the classic
                # loader re-reads the same stored result.
                fallback = str(e)
                _create_stage(stage, specs)
                cur.execute(f"SELECT * FROM TABLE(RESULT_SCAN('{qid}'))")
        if fallback is not None:
            hb.step("Loading into SQL Server (classic)")
            fetched = _load_stage(cur, stage, specs, run_id, hb)
            stats["LOADER"] = "classic"
            stats["LOADER_NOTE"] = fallback
    finally:
        undo_stop()
        try:
            sfconn.close()
        except Exception:
            pass

    hb.step("Verifying row count and checksums")
    staged = _count(stage) or 0
    expected = source_rows if source_rows is not None else fetched
    stats["SOURCE_ROWS"] = expected
    stats["ROWS_LOADED"] = staged
    if staged != expected or fetched != expected:
        _drop(stage)
        raise GetDataError(
            f"Count mismatch: Snowflake returned {expected:,} rows but {staged:,} reached "
            f"SQL Server. The load was cancelled and {target} was left unchanged.")
    try:
        verified = _verify_stage(stage, specs, profiles, expected)
    except Exception:
        _drop(stage)
        raise

    wm_sql = by_sf[wm_sf]["sql_name"] if wm_sf else None
    key_sql = [by_sf[k]["sql_name"] for k in key_sf]
    new_wm = None
    if wm_sql and staged:
        with get_data_engine().connect() as c:
            new_wm = _wm_string(c.execute(text(
                f"SELECT MAX({_sql_ident(wm_sql)}) FROM dbo.[{stage}]")).scalar())
    stats["WATERMARK_TO"] = new_wm or stats.get("WATERMARK_FROM")

    changes: List[str] = []
    # View guard (20-Nov-2026): never swap in / rename into a table that breaks a SQL
    # view reading it — the run fails and the live table is kept (get_data_view_guard).
    recheck: List[str] = []
    guard_notes: List[str] = []
    if target_exists:
        hb.step("Checking views that read the table")
        if as_new_table:
            recheck, guard_notes, blocked = gvg.check_replace(stage, target)
        else:
            with get_data_engine().connect() as c:
                plan = _planned_renames(_target_columns(c, target), specs, job.get("APPLIED_COLUMN_MAP"))
            blocked = gvg.check_renames(target, plan)
        if blocked:
            _drop(stage)
            raise GetDataError(blocked)
    if as_new_table and key_sql:
        hb.step("Indexing key columns")
        _index_keys(stage, target, key_sql)
    idx_notes: List[str] = []
    if as_new_table and EXTRA_INDEXES.get(target.upper()):
        hb.step("Adding the table's indexes")
        idx_notes = _extra_indexes(stage, target)
    hb.step("Checking dates")
    bad_dates = _bad_dates(stage)
    hist_msg, hist_warn = "", []
    # Point of no return: from here the live table changes, so a Stop that
    # arrives now is noted on the run but the run finishes.
    hb.commit()
    if as_new_table:
        hb.step("Swapping in the new table")
        compare = None
        if job.get("HISTORY_ON"):
            if target_exists:
                def compare(old_table: str) -> Tuple[str, List[str]]:
                    hb.step("Saving the change history")
                    return gdh.record_after_swap(job, run_id, old_table, target)
            else:
                hist_msg = "Change history: starts with the next load (nothing to compare with yet)."
        res = _swap(stage, target, recheck, compare)
        if compare:
            hist_msg, hist_warn = res
        stats.update(ROWS_INSERTED=staged, ROWS_UPDATED=0)
        how = "first full load" if mode != "replace" and not target_exists else (
            "full reload" if full and mode != "replace" else MODE_LABEL["replace"])
    elif mode == "incremental":
        hb.step("Merging changes")
        changes = _rename_in_place(target, specs, job.get("APPLIED_COLUMN_MAP"))
        changes += _align_schema(target, specs)
        ins, upd, dup = _merge(stage, target, specs, key_sql, wm_sql)
        _drop(stage)
        stats.update(ROWS_INSERTED=ins, ROWS_UPDATED=upd)
        how = f"incremental: {ins:,} new, {upd:,} updated" + (
            f", {dup:,} duplicate key(s) in the batch kept the latest" if dup else "")
    else:
        hb.step("Appending rows")
        changes = _rename_in_place(target, specs, job.get("APPLIED_COLUMN_MAP"))
        changes += _align_schema(target, specs)
        _append(stage, target, specs)
        _drop(stage)
        stats.update(ROWS_INSERTED=staged, ROWS_UPDATED=0)
        how = MODE_LABEL["append"]
    if not as_new_table and EXTRA_INDEXES.get(target.upper()):
        idx_notes = _extra_indexes(target, target)      # lost earlier or never made: put it back

    stats["TARGET_ROWS_AFTER"] = _count(target)
    stats["NEW_WATERMARK"] = new_wm
    loader = (f"bulk copy ({gdb.auth_label()})" if stats.get("LOADER") == "bulk"
              else f"classic insert ({stats.get('LOADER_NOTE')})")
    msg = f"Loaded {staged:,} row(s) into {target} ({how}) via {loader}; {verified}."
    if cmap:
        skipped = [e["source"] for e in cmap if e.get("load", True) is False]
        msg += f" Columns: {len(rename)} renamed, {len(skipped)} skipped."
    if map_notes:
        note = "; ".join(map_notes)
        msg += " " + note[:1].upper() + note[1:] + "."
    if changes:
        msg += " Schema: " + "; ".join(changes) + "."
    if guard_notes:
        msg += " Views: " + "; ".join(guard_notes) + "."
    if idx_notes:
        msg += " Indexes: " + "; ".join(idx_notes) + "."
    if hist_msg:
        msg += " " + hist_msg
    warnings = list(hist_warn)
    if bad_dates:
        warnings.insert(0, f"{bad_dates}; they are loaded, but every read by date leaves them out")
        logger.warning(f"[get-data] {target}: {bad_dates}")
    if warnings:                                        # the pages show it in amber (gdUtils.runWarning)
        msg += f" Warning: {'; '.join(warnings)}."
    stats["MESSAGE"] = msg
    # The names the table has now — the starting point for the next in-place rename.
    stats["APPLIED_COLUMN_MAP"] = json.dumps({s["sf_name"]: s["sql_name"] for s in specs})
    if cmap:
        used = {s["sf_name"]: s["sql_name"] for s in specs}
        used.update({e["source"]: None for e in cmap if e.get("load", True) is False})
        stats["COLUMN_MAP"] = json.dumps(used)
    return stats


_AFTER_LOAD: List[Callable[[int, int], Any]] = []


def after_load(fn: Callable[[int, int], Any]) -> Callable[[int, int], Any]:
    """Register fn(job_id, run_id), called when a run of any job ends in success — for a module that acts on a job's
    new table at once (CONT% Plan › Monthly plans, 2026-12-08: "run automate after complete job related the same").
    It must return quickly (start its own thread); an error is logged, never fails the run."""
    if fn not in _AFTER_LOAD:
        _AFTER_LOAD.append(fn)
    return fn


def _after_load(job_id: int, run_id: int) -> None:
    for fn in list(_AFTER_LOAD):
        try:
            fn(job_id, run_id)
        except Exception as e:
            logger.warning(f"[get-data] after-load hook {getattr(fn, '__name__', fn)} for run {run_id}: {e}")


def execute_run(run_id: int, slot: Optional[threading.Semaphore] = None) -> Dict[str, Any]:
    """Run a started run to completion. Never raises — failures are recorded
    on the run, and a failed AUTO run is retried once if the job allows it."""
    with get_data_engine().connect() as c:
        run = c.execute(text(f"SELECT * FROM {RUN_TABLE} WHERE RUN_ID=:id"),
                        {"id": run_id}).mappings().fetchone()
    if not run:
        return {"success": False, "error": f"run {run_id} not found"}
    run = dict(run)
    job_id = int(run["JOB_ID"])
    hb = _Heartbeat(run_id, job_id).start()
    t0 = time.time()
    wait_ms = None                  # queued for a free run slot (WAIT_MS); None = no slot wait
    arch_ms = None                  # the archive step, for the 'Took …' sentence (ARCHIVE_MS is its own)
    stats: Dict[str, Any] = {}
    status, message = "failed", ""
    job = None
    try:
        if slot is not None:
            hb.step("Waiting for a free slot")
            while not slot.acquire(timeout=STOP_POLL_SEC):
                hb.check()
            wait_ms = int((time.time() - t0) * 1000)
        try:
            job = get_job(job_id, raw=True)
            if not job:
                raise GetDataError("The job was deleted before the run started.")
            stats = _sync(job, run, hb)
            status, message = "success", stats.pop("MESSAGE", "")
            # Keep archive: a dated copy of the table just loaded. Never raises —
            # a failed copy is noted on the run, the load stays.
            ta = time.time()
            arch_msg = gda.archive_after_run(job, run_id, hb)
            if arch_msg:
                arch_ms = int((time.time() - ta) * 1000)
            message = " ".join(x for x in (message, arch_msg) if x)
        finally:
            if slot is not None:
                slot.release()
    except Exception as e:
        if hb.stopped:
            # Whatever the Stop broke (cancelled query, killed bcp) surfaces here.
            status = "stopped"
            message = f"Stopped by {hb.stopped_by} during “{hb.step_text}”."
            if hb.rows_loaded:
                message += f" {hb.rows_loaded:,} rows had reached the stage table; it was dropped."
            message += f" {run['TARGET_TABLE']} was not changed."
            logger.info(f"[get-data] run {run_id} stopped by {hb.stopped_by} ({type(e).__name__}: {e})")
        elif isinstance(e, GetDataError):
            message = str(e)
            logger.warning(f"[get-data] run {run_id} failed: {e}")
        else:
            message = f"{type(e).__name__}: {e}"
            logger.exception(f"[get-data] run {run_id} crashed")
        try:
            if job:
                _drop_stage_if_owner(job_id, run_id, f"{job['TARGET_TABLE']}__STG")
        except Exception:
            pass
    finally:
        hb.stop()

    dur = int((time.time() - t0) * 1000)
    retry_at = None
    if (status == "failed" and job and run["RUN_TYPE"] == "AUTO" and int(run["ATTEMPT"]) == 1
            and job.get("RETRY_ON_FAIL") and job.get("ENABLED")):
        retry_at = _now() + timedelta(minutes=int(job.get("RETRY_DELAY_MIN") or 15))
        message += f" Retrying once at {_ist_label(retry_at)}."
    if status == "success":
        message += " " + _took(run_times(dur, arch_ms, wait_ms))
        if hb.late_stop_by:
            message += (f" Stop by {hb.late_stop_by} came after the load had started changing "
                        f"{run['TARGET_TABLE']}, so the run was finished.")

    new_wm = stats.pop("NEW_WATERMARK", None)
    source_token = stats.pop("SOURCE_TOKEN", None)
    with get_data_engine().begin() as c:
        c.execute(text(f"""
            UPDATE {RUN_TABLE} SET STATUS=:st, STEP=NULL, COMPLETED_AT={_db_now()},
                HEARTBEAT_AT={_db_now()}, DURATION_MS=:d, WAIT_MS=:w, MESSAGE=:m,
                SOURCE_ROWS=COALESCE(:src, SOURCE_ROWS), ROWS_LOADED=COALESCE(:rl, ROWS_LOADED),
                ROWS_INSERTED=:ri, ROWS_UPDATED=:ru, TARGET_ROWS_BEFORE=:tb,
                TARGET_ROWS_AFTER=:ta, WATERMARK_FROM=:wf, WATERMARK_TO=:wt, SF_QUERY_ID=:q,
                LOADER=:ld, COLUMN_MAP=:cm
            WHERE RUN_ID=:id
        """), {"st": status, "d": dur, "w": wait_ms, "m": message[:4000],
               "src": stats.get("SOURCE_ROWS"), "rl": stats.get("ROWS_LOADED"),
               "ri": stats.get("ROWS_INSERTED"), "ru": stats.get("ROWS_UPDATED"),
               "tb": stats.get("TARGET_ROWS_BEFORE"), "ta": stats.get("TARGET_ROWS_AFTER"),
               "wf": stats.get("WATERMARK_FROM"), "wt": stats.get("WATERMARK_TO"),
               "q": stats.get("SF_QUERY_ID"), "ld": stats.get("LOADER"),
               "cm": stats.get("COLUMN_MAP"), "id": run_id})
        c.execute(text(f"""
            UPDATE {JOB_TABLE} SET LAST_RUN_AT={_db_now()}, LAST_STATUS=:st,
                LAST_ROWS=:rows, LAST_MESSAGE=:m,
                WATERMARK_VALUE = CASE WHEN :st = 'success' AND :wm IS NOT NULL THEN :wm
                                       ELSE WATERMARK_VALUE END,
                RETRY_AT = CASE WHEN :st = 'success' THEN NULL ELSE COALESCE(:retry, RETRY_AT) END,
                APPLIED_COLUMN_MAP = CASE WHEN :st = 'success' AND :acm IS NOT NULL THEN :acm
                                          ELSE APPLIED_COLUMN_MAP END,
                SYNCED_TOKEN = CASE WHEN :st = 'success' AND :tok IS NOT NULL THEN :tok
                                    ELSE SYNCED_TOKEN END,
                -- an on-change job is re-checked on the next tick, so its status is current
                NEXT_CHECK_AT = CASE WHEN TRIGGER_TYPE = 'on_change' THEN NULL ELSE NEXT_CHECK_AT END
            WHERE JOB_ID=:jid
        """), {"st": status, "rows": stats.get("ROWS_LOADED") if status == "success" else None,
               "m": message[:1000], "wm": new_wm, "retry": retry_at,
               "acm": stats.get("APPLIED_COLUMN_MAP"), "tok": source_token, "jid": job_id})
        c.execute(text(f"""
            UPDATE {JOB_TABLE} SET LOCK_RUN_ID=NULL, LOCK_HEARTBEAT=NULL
            WHERE JOB_ID=:jid AND LOCK_RUN_ID=:rid
        """), {"jid": job_id, "rid": run_id})
    logger.info(f"[get-data] run {run_id} ({run['RUN_TYPE']}) {status}: {message}")
    if status == "failed":
        _mail(gdn.run_failed, run_id, retry_at)
    elif status == "success":
        _mail(gdn.run_succeeded, run_id)       # mails RESOLVED when it ended a run of failures
        _after_load(job_id, run_id)            # the job is unlocked: a module may read its table now
    return {"success": status == "success", "run_id": run_id, "status": status, "message": message}


# ── History ──────────────────────────────────────────────────────────────────
def _ist_day_bounds(d_from: Optional[str], d_to: Optional[str]) -> Tuple[Optional[datetime], Optional[datetime]]:
    lo = hi = None
    if d_from:
        lo = datetime.fromisoformat(str(d_from)[:10]) - ist_time.stored_offset(PART)
    if d_to:
        hi = datetime.fromisoformat(str(d_to)[:10]) + timedelta(days=1) - ist_time.stored_offset(PART)
    return lo, hi


NO_CATEGORY = "__NONE__"          # the Run History filter value for jobs without a category


def _run_row(r) -> Dict[str, Any]:
    """A run for the API, with where its time went: LOAD_MS (Get Data's own time),
    ARCHIVE_MS (the archive step), WAIT_MS (queued for a slot); DURATION_MS = all of it."""
    d = _row(r)
    t = run_times(d.get("DURATION_MS"), d.get("ARCHIVE_MS"), d.get("WAIT_MS"),
                  d.get("ARCHIVE_STATUS"), d.get("MESSAGE"))
    if t["TOTAL_MS"] is not None:
        d.update({"LOAD_MS": t["LOAD_MS"], "ARCHIVE_MS": t["ARCHIVE_MS"], "WAIT_MS": t["WAIT_MS"]})
    return d


def list_runs(date_from: Optional[str] = None, date_to: Optional[str] = None,
              job_id: Optional[int] = None, run_type: Optional[str] = None,
              status: Optional[str] = None, limit: int = 200, offset: int = 0,
              category: Optional[str] = None) -> Dict[str, Any]:
    ensure_tables()
    lo, hi = _ist_day_bounds(date_from, date_to)
    where, params = ["1=1"], {}
    if category == NO_CATEGORY:
        where.append(f"JOB_ID IN (SELECT JOB_ID FROM {JOB_TABLE} WHERE CATEGORY IS NULL)")
    elif category:
        where.append(f"JOB_ID IN (SELECT JOB_ID FROM {JOB_TABLE} WHERE CATEGORY = :cat)")
        params["cat"] = str(category)
    if lo:
        where.append("STARTED_AT >= :lo"); params["lo"] = lo
    if hi:
        where.append("STARTED_AT < :hi"); params["hi"] = hi
    if job_id:
        where.append("JOB_ID = :jid"); params["jid"] = int(job_id)
    if run_type and run_type.upper() in ("AUTO", "MANUAL"):
        where.append("RUN_TYPE = :rt"); params["rt"] = run_type.upper()
    if status and status.lower() in ("running", "success", "failed", "skipped", "stopped"):
        where.append("STATUS = :st"); params["st"] = status.lower()
    w = " AND ".join(where)
    lim = max(1, min(int(limit or 200), 2000))
    off = max(0, int(offset or 0))
    with get_data_engine().connect() as c:
        rows = c.execute(text(f"""
            SELECT RUN_ID, JOB_ID, JOB_NAME, SOURCE_TYPE, SOURCE_OBJECT, TARGET_TABLE, LOAD_MODE,
                   RUN_TYPE, TRIGGERED_BY, ATTEMPT, FULL_RELOAD, STATUS, STEP, SOURCE_ROWS,
                   ROWS_LOADED, ROWS_INSERTED, ROWS_UPDATED, TARGET_ROWS_BEFORE, TARGET_ROWS_AFTER,
                   WATERMARK_FROM, WATERMARK_TO, SF_QUERY_ID, LOADER, STARTED_AT, HEARTBEAT_AT,
                   COMPLETED_AT, DURATION_MS, MESSAGE, STOP_REQUESTED_AT, STOP_REQUESTED_BY,
                   MAIL_STATUS, MAIL_NOTE,
                   ARCHIVE_DATE, ARCHIVE_ROWS, ARCHIVE_STATUS, ARCHIVE_MS, WAIT_MS,
                   HISTORY_ROWS, HISTORY_STATUS,
                   (SELECT j.CATEGORY FROM {JOB_TABLE} j WHERE j.JOB_ID = r.JOB_ID) AS CATEGORY
            FROM {RUN_TABLE} r WHERE {w}
            ORDER BY RUN_ID DESC OFFSET {off} ROWS FETCH NEXT {lim} ROWS ONLY
        """), params).mappings().fetchall()
        s = c.execute(text(f"""
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN RUN_TYPE='AUTO' THEN 1 ELSE 0 END) AS auto_runs,
                   SUM(CASE WHEN RUN_TYPE='MANUAL' THEN 1 ELSE 0 END) AS manual_runs,
                   SUM(CASE WHEN STATUS='success' THEN 1 ELSE 0 END) AS success,
                   SUM(CASE WHEN STATUS='failed' THEN 1 ELSE 0 END) AS failed,
                   SUM(CASE WHEN STATUS='skipped' THEN 1 ELSE 0 END) AS skipped,
                   SUM(CASE WHEN STATUS='stopped' THEN 1 ELSE 0 END) AS stopped,
                   SUM(CASE WHEN STATUS='running' THEN 1 ELSE 0 END) AS running,
                   SUM(CASE WHEN STATUS='success' THEN ROWS_LOADED ELSE 0 END) AS rows_loaded
            FROM {RUN_TABLE} WHERE {w}
        """), params).mappings().fetchone()
    summary = {k: int(v or 0) for k, v in dict(s).items()}
    return {"items": [_run_row(r) for r in rows], "total": summary["total"], "summary": summary}


def get_run(run_id: int) -> Optional[Dict[str, Any]]:
    ensure_tables()
    with get_data_engine().connect() as c:
        r = c.execute(text(f"SELECT * FROM {RUN_TABLE} WHERE RUN_ID=:id"),
                      {"id": run_id}).mappings().fetchone()
    return _run_row(r) if r else None


def overview() -> Dict[str, Any]:
    ensure_tables()
    off = ist_time.stored_offset(PART)
    today_lo = datetime.combine((_now() + off).date(), dtime()) - off
    week_lo = today_lo - timedelta(days=6)
    with get_data_engine().connect() as c:
        jobs = c.execute(text(f"""
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN ENABLED=1 THEN 1 ELSE 0 END) AS enabled,
                   SUM(CASE WHEN ENABLED=1 AND TRIGGER_TYPE='schedule' THEN 1 ELSE 0 END) AS scheduled,
                   SUM(CASE WHEN LOCK_RUN_ID IS NOT NULL THEN 1 ELSE 0 END) AS running
            FROM {JOB_TABLE}
        """)).mappings().fetchone()
        today = c.execute(text(f"""
            SELECT COUNT(*) AS runs,
                   SUM(CASE WHEN STATUS='success' THEN 1 ELSE 0 END) AS success,
                   SUM(CASE WHEN STATUS='failed' THEN 1 ELSE 0 END) AS failed,
                   SUM(CASE WHEN STATUS='running' THEN 1 ELSE 0 END) AS running,
                   SUM(CASE WHEN RUN_TYPE='AUTO' THEN 1 ELSE 0 END) AS auto_runs,
                   SUM(CASE WHEN RUN_TYPE='MANUAL' THEN 1 ELSE 0 END) AS manual_runs,
                   SUM(CASE WHEN STATUS='success' THEN ROWS_LOADED ELSE 0 END) AS rows_loaded
            FROM {RUN_TABLE} WHERE STARTED_AT >= :lo
        """), {"lo": today_lo}).mappings().fetchone()
        nxt = c.execute(text(f"""
            SELECT TOP 5 JOB_ID, JOB_NAME, NEXT_RUN_AT, RETRY_AT, TARGET_TABLE FROM {JOB_TABLE}
            WHERE ENABLED=1 AND (NEXT_RUN_AT IS NOT NULL OR RETRY_AT IS NOT NULL)
            ORDER BY CASE WHEN RETRY_AT IS NOT NULL AND (NEXT_RUN_AT IS NULL OR RETRY_AT < NEXT_RUN_AT)
                          THEN RETRY_AT ELSE NEXT_RUN_AT END
        """)).mappings().fetchall()
        fails = c.execute(text(f"""
            SELECT TOP 5 RUN_ID, JOB_ID, JOB_NAME, RUN_TYPE, STARTED_AT, MESSAGE FROM {RUN_TABLE}
            WHERE STATUS='failed' AND STARTED_AT >= :lo ORDER BY RUN_ID DESC
        """), {"lo": week_lo}).mappings().fetchall()
        days = c.execute(text(f"""
            SELECT CAST(DATEADD(MINUTE, 330, STARTED_AT) AS DATE) AS run_day,
                   SUM(CASE WHEN RUN_TYPE='AUTO' THEN 1 ELSE 0 END) AS auto_runs,
                   SUM(CASE WHEN RUN_TYPE='MANUAL' THEN 1 ELSE 0 END) AS manual_runs,
                   SUM(CASE WHEN STATUS='failed' THEN 1 ELSE 0 END) AS failed,
                   SUM(CASE WHEN STATUS='success' THEN ROWS_LOADED ELSE 0 END) AS rows_loaded
            FROM {RUN_TABLE} WHERE STARTED_AT >= :lo
            GROUP BY CAST(DATEADD(MINUTE, 330, STARTED_AT) AS DATE) ORDER BY run_day
        """), {"lo": week_lo}).mappings().fetchall()
    ints = lambda m: {k: int(v or 0) for k, v in dict(m).items()}
    return {
        "jobs": ints(jobs), "today": ints(today),
        "next_runs": [_row(r) for r in nxt],
        "recent_failures": [_row(r) for r in fails],
        "last_7_days": [{"day": str(r["run_day"]), "auto_runs": int(r["auto_runs"] or 0),
                         "manual_runs": int(r["manual_runs"] or 0), "failed": int(r["failed"] or 0),
                         "rows_loaded": int(r["rows_loaded"] or 0)} for r in days],
        "snowflake": gsf.status(),
        "sources": [
            {"key": "snowflake", "label": "Snowflake", "status": "active"},
            {"key": "excel", "label": "Excel", "status": "planned", "phase": 2},
            {"key": "datav2", "label": "DataV2", "status": "planned", "phase": 3},
            {"key": "sap", "label": "SAP", "status": "planned", "phase": 4},
        ],
    }
