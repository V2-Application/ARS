"""
CONT% Plan — the monthly CONT% plans kept in Snowflake, loaded by Get Data jobs, used by hand and on their own.

User, 2026-12-04: "TABLES RELATED THE SAME IN SNOWFLAKE" — RNG_SEG SEG, YARN_02 MVGR, SZ SZ, VND_CD VND, WEAVE_2 YRN,
FIT FIT, CLR CLR — "FORMAT TYPE IS WIDE SO THAT TAKE LESS TIME AND RUN FAST" — "I WOULD LIKE TO RUN FROM THERE AS
WELL AS AUTO". User, 2026-12-07: "instead of snowflake monthly plan all job establish into get data so that can track
each and every job in get data … create job into get data and perform … upsert or can truncate or load etc. as expert
suggest me what is better for me".

How the data comes (found 2026-12-07):
  Snowflake  the planners keep each grid's plan WIDE in V2RETAIL.AKS_SILVER — SLV_MTF_ST_CONT_<X>_W (stores) and
             SLV_MTF_CONT_<X>_W (RDCs: RDC_CD, SSN …): one row per ST_CD × MAJ_CAT × SUB_VALUE, twelve month columns
             M0 … M11 from FIRST_MONTH_DATE (a fraction). The key is unique, FIRST_MONTH_DATE is one date (2026-12-01),
             6.04 M rows in all; the long VW_MTF_CONT_* views make 72.5 M rows of the same numbers. A table is rebuilt
             whole when the planners publish (SEG: all 1.19 M rows stamped 03-Dec 16:14–16:16).
  Get Data   one view per grid V2RETAIL.ARS_GETDATA.V_GD_CONT_<X> over the planners' vertical view
             V2RETAIL.AKS_SILVER.VW_MTF_CONT_<X> and one job per grid CONT_PLAN_<GRID> → Rep_Data SF_CONT_<X>.
             User, 2026-12-08: "have a vw tables in sf ... create separate view into ARS_GETDATA only current month data
             only not all", then "in job get data complete relevant columns only without change format. only cap
             plan_month. conversion of data after get data based on requirement wide/long":
               view       the planners' rows as they are — SRC, ST_CD, MAJ_CAT, SUB_VALUE, MONTH_DATE, CONT_PCT,
                          UPDATED_AT (RAW_COLS; SSN / MONTH_YEAR left out) — only the month running now (IST:
                          MONTH_DATE = the 1st; the month changes at 00:00 IST on the 1st). No pivot, no × 100: CONT_PCT
                          stays the planners' fraction. VW_MTF_CONT_<X> = store rows (SLV_MTF_ST_CONT_<X>) + RDC rows
                          (SLV_MTF_CONT_<X>, RDC_CD as ST_CD); VND and CLR have RDC rows only. Dec-2026: 6.50 M rows.
               load mode  Full replace — stage, check counts + checksums, swap at once. Not upsert: the planners rebuild
                          the whole table, so an upsert touches every row anyway, and it never deletes — a plan they drop
                          would stay. Not a plain truncate + load: a failed load would leave the table empty or half full.
                          An empty source (no month running now in Snowflake) is refused: the last good table stays.
               key        MAJ_CAT, ST_CD, SUB_VALUE (the clustered index; unique — checked 08-Dec)
               trigger    the job's own, set in Get Data › Sync Jobs (user, 2026-12-08: "already implemented schedule
                          in get job than why using here"). A job made here starts On a schedule, daily 00:15, 11:00,
                          14:00, 17:00 IST (00:15 brings a new month); setup never changes an existing job's trigger.
                          Every load is in Get Data › Runs; a failed one keeps the last good table.
             setup_jobs() makes the missing ones and brings the others to the view and key (admins: CONT% Plan ›
             Monthly plans › Set up jobs).
             A new month: a table still holding an earlier month is loaded again by the 5-minute beat (month_loads, at
             most hourly per grid) — whatever the trigger.
  CONT%      the conversion happens here, after the load: the month's rows (SUB_VALUE, CONT_PCT × 100 = %) become one
             plan per ST_CD × MAJ_CAT — the whole plan (a value it does not list becomes 0%), checked like an upload —
             then compared with Master_CONT_<grid> in its own format; Download gives the month Wide or Long. Tables of
             the earlier views still read (one month Wide: value columns + NEW_VALUES; one month Long: VALUE, CONT_PCT
             in %; 12 months: column M<k>, k = months from FIRST_MONTH_DATE, × 100). A table holding another month is
             refused with the month it holds.

Links (ARS_CONT_SF_SOURCE, one per grid; the seven above are seeded when the table is made, after each load ON, for approval; admins change
them in CONT% Plan › Monthly plans › Settings). Which grids: the list is the table's, not the code's (2026-12-10) — Add grid
(add_grid: a CONT% grid + the planners' VW_MTF_CONT_<X>, SF_NAME = X; checked, then Set up jobs makes its view, job and
first load) and Remove (remove_grid: the link deleted, its Get Data job switched off; job, table, view, history,
Master_CONT and sent requests kept). The flow (user, 2026-12-08: "get data from sf and compare with local master cont
table and update only ... when execute job than perform"): the Get Data job loads (its schedule) → the month is
compared with Master_CONT_<grid> → only the plans that changed are updated.
  GD_JOB_ID     the Get Data job (NULL = the job that loads V_GD_CONT_<X>)
  ON_LOAD       1 (default) = when the job's load ends the month is compared and the changed plans updated — at
                once (Get Data's after-load hook, on_gd_load; user, 2026-12-08: "run automate after complete job related the
                same"), every load: scheduled, source change or run by hand (Run now / a 'Manual only' job; 2026-12-10),
                the 5-minute beat catching one it missed; 0 = by hand only (Update now)
Load errors (2026-12-10: "also validate error"): a value given twice in a plan with different numbers, or a blank ST_CD /
MAJ_CAT, makes that plan an ERROR of the run and of Compare — left out, today's plan stays — beside the check's own
errors (not 100%, below 0 / above 100%, store not in the master, values of another grid).
  UPDATE_MODE   SUBMIT — the changed plans go to the approvers as a 'Snowflake auto' request (Settings › Approvals)
                APPLY  — written to the plan table at once, without approval (the request, log and history say so)
  FIX / ALLOW_NEW / ALLOW_UNLISTED — the upload's choices (new values allowed: the monthly plan names new vendors / sizes)
A run after a load with the same numbers as the last run (same month, same plans) is NO_CHANGE, nothing made — unless
the grid's auto request still waiting is out of date (the plan table changed under it, e.g. a Data Management upload;
it can never be approved): then the run goes on, checks the month against today's plans and makes a fresh request
(2026-12-14, REQ-25 CLR waited out of date for days while every run said NO_CHANGE). A new run
withdraws the earlier auto request of the grid still waiting. A failed run after a load is tried again after 30
minutes, three times a day. Every run is logged in ARS_CONT_SF_RUN (the load it read, its counts, the problem plans).

By hand: Compare (everyone) shows the month against the plan table, nothing written; Update now (admins) runs the link on
the job's last load, now; the upload window's source "Monthly plan (Get Data)" checks a month like a file and makes the
user's own draft (their data scope).
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.core import ist_time
from app.core.ist_time import STEP1, now_ist
from app.services import cont_plan as cp

SRC = "ARS_CONT_SF_SOURCE"
RUN = "ARS_CONT_SF_RUN"
SOURCE = "SNOWFLAKE"
MODES = ("SUBMIT", "APPLY")
MODE_TEXT = {"SUBMIT": "Send for approval", "APPLY": "Update directly (no approval)"}
AUTO_USER, AUTO_NAME = "snowflake.auto", "Snowflake auto"
MAX_SF_PLANS = 400_000           # a request from a monthly plan holds a whole grid (WEAVE_2 313k plans)
RETRY_MIN, TRIES = 30, 3         # a failed auto run: again after 30 minutes, three tries a day
LOCK_STALE = timedelta(hours=2)  # a run lock older than this is a dead run's
DETAIL_ROWS = 2000               # problem plans kept with a run

# ── the Get Data jobs ────────────────────────────────────────────────────────
SILVER = "V2RETAIL.AKS_SILVER."
SILVER_DB, SILVER_SCHEMA = "V2RETAIL", "AKS_SILVER"
SOURCE_PREFIX = "VW_MTF_CONT_"               # the planners' monthly plan views: VW_MTF_CONT_<X>
GD_VIEWS = "V2RETAIL.ARS_GETDATA."           # get_data_snowflake GD_DATABASE.GD_SCHEMA
# the first seven grids and their VW_MTF_CONT_<X> — only the seed of the links (SF_NAME); since 2026-12-10 an admin adds
# or removes a grid on the Monthly plans tab (add_grid / remove_grid)
SPECS = [("RNG_SEG", "SEG"), ("M_YARN_02", "MVGR"), ("SZ", "SZ"), ("M_VND_CD", "VND"), ("WEAVE_2", "YRN"),
         ("FIT", "FIT"), ("CLR", "CLR")]
SPEC = dict(SPECS)
MONTH_COLS = [f"M{i}" for i in range(12)]
NEED12 = ("ST_CD", "MAJ_CAT", "SUB_VALUE", "FIRST_MONTH_DATE", *MONTH_COLS, "UPDATED_AT")   # the 12-month tables (07-Dec)
JOB_CATEGORY = "CONT PLAN"
GD_JOB, GD_RUN = "GD_JOB", "GD_RUN"
# the view: the planners' rows as they are, the month running now only (2026-12-08)
RAW_COLS = ("SRC", "ST_CD", "MAJ_CAT", "SUB_VALUE", "MONTH_DATE", "CONT_PCT", "UPDATED_AT")
KEY_COLS = ["MAJ_CAT", "ST_CD", "SUB_VALUE"]
NEED_RAW = ("ST_CD", "MAJ_CAT", "SUB_VALUE", "MONTH_DATE", "CONT_PCT")
MONTH_NOW_SF = "DATE_TRUNC('MONTH', CONVERT_TIMEZONE('Asia/Kolkata', CURRENT_TIMESTAMP())::DATE)"   # IST
DEFAULT_SCHEDULE = {"freq": "daily", "times": ["00:15", "11:00", "14:00", "17:00"]}   # IST, a job made here; 00:15 = a new month
FIXED = ("SRC", "ST_CD", "MAJ_CAT", "PLAN_MONTH", "NEW_VALUES", "UPDATED_AT")
# a table of the one-month Wide view (08-Dec, before the raw view): its value columns are every column but these
RESERVED = set(FIXED) | {"VALUE", "CONT", "SUB_VALUE", "FIRST_MONTH_DATE", *MONTH_COLS} | set(cp.PCT_COLS) | cp.NOT_VALUE
MONTH_USER = "cont-plan.new-month"
MONTH_LOAD_GAP = timedelta(minutes=60)    # a new month's load of a grid: at most once an hour


def view_name(x: str) -> str:
    return f"V_GD_CONT_{x}"


def view_object(x: str) -> str:
    return GD_VIEWS + view_name(x)


def target_table(x: str) -> str:
    return f"SF_CONT_{x}"


def job_name(grid_name: str) -> str:
    return f"CONT_PLAN_{grid_name}"


def source_view(x: str) -> str:
    """The planners' vertical view of a grid, the Get Data view's source (user, 2026-12-08: "have a vw tables in sf
    ... create separate view into ARS_GETDATA only current month data only not all"): VW_MTF_CONT_<X> = store rows
    (SLV_MTF_ST_CONT_<X>, SRC 'STORE') + RDC rows (SLV_MTF_CONT_<X>, RDC_CD as ST_CD, SRC 'RDC'); VND and CLR have RDC
    rows only. One row per ST_CD × MAJ_CAT × SUB_VALUE × MONTH_DATE (the 1st of the month; SSN not in the key);
    CONT_PCT is a FRACTION (0-1) despite its name. Same numbers as the wide _W tables (FIT Dec: 981,251 rows, 0 apart)."""
    return f"{SILVER}VW_MTF_CONT_{x}"


def watch_tables(x: str) -> List[str]:
    """The planners' wide tables, published with the long ones VW_MTF_CONT_<X> reads — a job set to 'When the source
    changes' in Get Data watches these (the 07-Dec jobs do)."""
    return [f"{SILVER}SLV_MTF_ST_CONT_{x}_W", f"{SILVER}SLV_MTF_CONT_{x}_W"]


def view_sql(x: str) -> str:
    """The grid's Get Data view (user, 2026-12-08: "in job get data complete relevant columns only without change
    format. only cap plan_month"): the planners' rows of VW_MTF_CONT_<X> as they are (RAW_COLS — CONT_PCT the
    fraction, one row per ST_CD × MAJ_CAT × SUB_VALUE), the month running now (IST) only. Converted after the load
    (read_month: × 100, one plan per ST_CD × MAJ_CAT)."""
    return (f"SELECT {', '.join(RAW_COLS)}\n"
            f"  FROM {source_view(x)}\n"
            f" WHERE MONTH_DATE = {MONTH_NOW_SF}")


def _order_values(values: Iterable[str], size: bool, weight: Optional[Dict[str, float]] = None) -> List[str]:
    """Values in the order people read them: sizes in size order, the others by weight (biggest first) then A-Z."""
    vals = list(values)
    if size:
        return sorted(vals, key=lambda v: (cp.size_set(v), cp._size_order(v)))
    w = weight or {}
    return sorted(vals, key=lambda v: (-w.get(v, 0.0), cp._vkey(v)))


def key_cols() -> List[str]:
    return list(KEY_COLS)


def job_payload(grid_name: str, x: str) -> Dict[str, Any]:
    """A new job as Get Data › Sync Jobs saves it (get_data_sync_service.create_job): Full replace of the grid's view,
    keyed MAJ_CAT, ST_CD, SUB_VALUE, On a schedule — daily 00:15, 11:00, 14:00, 17:00 IST (DEFAULT_SCHEDULE). Its schedule is
    Get Data's from then on: Get Data › Sync Jobs changes it, setup never does."""
    p = {
        "job_name": job_name(grid_name),
        "description": (f"Monthly CONT% plan of grid {grid_name}: the month running now of Snowflake VW_MTF_CONT_{x} "
                        f"as it is (store + RDC rows, CONT_PCT a fraction) - converted by CONT% Plan > Monthly plans"),
        "source_object": view_object(x), "target_table": target_table(x), "use_prefix": False,
        "load_mode": "replace", "key_cols": key_cols(),
        "retry_on_fail": True, "retry_delay_min": 15, "enabled": True, "loader": "bulk", "allow_empty": False,
        "category": JOB_CATEGORY,
        "trigger_type": "schedule", "schedule_config": {"freq": DEFAULT_SCHEDULE["freq"],
                                                         "times": list(DEFAULT_SCHEDULE["times"])},
    }
    return p


def _job_needs(j: Dict[str, Any], want: Dict[str, Any]) -> List[str]:
    """What of the job (Get Data's raw row) is not as CONT% needs: its key. Its trigger is Get Data's own."""
    return ["key"] if [str(k).upper() for k in (j.get("KEY_COLS") or [])] != want["key_cols"] else []


def _job_payload_now(j: Dict[str, Any], want: Dict[str, Any]) -> Dict[str, Any]:
    """The job as it is (Get Data › Sync Jobs may have changed its trigger, retry, archive …) with what CONT% needs
    set: the key and the description."""
    return {"job_name": j["JOB_NAME"], "description": want["description"], "source_object": j["SOURCE_OBJECT"],
            "target_table": j["TARGET_TABLE"], "use_prefix": bool(j.get("USE_PREFIX")),
            "target_prefix": j.get("TARGET_PREFIX"), "load_mode": j.get("LOAD_MODE") or "replace",
            "key_cols": want["key_cols"], "watermark_col": j.get("WATERMARK_COL"),
            "trigger_type": j.get("TRIGGER_TYPE") or "manual", "schedule_config": j.get("SCHEDULE_CONFIG"),
            "watch_config": j.get("WATCH_CONFIG"), "retry_on_fail": bool(j.get("RETRY_ON_FAIL")),
            "retry_delay_min": j.get("RETRY_DELAY_MIN") or 15, "enabled": bool(j.get("ENABLED")),
            "loader": j.get("LOADER_PREF") or "bulk", "allow_empty": bool(j.get("ALLOW_EMPTY")),
            # a new key = another view: a column map of the old columns would not fit
            "column_map": j.get("COLUMN_MAP") if "key" not in _job_needs(j, want) else None,
            "category": j.get("CATEGORY") or JOB_CATEGORY,
            "archive_on": bool(j.get("ARCHIVE_ON")), "archive_days": j.get("ARCHIVE_DAYS"),
            "archive_date_col": j.get("ARCHIVE_DATE_COL")}


def _push_job(job_id: int, payload: Dict[str, Any], user: str) -> Dict[str, Any]:
    """Save the job in Get Data (its own update: checks, change tokens, next run)."""
    from app.services import get_data_sync_service as gds
    return gds.update_job(int(job_id), payload, user)


def _gd_at(v) -> Optional[str]:
    """A Get Data time (its stored clock: UTC until the IST switch) as IST text."""
    if not v:
        return None
    if not isinstance(v, datetime):
        return str(v)[:19]
    return (v + ist_time.stored_offset(STEP1)).isoformat(sep=" ", timespec="seconds")


def job_state(conn, job_id: Optional[int]) -> Optional[Dict[str, Any]]:
    """A Get Data job as this page shows it: name, source, table, on, running now, its last good load (LOAD_ID,
    LOADED_AT IST, LOADED_ROWS) and its last finished run. None when there is no such job."""
    if not job_id or not cp._exists(conn, GD_JOB):
        return None
    j = conn.execute(text(f"SELECT JOB_ID, JOB_NAME, SOURCE_OBJECT, TARGET_TABLE, ENABLED, TRIGGER_TYPE, SCHEDULE_CONFIG, "
                          f"LOCK_RUN_ID FROM [{GD_JOB}] WHERE JOB_ID = :j"), {"j": int(job_id)}).mappings().first()
    if not j:
        return None
    d = {k: j[k] for k in ("JOB_ID", "JOB_NAME", "SOURCE_OBJECT", "TARGET_TABLE", "TRIGGER_TYPE")}
    try:                                                # the job's own schedule (on_change: its safety run)
        d["SCHEDULE_CONFIG"] = json.loads(j["SCHEDULE_CONFIG"]) if j["SCHEDULE_CONFIG"] else None
    except ValueError:
        d["SCHEDULE_CONFIG"] = None
    d.update(ENABLED=bool(j["ENABLED"]), RUNNING=j["LOCK_RUN_ID"] is not None,
             RUN_NOW=int(j["LOCK_RUN_ID"]) if j["LOCK_RUN_ID"] is not None else None,
             LOAD_ID=None, LOADED_AT=None, LOADED_ROWS=None, LAST_RUN_ID=None, LAST_STATUS=None, LAST_AT=None,
             LAST_MESSAGE=None)
    if cp._exists(conn, GD_RUN):
        ok = conn.execute(text(f"SELECT TOP 1 RUN_ID, COMPLETED_AT, ROWS_LOADED FROM [{GD_RUN}] WHERE JOB_ID = :j "
                               f"AND STATUS = 'success' ORDER BY RUN_ID DESC"), {"j": int(job_id)}).first()
        if ok:
            d.update(LOAD_ID=int(ok[0]), LOADED_AT=_gd_at(ok[1]), LOADED_ROWS=int(ok[2] or 0))
        last = conn.execute(text(f"SELECT TOP 1 RUN_ID, STATUS, COMPLETED_AT, MESSAGE FROM [{GD_RUN}] WHERE JOB_ID = :j "
                                 f"AND STATUS <> 'running' ORDER BY RUN_ID DESC"), {"j": int(job_id)}).first()
        if last:
            d.update(LAST_RUN_ID=int(last[0]), LAST_STATUS=last[1], LAST_AT=_gd_at(last[2]),
                     LAST_MESSAGE=(str(last[3])[:500] if last[3] else None))
    return d


def _load_how(conn, load_id: Optional[int]) -> str:
    """How a Get Data load started, for a run's text: ' (Run now by X)', ' (scheduled)' or the source-change label."""
    if not load_id or not cp._exists(conn, GD_RUN):
        return ""
    r = conn.execute(text(f"SELECT RUN_TYPE, TRIGGERED_BY FROM [{GD_RUN}] WHERE RUN_ID = :r"), {"r": int(load_id)}).first()
    if not r:
        return ""
    by = str(r[1] or "").strip()
    if str(r[0] or "").upper() == "MANUAL":
        return f" (Run now by {by})" if by else " (Run now)"
    return " (scheduled)" if by in ("", "scheduler") else f" ({by})"


def _default_job(conn, grid_name: str, x: Optional[str] = None) -> Optional[int]:
    """The job that loads the grid's own Get Data view (V_GD_CONT_<X>; x = the link's SF_NAME), if one does."""
    x = x or SPEC.get(grid_name)
    if not x or not cp._exists(conn, GD_JOB):
        return None
    jid = conn.execute(text(f"SELECT TOP 1 JOB_ID FROM [{GD_JOB}] WHERE UPPER(SOURCE_OBJECT) = :o ORDER BY JOB_ID"),
                       {"o": view_object(x).upper()}).scalar()
    return int(jid) if jid is not None else None


# ── tables ───────────────────────────────────────────────────────────────────
LINK_COLS = (                                           # the link's view and job (2026-12-08)
    ("VIEW_AT", "DATETIME2 NULL"),                      # the view made / checked by Set up jobs
    ("VIEW_BY", "NVARCHAR(100) NULL"),
    ("MONTH_LOAD_AT", "DATETIME2 NULL"),                # the last load started for a new month (month_loads)
    ("SF_NAME", "NVARCHAR(64) NULL"),                   # X of the planners' VW_MTF_CONT_<X> (2026-12-10; NULL = SPECS)
)


def ensure_tables(conn) -> None:
    """The links and the run log, created on the first write; the seven links seeded when the table is made — after
    each load on, for approval (user, 2026-12-08: "run automate after complete job"). Never seeded again: a grid an
    admin removed stays removed (2026-12-10)."""
    made = not cp._exists(conn, SRC)
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{SRC}', 'U') IS NULL
            CREATE TABLE dbo.{SRC} (
                GRID            NVARCHAR(64)   NOT NULL CONSTRAINT PK_{SRC} PRIMARY KEY,
                GD_JOB_ID       INT            NULL,      -- the Get Data job (NULL: the one on V_GD_CONT_<X>)
                ON_LOAD         BIT            NOT NULL CONSTRAINT DF_{SRC}_ONLOAD DEFAULT 1,  -- update after each load
                UPDATE_MODE     NVARCHAR(10)   NOT NULL CONSTRAINT DF_{SRC}_MODE DEFAULT 'SUBMIT',  -- SUBMIT / APPLY
                FIX             NVARCHAR(16)   NOT NULL CONSTRAINT DF_{SRC}_FIX DEFAULT 'none',
                ALLOW_NEW       BIT            NOT NULL CONSTRAINT DF_{SRC}_NEW DEFAULT 1,
                ALLOW_UNLISTED  BIT            NOT NULL CONSTRAINT DF_{SRC}_UNL DEFAULT 0,
                LAST_LOAD_ID    BIGINT         NULL,      -- the Get Data load (GD_RUN) the last run acted on
                NEXT_TRY_AT     DATETIME2      NULL,      -- a failed auto run: not before (IST)
                LAST_STAMP      NVARCHAR(100)  NULL,      -- month | hash of the numbers the last run acted on
                LAST_RUN_ID     INT            NULL,
                RUN_LOCK        NVARCHAR(40)   NULL,
                RUN_LOCK_AT     DATETIME2      NULL,
                UPDATED_BY      NVARCHAR(100)  NULL,
                UPDATED_AT      DATETIME2      NULL)
    """))
    for col, ddl in LINK_COLS:                          # 2026-12-08: a table made before them gets them
        if conn.execute(text(f"SELECT COL_LENGTH('dbo.{SRC}', '{col}')")).scalar() is None:
            conn.execute(text(f"ALTER TABLE dbo.{SRC} ADD {col} {ddl}"))
            if col == "SF_NAME":                         # 2026-12-10: the seven already listed get their view's X
                conn.execute(text(f"UPDATE dbo.{SRC} SET SF_NAME = :x WHERE GRID = :g AND SF_NAME IS NULL"),
                             [{"g": g, "x": x} for g, x in SPECS])
    conn.execute(text(f"""
        IF OBJECT_ID('dbo.{RUN}', 'U') IS NULL
        BEGIN
            CREATE TABLE dbo.{RUN} (
                RUN_ID      INT IDENTITY(1,1) CONSTRAINT PK_{RUN} PRIMARY KEY,
                GRID        NVARCHAR(64)   NOT NULL,
                GD_JOB_ID   INT            NULL,
                GD_TABLE    NVARCHAR(128)  NULL,       -- the job's Rep_Data table read
                LOAD_ID     BIGINT         NULL,       -- its load (GD_RUN) the data came from
                LOADED_AT   NVARCHAR(30)   NULL,       -- when that load ended (IST)
                MONTH       DATE           NULL,
                TRIGGER_BY  NVARCHAR(10)   NOT NULL,   -- LOAD (after a new load) | MANUAL (Update now)
                MODE        NVARCHAR(10)   NOT NULL,   -- the link's UPDATE_MODE when it ran
                BY_USER     NVARCHAR(100)  NULL,
                STATUS      NVARCHAR(16)   NOT NULL,   -- RUNNING OK CHECKED NO_CHANGE FAILED
                SF_ROWS     INT            NULL,       -- plans (store × MAJ_CAT) the month holds
                SF_UPDATED  NVARCHAR(30)   NULL,       -- the newest UPDATED_AT of the month (Snowflake's)
                PLANS       INT            NULL,
                CHANGED     INT            NULL,
                SAME        INT            NULL,
                ERRORS      INT            NULL,
                SKIPPED     INT            NULL,
                REQ_ID      INT            NULL,
                REQ_STATUS  NVARCHAR(16)   NULL,
                MESSAGE     NVARCHAR(2000) NULL,
                DETAIL      NVARCHAR(MAX)  NULL,       -- JSON: the plans with errors / skipped
                STARTED_AT  DATETIME2      NOT NULL,
                ENDED_AT    DATETIME2      NULL)
            CREATE INDEX IX_{RUN}_GRID ON dbo.{RUN} (GRID, RUN_ID)
        END
    """))
    if made:
        conn.execute(text(f"INSERT INTO [{SRC}] (GRID, GD_JOB_ID, SF_NAME, UPDATED_BY, UPDATED_AT) "
                          f"VALUES (:g, :j, :x, 'setup', :at)"),
                     [{"g": g, "j": _default_job(conn, g, x), "x": x, "at": now_ist()} for g, x in SPECS])


OLD_COLS = {"LAYOUT", "VIEW_LAYOUT", "VIEW_VALUES", "VIEW_COLUMNS"}   # a link table of the one-month Wide/Long views


def _default(g: str) -> Dict[str, Any]:
    return {"GRID": g, "GD_JOB_ID": None, "ON_LOAD": True, "UPDATE_MODE": "SUBMIT", "FIX": "none", "ALLOW_NEW": True,
            "ALLOW_UNLISTED": False, "LAST_LOAD_ID": None, "NEXT_TRY_AT": None, "LAST_STAMP": None,
            "LAST_RUN_ID": None, "RUN_LOCK": None, "RUN_LOCK_AT": None, "UPDATED_BY": None, "UPDATED_AT": None,
            "VIEW_AT": None, "VIEW_BY": None, "MONTH_LOAD_AT": None, "SF_NAME": SPEC.get(g)}


def _row(conn, r) -> Dict[str, Any]:
    """A link with its job resolved: JOB_ID (its own, or the one on the grid's view), JOB (job_state), VIEW (the
    grid's Get Data view when it is one of the seven), OWN_JOB (the job loads that view), TABLE_INFO (what the job's
    table holds — table_info)."""
    d = {**_default(r["GRID"]), **{k: v for k, v in dict(r).items() if k not in OLD_COLS}}
    d["ALLOW_NEW"], d["ALLOW_UNLISTED"] = bool(d.get("ALLOW_NEW")), bool(d.get("ALLOW_UNLISTED"))
    d["ON_LOAD"] = bool(d.get("ON_LOAD"))
    d["UPDATE_MODE"] = str(d.get("UPDATE_MODE") or "SUBMIT").upper()
    x = _x_of(d)
    d["SF_NAME"] = x
    jid = d.get("GD_JOB_ID") or _default_job(conn, d["GRID"], x)
    d["JOB_ID"] = int(jid) if jid else None
    d["JOB"] = job_state(conn, d["JOB_ID"])
    d["VIEW"] = view_object(x) if x else None
    d["SOURCE"] = source_view(x) if x else None
    d["OWN_JOB"] = bool(d["JOB"] and d["VIEW"] and str(d["JOB"].get("SOURCE_OBJECT") or "").upper() == d["VIEW"].upper())
    d["TABLE_INFO"] = None
    if d["JOB"] and d["JOB"].get("LOAD_ID") and d["JOB"].get("TARGET_TABLE"):
        try:
            d["TABLE_INFO"] = table_info(conn, d["JOB"]["TARGET_TABLE"], d["JOB"]["LOAD_ID"])
        except Exception as e:                          # the tab still lists the link
            logger.warning(f"[cont-plan-sf] {d['GRID']}: could not read {d['JOB']['TARGET_TABLE']}: {e}")
    return d


def links(conn) -> List[Dict[str, Any]]:
    """Every link (the seeded seven before the table exists — nothing is written to read them)."""
    if not cp._exists(conn, SRC):
        return [_row(conn, _default(g)) for g, _ in SPECS]
    return [_row(conn, r) for r in conn.execute(text(f"SELECT * FROM [{SRC}] ORDER BY GRID")).mappings().fetchall()]


def link(conn, grid_name: str) -> Dict[str, Any]:
    g = str(grid_name or "").strip().upper()
    found = next((x for x in links(conn) if x["GRID"] == g), None)
    if not found:
        raise ValueError(f"Grid {g} has no monthly plan link — an admin adds one in CONT% Plan › Monthly plans.")
    return found


def _x_of(r) -> Optional[str]:
    """X of a link's VW_MTF_CONT_<X>: its SF_NAME, else the seven's own (SPECS); None = a link to another job only."""
    x = (r.get("SF_NAME") if hasattr(r, "get") else None) or SPEC.get(str(r["GRID"]).upper())
    return str(x).strip().upper() if x else None


def _specs(conn) -> List[Tuple[str, str]]:
    """(GRID, X) of every listed grid that reads a VW_MTF_CONT_<X> — the seven first, in their order, then the others."""
    if not cp._exists(conn, SRC):
        return list(SPECS)
    order = {g: i for i, (g, _) in enumerate(SPECS)}
    out = [(r["GRID"], _x_of(r)) for r in conn.execute(text(f"SELECT * FROM [{SRC}]")).mappings().fetchall()]
    return sorted([(g, x) for g, x in out if x], key=lambda e: (order.get(e[0], len(order)), e[0]))


def clean_x(x: Any) -> str:
    """X of VW_MTF_CONT_<X> as typed: 'fab', 'VW_MTF_CONT_FAB' or the full name → 'FAB' (letters, digits, _)."""
    s = str(x or "").strip().upper().split(".")[-1].strip('"')
    if s.startswith(SOURCE_PREFIX):
        s = s[len(SOURCE_PREFIX):]
    if not s or not all(ch.isalnum() or ch == "_" for ch in s) or len(s) > 40:
        raise ValueError(f"'{x}' is not a monthly plan view name — give the X of {SILVER}{SOURCE_PREFIX}<X> "
                         f"(letters, digits and _).")
    return s


def sources(conn) -> Dict[str, Any]:
    """What Add grid offers (2026-12-10): GRIDS = the CONT% grids (their plan tables) and whether each is on the list;
    VIEWS = the planners' VW_MTF_CONT_<X> in V2RETAIL.AKS_SILVER with the grid that reads each (USED_BY). ERROR = why
    Snowflake could not be read (the grids still come)."""
    from app.services import get_data_snowflake as gsf
    listed = {}
    if cp._exists(conn, SRC):
        listed = {r["GRID"]: _x_of(r) for r in conn.execute(text(f"SELECT * FROM [{SRC}]")).mappings().fetchall()}
    else:
        listed = dict(SPECS)
    by_x = {x: g for g, x in listed.items() if x}
    grids = [{"GRID": g["GRID"], "TABLE": g["TABLE"], "LISTED": g["GRID"] in listed} for g in cp.grids(conn)]
    views, err = [], None
    try:
        for o in gsf.list_objects(SILVER_SCHEMA, like=SOURCE_PREFIX, database=SILVER_DB):
            n = str(o["name"]).upper()
            if n.startswith(SOURCE_PREFIX) and o.get("type") == "view":
                x = n[len(SOURCE_PREFIX):]
                views.append({"X": x, "OBJECT": o["object"], "USED_BY": by_x.get(x), "LAST_ALTERED": o.get("last_altered")})
    except Exception as e:                              # Snowflake down: the window says so
        err = str(e)
    return {"GRIDS": sorted(grids, key=lambda g: (g["LISTED"], g["GRID"])), "VIEWS": views, "ERROR": err}


def check_source(x: str) -> Dict[str, Any]:
    """The planners' view VW_MTF_CONT_<X> is in Snowflake and has the columns the Get Data view takes (RAW_COLS)."""
    from app.services import get_data_snowflake as gsf
    obj = source_view(x)
    try:
        cols = {str(c.get("name") or "").upper() for c in gsf.describe_object(obj)["columns"]}
    except Exception as e:
        raise ValueError(f"{obj} cannot be read in Snowflake — {e}")
    miss = [c for c in RAW_COLS if c not in cols]
    if miss:
        raise ValueError(f"{obj} has no {', '.join(miss)} column(s) — a monthly plan view needs {', '.join(RAW_COLS)} "
                         f"(one row per ST_CD × MAJ_CAT × SUB_VALUE × MONTH_DATE, CONT_PCT a fraction).")
    return {"OBJECT": obj, "COLUMNS": len(cols)}


def add_grid(engine, user: str, grid_name: str, x: Any, run: Any = True) -> Dict[str, Any]:
    """Add a grid to Monthly plans (admins; user, 2026-12-10: "in case if need to remove one of grid and add another one
    than how to setup and manage?"): the grid's plan table must exist (Master_CONT_<grid>), the planners' view
    VW_MTF_CONT_<X> must be in Snowflake with the needed columns and read by no other grid. Then the link (after each
    load on, for approval — Settings changes it) and Set up jobs for it: the Get Data view V_GD_CONT_<X>, the job
    CONT_PLAN_<GRID> (daily 00:15, 11:00, 14:00, 17:00 IST; a job of an earlier time switched on again, its schedule
    kept) and its first load (run True). Returns {LINK_GRID, SF_NAME, SETUP: Set up jobs' row}."""
    x = clean_x(x)
    with engine.begin() as conn:
        ensure_tables(conn)
        g = cp.grid(conn, grid_name)                    # a plan table that exists
        listed = {r["GRID"]: _x_of(r) for r in conn.execute(text(f"SELECT * FROM [{SRC}]")).mappings().fetchall()}
    if g["GRID"] in listed:
        raise ValueError(f"{g['GRID']} is on the Monthly plans list already — its Settings change it.")
    used = next((k for k, v in listed.items() if v == x), None)
    if used:
        raise ValueError(f"{source_view(x)} is the monthly plan of {used} already.")
    check_source(x)
    on = _switch_on_job(x, user)                        # its job from an earlier time: loads again
    with engine.begin() as conn:
        conn.execute(text(f"INSERT INTO [{SRC}] (GRID, SF_NAME, UPDATED_BY, UPDATED_AT) VALUES (:g, :x, :u, :at)"),
                     {"g": g["GRID"], "x": x, "u": user, "at": now_ist()})
    logger.info(f"[cont-plan-sf] grid {g['GRID']} added (VW_MTF_CONT_{x}) by {user}")
    rows = setup_jobs(engine, user, run=run, grids=[g["GRID"]])
    row = rows[0] if rows else None
    if row and on:
        row["JOB_DONE"] = f"{row['JOB_DONE']} · switched on again"
    return {"GRID": g["GRID"], "SF_NAME": x, "SETUP": row}


def _switch_on_job(x: str, user: str) -> Optional[int]:
    """The job on V_GD_CONT_<X> switched off (its grid removed earlier): on again. Its id, or None."""
    from app.services import get_data_sync_service as gds
    j = next((j for j in gds.list_jobs() if str(j.get("SOURCE_OBJECT") or "").upper() == view_object(x).upper()), None)
    if j and not j.get("ENABLED"):
        gds.set_enabled(int(j["JOB_ID"]), True, user)
        return int(j["JOB_ID"])
    return None


def remove_grid(engine, user: str, grid_name: str, job_off: bool = True) -> Dict[str, Any]:
    """Take a grid off Monthly plans (admins, 2026-12-10): its link is deleted — no more updates after loads, no Compare
    / Update now; its Get Data job is switched off (job_off, unless another listed grid reads it) — the job, its table,
    the Snowflake view, the update history, Master_CONT_<grid> and the requests already sent stay. Add grid brings it
    back. Refused while an update of the grid runs."""
    with engine.begin() as conn:
        ensure_tables(conn)
        lk = link(conn, grid_name)
        if lk.get("RUN_LOCK") and lk.get("RUN_LOCK_AT") and lk["RUN_LOCK_AT"] > now_ist() - LOCK_STALE:
            raise ValueError(f"An update of {lk['GRID']} is going on now — remove it when it ends.")
        shared = [o["GRID"] for o in links(conn) if o["GRID"] != lk["GRID"] and lk["JOB_ID"] and o["JOB_ID"] == lk["JOB_ID"]]
        conn.execute(text(f"DELETE FROM [{SRC}] WHERE GRID = :g"), {"g": lk["GRID"]})
    off = False
    job = lk.get("JOB")
    if job_off and job and job.get("ENABLED") and not shared:
        from app.services import get_data_sync_service as gds
        gds.set_enabled(int(lk["JOB_ID"]), False, user)
        off = True
    logger.info(f"[cont-plan-sf] grid {lk['GRID']} removed by {user}; Get Data job "
                f"{lk['JOB_ID'] or '—'} {'switched off' if off else 'left as it is'}")
    return {"GRID": lk["GRID"], "JOB_ID": lk["JOB_ID"], "JOB_NAME": job and job.get("JOB_NAME"), "JOB_OFF": off,
            "SHARED_WITH": shared}


def save_link(engine, user: str, grid_name: str, gd_job_id: Optional[int], on_load: bool = True,
              update_mode: str = "SUBMIT", fix: str = "none", allow_new: bool = True,
              allow_unlisted: bool = False) -> Dict[str, Any]:
    """Add or change a grid's link (admins). gd_job_id None = the job on the grid's own Get Data view; on_load = update
    when each load of the job ends; update_mode SUBMIT (for approval) / APPLY (no approval)."""
    mode = str(update_mode or "SUBMIT").strip().upper()
    if mode not in MODES:
        raise ValueError(f"The update way must be one of {', '.join(MODES)}.")
    fix = str(fix or "none").strip().lower()
    if fix not in cp.FIXES:
        raise ValueError(f"Fix must be one of {', '.join(cp.FIXES)}.")
    with engine.begin() as conn:
        ensure_tables(conn)
        g = cp.grid(conn, grid_name)                    # a plan table that exists
        jid = int(gd_job_id) if gd_job_id not in (None, "", 0) else None
        if jid is not None:
            job = job_state(conn, jid)
            if not job:
                raise ValueError(f"Get Data job {jid} not found.")
            tbl = job["TARGET_TABLE"]
            if cp._exists(conn, tbl):                   # loaded once: it must be a monthly plan table
                _need(conn, tbl)
        before = next((x for x in links(conn) if x["GRID"] == g["GRID"]), None)
        b_on = before["ON_LOAD"] if before else False
        p = {"g": g["GRID"], "j": jid, "on": int(bool(on_load)), "m": mode, "f": fix, "n": int(bool(allow_new)),
             "u": int(bool(allow_unlisted)), "by": user, "at": now_ist()}
        if conn.execute(text(f"SELECT 1 FROM [{SRC}] WHERE GRID = :g"), p).first():
            # LAST_STAMP cleared: the next run after a load acts on the numbers again with these settings. LAST_LOAD_ID
            # kept: switched on, the job's last load is acted on at the next beat unless a run already did it
            reset = ", NEXT_TRY_AT = NULL" if on_load and not b_on else ""
            conn.execute(text(f"""UPDATE [{SRC}] SET GD_JOB_ID = :j, ON_LOAD = :on, UPDATE_MODE = :m, FIX = :f,
                ALLOW_NEW = :n, ALLOW_UNLISTED = :u, LAST_STAMP = NULL{reset}, UPDATED_BY = :by,
                UPDATED_AT = :at WHERE GRID = :g"""), p)
        else:
            conn.execute(text(f"""INSERT INTO [{SRC}] (GRID, GD_JOB_ID, ON_LOAD, UPDATE_MODE, FIX, ALLOW_NEW, ALLOW_UNLISTED,
                UPDATED_BY, UPDATED_AT) VALUES (:g, :j, :on, :m, :f, :n, :u, :by, :at)"""), p)
        out = link(conn, g["GRID"])
        if not out["JOB_ID"]:
            raise ValueError(f"No Get Data job loads {g['GRID']}'s monthly plan yet — pick one, or set up the Get Data jobs.")
        logger.info(f"[cont-plan-sf] link {g['GRID']} → Get Data job {out['JOB_ID']}, after each load "
                    f"{'on' if on_load else 'off'}, {mode}, by {user}")
        return out


def setup_jobs(engine, user: str, run: Any = False, grids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Make or bring up to date the linked grids' views and jobs (admins; each link with an SF_NAME — the seven, and the
    grids added since):
      view  V_GD_CONT_<X> — the planners' rows of the month running now as they are (view_sql); made again when its SQL
            is not that (an earlier Wide / Long / 12-month view)
      job   CONT_PLAN_<GRID> — made when missing (On a schedule, DEFAULT_SCHEDULE); else only its key is set to
            MAJ_CAT, ST_CD, SUB_VALUE, the rest — its trigger and schedule too — kept as Get Data › Sync Jobs has it
    each grid linked to its job (VIEW_AT / VIEW_BY); run True = start a load of each,
    'changed' = of each whose view was made (again) or whose job was made. Get Data runs the loads (Get Data › Runs).
    Writes: the Snowflake views (ARS_GETDATA), Get Data's GD_VIEW / GD_JOB rows, the links. One grid's failure is
    reported on its row; the others go on."""
    from app.services import get_data_snowflake as gsf
    from app.services import get_data_sync_service as gds
    from app.services.get_data_schema import VIEW_TABLE
    gds.ensure_tables()
    jobs = {str(j.get("SOURCE_OBJECT") or "").upper(): j for j in gds.list_jobs()}
    with engine.begin() as conn:
        ensure_tables(conn)
        todo = _specs(conn)
        views = {str(n).upper(): (str(s or "").strip(), st) for n, s, st in conn.execute(text(
            f"SELECT VIEW_NAME, VIEW_SQL, STATUS FROM {VIEW_TABLE} WHERE SF_DATABASE = :d AND SF_SCHEMA = :s"),
            {"d": gsf.GD_DATABASE, "s": gsf.GD_SCHEMA}).fetchall()}
    want_grids = {str(g).strip().upper() for g in grids} if grids else None
    out = []
    for grid_name, x in todo:
        if want_grids and grid_name not in want_grids:
            continue
        r = {"GRID": grid_name, "VIEW": view_object(x), "TABLE": target_table(x), "JOB_ID": None,
             "VIEW_DONE": "kept", "JOB_DONE": "kept", "RUN_ID": None, "ERROR": None}
        try:
            sql = view_sql(x)
            cur = views.get(view_name(x))
            if not cur or cur[1] != "active" or cur[0] != sql.strip():
                res = gsf.create_view(view_name(x), sql,
                                      f"CONT% plan {grid_name}: the month running now of VW_MTF_CONT_{x} as it is "
                                      f"(converted by CONT% Plan) for the Get Data job {job_name(grid_name)}", user)
                if not res.get("created"):
                    bad = [f"{c.get('label')}: {c.get('detail')}" for c in (res.get("validation") or {}).get("checks", [])
                           if not c.get("ok")]
                    raise ValueError("Get Data refused the view — " + ("; ".join(bad) or "validation failed"))
                r["VIEW_DONE"] = "made" if not cur else "made again"
            want = job_payload(grid_name, x)
            j = jobs.get(view_object(x).upper())
            if not j:
                j = gds.create_job(want, user)
                r["JOB_DONE"] = "made"
            else:
                raw = gds.get_job(int(j["JOB_ID"]), raw=True) or j
                need = _job_needs(raw, want)
                if need:
                    j = _push_job(int(j["JOB_ID"]), _job_payload_now(raw, want), user)
                    r["JOB_DONE"] = f"changed ({', '.join(need)})"
            r["JOB_ID"], r["TABLE"] = int(j["JOB_ID"]), j.get("TARGET_TABLE") or r["TABLE"]
            with engine.begin() as conn:
                conn.execute(text(f"""UPDATE [{SRC}] SET GD_JOB_ID = COALESCE(GD_JOB_ID, :j), VIEW_AT = :at, VIEW_BY = :u
                    WHERE GRID = :g"""), {"j": r["JOB_ID"], "at": now_ist(), "u": user, "g": grid_name})
            changed = r["VIEW_DONE"] != "kept" or r["JOB_DONE"] == "made"
            if run is True or (run == "changed" and changed):
                r["RUN_ID"] = _start_load(r["JOB_ID"], user)
        except Exception as e:                          # this grid only — the others go on
            r["ERROR"] = str(e)
            logger.warning(f"[cont-plan-sf] setting up {grid_name}: {e}")
        out.append(r)
    logger.info(f"[cont-plan-sf] Get Data jobs set up by {user}: "
                + ", ".join(f"{r['GRID']} view {r['VIEW_DONE']} job {r['JOB_DONE']}"
                            + (f" ERROR {r['ERROR']}" if r["ERROR"] else "") for r in out))
    return out


def _start_load(job_id: int, user: str) -> int:
    """A manual load of the job, run by Get Data's scheduler (a run going on now: its number)."""
    from app.services import get_data_sync_service as gds
    from app.services.get_data_scheduler import get_data_scheduler
    try:
        rid = gds.start_run(int(job_id), "MANUAL", user)
    except gds.AlreadyRunning as e:
        return int(e.run_id or 0)
    get_data_scheduler.submit(rid)
    return int(rid)


def load_now(engine, grid_name: str, user: str) -> Dict[str, Any]:
    """Load now (admins): the grid's job, fresh from Snowflake (Get Data runs it); with 'after each load' on, the
    update runs on the new load."""
    with engine.connect() as conn:
        lk = link(conn, grid_name)
    if not lk["JOB_ID"]:
        raise ValueError(f"No Get Data job loads {lk['GRID']}'s monthly plan yet — set up the Get Data jobs first.")
    if lk["JOB"] and lk["JOB"]["RUNNING"]:
        return {"GD_RUN_ID": lk["JOB"]["RUN_NOW"], "JOB_ID": lk["JOB_ID"], "STARTED": False}
    return {"GD_RUN_ID": _start_load(lk["JOB_ID"], user), "JOB_ID": lk["JOB_ID"], "STARTED": True}


def runs(conn, grid_name: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
    if not cp._exists(conn, RUN):
        return []
    where, p = ("WHERE GRID = :g", {"g": grid_name.upper()}) if grid_name else ("", {})
    out = []
    for r in conn.execute(text(f"SELECT TOP {int(limit)} * FROM [{RUN}] {where} ORDER BY RUN_ID DESC"), p).mappings():
        d = dict(r)
        d["DETAIL"] = json.loads(d["DETAIL"]) if d.get("DETAIL") else []
        for k in ("STARTED_AT", "ENDED_AT"):
            d[k] = d[k].isoformat(sep=" ", timespec="seconds") if d.get(k) else None
        d["MONTH"] = d["MONTH"].isoformat() if d.get("MONTH") else None
        out.append(d)
    return out


# ── reading the job's table ──────────────────────────────────────────────────
def month_of(v=None) -> date:
    """The 1st of a month: 'YYYY-MM' / 'YYYY-MM-DD' / a date; none = the month running now (IST)."""
    if v in (None, ""):
        return now_ist().date().replace(day=1)
    if isinstance(v, datetime):
        return v.date().replace(day=1)
    if isinstance(v, date):
        return v.replace(day=1)
    s = str(v).strip()
    try:
        return datetime.strptime(s[:7], "%Y-%m").date()
    except ValueError:
        raise ValueError(f"'{v}' is not a month (YYYY-MM).")


def month_text(m: date) -> str:
    return m.strftime("%b-%Y")


def _add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    return date(d.year + y, m + 1, 1)


def _as_date(v) -> Optional[date]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _at_text(v) -> Optional[str]:
    if v is None:
        return None
    return v.isoformat(sep=" ", timespec="seconds") if isinstance(v, datetime) else str(v)[:19]


def shape(conn, table: Optional[str]) -> Dict[str, Any]:
    """How the job's table holds the monthly plan: {SHAPE, VALUE_COLS, COLS, MONTH_COL}
      RAW       the planners' rows as they are: MONTH_DATE + SUB_VALUE + CONT_PCT (a fraction) — one month (the view
                since 2026-12-08 later: "without change format. only cap plan_month")
      WIDE      PLAN_MONTH + a column per value (VALUE_COLS) + NEW_VALUES — one month (08-Dec, before the raw view)
      LONG      PLAN_MONTH + VALUE + CONT_PCT in % — one month (08-Dec, before the raw view)
      MONTHS12  FIRST_MONTH_DATE + M0 … M11 + SUB_VALUE — twelve months (the 07-Dec views)
    Refused when the table is not in Rep_Data or is none of them."""
    if not table or not cp._exists(conn, table):
        raise ValueError(f"{table or 'The job’s table'} is not in Rep_Data yet — load its Get Data job first "
                         f"(Load now, or Get Data › Sync Jobs).")
    cols = {str(c).upper(): str(c) for c in conn.execute(text(f"SELECT TOP 0 * FROM [{table}]")).keys()}
    if all(c in cols for c in NEED_RAW):
        return {"SHAPE": "RAW", "VALUE_COLS": [], "COLS": cols, "MONTH_COL": cols["MONTH_DATE"]}
    if "PLAN_MONTH" in cols and "ST_CD" in cols and "MAJ_CAT" in cols:
        if "VALUE" in cols and "CONT_PCT" in cols:
            return {"SHAPE": "LONG", "VALUE_COLS": [], "COLS": cols, "MONTH_COL": cols["PLAN_MONTH"]}
        return {"SHAPE": "WIDE", "VALUE_COLS": [n for u, n in cols.items() if u not in RESERVED], "COLS": cols,
                "MONTH_COL": cols["PLAN_MONTH"]}
    miss = [c for c in NEED12 if c not in cols]
    if not miss:
        return {"SHAPE": "MONTHS12", "VALUE_COLS": [], "COLS": cols, "MONTH_COL": None}
    raise ValueError(f"{table} is not a monthly plan table — no {', '.join(c for c in NEED_RAW if c not in cols)} "
                     f"(the planners' rows of one month) and no {', '.join(miss[:6])} column(s) of the twelve-month "
                     f"layout.")


def _need(conn, table: Optional[str]) -> str:
    """The job's table is in Rep_Data and holds a monthly plan: its SHAPE."""
    return shape(conn, table)["SHAPE"]


def _parse_new(s: Any) -> List[Tuple[str, float]]:
    """NEW_VALUES 'VALUE=12.5;VALUE2=0' → [(VALUE, 12.5), (VALUE2, 0.0)] (a part it cannot read is left out)."""
    out = []
    for part in str(s or "").split(";"):
        if "=" not in part:
            continue
        name, num = part.rsplit("=", 1)
        try:
            out.append((name, float(num)))
        except ValueError:
            continue
    return out


def _held(conn, table: str, col: str = "PLAN_MONTH") -> List[date]:
    """The month(s) a one-month table holds (its month column: MONTH_DATE raw, PLAN_MONTH Wide / Long)."""
    return sorted(d for d in (_as_date(r[0]) for r in conn.execute(text(f"SELECT DISTINCT [{col}] FROM [{table}]"))) if d)


_INFO: Dict[Tuple[str, Any], Dict[str, Any]] = {}


def table_info(conn, table: str, load_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """What the job's table holds, for the Monthly plans tab: SHAPE (RAW / WIDE / LONG / MONTHS12), MONTH (the month a
    one-month table holds), VALUE_COLS (Wide: how many value columns), NEW (Wide: the values with no column yet —
    [{VALUE, PLANS}], most plans first). Kept per load (the table changes only with a load); None = no such table."""
    key = (str(table).upper(), load_id)
    if load_id and key in _INFO:
        return _INFO[key]
    try:
        sh = shape(conn, table)
    except ValueError:
        return None
    out: Dict[str, Any] = {"SHAPE": sh["SHAPE"], "MONTH": None, "VALUE_COLS": len(sh["VALUE_COLS"]), "NEW": []}
    if sh["SHAPE"] != "MONTHS12":
        held = _held(conn, table, sh["MONTH_COL"])
        out["MONTH"] = held[-1].isoformat() if held else None
    if sh["SHAPE"] == "WIDE" and "NEW_VALUES" in sh["COLS"]:
        nv = sh["COLS"]["NEW_VALUES"]
        out["NEW"] = [{"VALUE": v, "PLANS": int(n)} for v, n in conn.execute(text(f"""
            SELECT TOP 200 LEFT(s.value, CHARINDEX('=', s.value + '=') - 1) AS V, COUNT(*) AS N
              FROM [{table}] WITH (NOLOCK) CROSS APPLY STRING_SPLIT([{nv}], ';') s
             WHERE [{nv}] IS NOT NULL AND s.value <> ''
             GROUP BY LEFT(s.value, CHARINDEX('=', s.value + '=') - 1)
             ORDER BY COUNT(*) DESC, 1""")).fetchall()]
    if load_id:
        if len(_INFO) > 200:
            _INFO.clear()
        _INFO[key] = out
    return out


def months(conn, table: str) -> List[Dict[str, Any]]:
    """The months the job's table holds: [{MONTH, ROWS, FILLED, UPDATED}] (oldest first) — ROWS = its rows (Wide: store
    × MAJ_CAT; raw, Long and twelve-month: × value), FILLED = those with a number for the month (Wide: every row)."""
    sh = shape(conn, table)
    if sh["SHAPE"] != "MONTHS12":
        filled = "COUNT(*)" if sh["SHAPE"] == "WIDE" else "COUNT([CONT_PCT])"
        mc = sh["MONTH_COL"]
        return [{"MONTH": _as_date(m).isoformat(), "ROWS": int(n or 0), "FILLED": int(f or 0),
                 "UPDATED": (_at_text(u) or "")[:16]}
                for m, n, u, f in conn.execute(text(f"SELECT [{mc}], COUNT(*), MAX(UPDATED_AT), {filled} FROM [{table}] "
                                                    f"GROUP BY [{mc}] ORDER BY [{mc}]")).fetchall() if _as_date(m)]
    cnt = ", ".join(f"COUNT([{m}])" for m in MONTH_COLS)
    acc: Dict[date, Dict[str, Any]] = {}
    for f, n, u, *filled in conn.execute(text(f"SELECT FIRST_MONTH_DATE, COUNT(*), MAX(UPDATED_AT), {cnt} FROM [{table}] "
                                              f"GROUP BY FIRST_MONTH_DATE")).fetchall():
        f = _as_date(f)
        if not f:
            continue
        for i, k in enumerate(filled):
            a = acc.setdefault(_add_months(f.replace(day=1), i), {"ROWS": 0, "FILLED": 0, "UPDATED": None})
            a["ROWS"] += int(n or 0)
            a["FILLED"] += int(k or 0)
            if u is not None and (a["UPDATED"] is None or u > a["UPDATED"]):
                a["UPDATED"] = u
    return [{"MONTH": m.isoformat(), "ROWS": a["ROWS"], "FILLED": a["FILLED"], "UPDATED": (_at_text(a["UPDATED"]) or "")[:16]}
            for m, a in sorted(acc.items())]


def _num_sql(conn, table: str, col: str) -> str:
    """A number column as read_month selects it: a DECIMAL / NUMERIC one as text (CONT_PCT of the raw jobs is
    decimal(18,6)) — the driver makes a Python Decimal of each value, 2.4 M of them took 8 s (2026-12-10); float() of
    the text is the same number (Python turns a Decimal into a float through its text). A float column as it is."""
    t = (cp._cols(conn, table).get(col.upper()) or (None, None))[1]
    q = f"[{col.replace(']', ']]')}]"
    return f"CAST({q} AS VARCHAR(64))" if str(t or "").lower() in ("decimal", "numeric") else q


def read_month(conn, table: str, month: date, mcs: Optional[List[str]] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """One month of the job's table as a parsed upload (cp.read_upload's shape: plans {(ST_CD, MAJ_CAT): {VALUE: %}}),
    and what was read {ROWS, PLANS, VALUES, UPDATED, STAMP, SECONDS, MONTH, TABLE, SHAPE}. A NULL number = the value is
    not in the plan (blank = zero). The conversion of the planners' rows happens here (user, 2026-12-08: "conversion
    of data after get data based on requirement wide/long"):
      RAW       SUB_VALUE, CONT_PCT × 100 of the month's rows (MONTH_DATE) — one plan per ST_CD × MAJ_CAT
      WIDE      the value columns (CONT %) + NEW_VALUES of the month's rows
      LONG      VALUE, CONT_PCT of the month's rows
      MONTHS12  column M<k>, k = months from the row's FIRST_MONTH_DATE; × 100
    A one-month table holding another month is refused with the month it holds."""
    t0 = time.time()
    sh = shape(conn, table)
    kind = sh["SHAPE"]
    mcs = sorted({cp._skey(m) for m in (mcs or []) if cp._skey(m)})
    plans: Dict[Tuple[str, str], Dict[str, float]] = {}
    names: set = set()
    twice: Dict[Tuple[str, str], Dict[str, List[float]]] = {}     # a value given twice in a plan: {plan: {value: [%]}}
    n, updated = 0, None
    # speed (2026-12-10, user: "Yes, speed it up"): WEAVE_2 = 2.4 M rows took 41 s — rows now come in batches (fetch_rows),
    # each raw ST_CD × MAJ_CAT and value is cleaned once (pkeys / vkeys), UPDATED_AT is one MAX() instead of a column
    pkeys: Dict[Tuple[Any, Any], Tuple[Tuple[str, str], Dict[str, float]]] = {}
    vkeys: Dict[Any, str] = {}

    def plan_of(st, mc) -> Tuple[Tuple[str, str], Dict[str, float]]:
        hit = pkeys.get((st, mc))
        if hit is None:
            k = (cp._skey(st), cp._skey(mc))
            pl = plans.get(k)
            if pl is None:
                pl = plans[k] = {}
            hit = pkeys[(st, mc)] = (k, pl)
        return hit

    def put(k, pl, v, pct):
        vk = vkeys.get(v)
        if vk is None:
            vk = vkeys[v] = cp._vkey(v)
            names.add(vk)
        if pct is None:
            return
        x = round(float(pct), 4)
        if vk in pl and abs(pl[vk] - x) > 1e-9:                 # the same value again with another number
            twice.setdefault(k, {}).setdefault(vk, [pl[vk]]).append(x)
        pl[vk] = x

    if kind == "MONTHS12":
        pick = "CASE DATEDIFF(MONTH, FIRST_MONTH_DATE, :mon) " + " ".join(f"WHEN {i} THEN [M{i}]" for i in range(12)) + " END"
        cols, where = f"ST_CD, MAJ_CAT, SUB_VALUE, {pick} AS V", "DATEDIFF(MONTH, FIRST_MONTH_DATE, :mon) BETWEEN 0 AND 11"
    else:
        held = _held(conn, table, sh["MONTH_COL"])
        if held and month not in held:
            raise ValueError(f"{table} holds {', '.join(month_text(h) for h in held)}, not {month_text(month)} — its Get Data "
                             f"job brings the month running now at its next load (Load now; on a new month CONT% starts "
                             f"that load itself within 5 minutes).")
        if kind == "RAW":
            cols, where = f"ST_CD, MAJ_CAT, [SUB_VALUE], {_num_sql(conn, table, sh['COLS']['CONT_PCT'])}", "MONTH_DATE = :mon"
        elif kind == "LONG":
            cols, where = f"ST_CD, MAJ_CAT, [VALUE], {_num_sql(conn, table, sh['COLS']['CONT_PCT'])}", "PLAN_MONTH = :mon"
        else:
            vcols = sh["VALUE_COLS"]
            nv = sh["COLS"].get("NEW_VALUES")
            cols = f"ST_CD, MAJ_CAT, {f'[{nv}]' if nv else 'NULL'}" + "".join(f", [{c.replace(']', ']]')}]" for c in vcols)
            where = "PLAN_MONTH = :mon"
    frac = kind in ("MONTHS12", "RAW")                  # the planners' fraction → %
    for part in (list(cp._chunks(mcs, 500)) if mcs else [None]):
        w, p = where, {"mon": month}
        if part:
            w += f" AND UPPER(LTRIM(RTRIM(MAJ_CAT))) IN ({', '.join(f':m{i}' for i in range(len(part)))})"
            p.update({f"m{i}": m for i, m in enumerate(part)})
        for row in cp.fetch_rows(conn, f"SELECT {cols} FROM [{table}] WHERE {w}", p):
            n += 1
            k, pl = plan_of(row[0], row[1])
            if frac:
                put(k, pl, row[2], None if row[3] is None else float(row[3]) * 100)
            elif kind == "LONG":
                put(k, pl, row[2], row[3])
            else:
                for c, x in zip(vcols, row[3:]):
                    put(k, pl, c, x)
                for v, x in _parse_new(row[2]):
                    put(k, pl, v, x)
        u = conn.execute(text(f"SELECT MAX(UPDATED_AT) FROM [{table}] WHERE {w}"), p).scalar()
        if u is not None and (updated is None or u > updated):
            updated = u
    if not n:
        raise ValueError(f"{table} has no plan for {month_text(month)}{' and these MAJ_CATs' if mcs else ''} — nothing to check.")
    errors = [{"ST_CD": s, "MAJ_CAT": m, "where": f"{s} · {m}", "error": "ST_CD or MAJ_CAT is blank in the load"}
              for s, m in plans if not s or not m]
    # a value given twice with different numbers (user, 2026-12-10: "also validate error"): which one is meant is not
    # known — the plan is left out (Master_CONT keeps today's) and listed; the same number twice is no harm
    for k, vals in sorted(twice.items()):
        if k[0] and k[1]:
            plans.pop(k, None)
            errors.append({"ST_CD": k[0], "MAJ_CAT": k[1], "where": f"{k[0]} · {k[1]}",
                           "error": "the load gives " + "; ".join(f"{v} {len(xs)} times ({' / '.join(f'{x:g}%' for x in xs)})"
                                                                  for v, xs in sorted(vals.items())[:6])
                                    + " — left out, today's plan stays (fix it in Snowflake)"})
    plans = {k: pl for k, pl in plans.items() if k[0] and k[1]}
    # the month's numbers, not UPDATED_AT: a table rebuilt with the same plan is no change
    h = hashlib.sha1()
    for k in sorted(plans):
        h.update((f"{k[0]}|{k[1]}|" + ",".join(f"{v}={x:g}" for v, x in sorted(plans[k].items())) + ";").encode())
    info = {"ROWS": n, "PLANS": len(plans), "VALUES": len(names), "UPDATED": _at_text(updated),
            "STAMP": f"{month.isoformat()}|{h.hexdigest()}", "SECONDS": round(time.time() - t0, 1),
            "MONTH": month.isoformat(), "TABLE": table, "SHAPE": kind}
    return {"plans": plans, "details": {}, "errors": errors, "layout": "long" if kind in ("LONG", "RAW") else "wide",
            "unit": "%",
            "rows": n}, info


def label(table: str, month: date, info: Dict[str, Any], load_id: Optional[int] = None,
          loaded_at: Optional[str] = None) -> str:
    """What a request's FILE_NAME says: the table, the month and the load it came from."""
    ld = f", load #{load_id}" if load_id else ""
    at = f" of {str(loaded_at)[:16]} IST" if loaded_at else ""
    return f"Monthly plan: {table} · {month_text(month)}{ld}{at}"[:260]


def check(conn, g: Dict[str, Any], table: str, month: date, mcs: Optional[List[str]], fix: str, allow_new: bool,
          allows: Optional[Callable[[str, str], bool]], user: str, allow_unlisted: bool,
          keep: Optional[Callable[[str, str], bool]] = None) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """A month of the job's table checked against the grid like a file (each row = the whole plan: blank = zero).
    keep = the plans to read (a user's data scope: the rest of the grid is left out, not errors)."""
    parsed, info = read_month(conn, table, month, mcs)
    if keep is not None:
        before = len(parsed["plans"])
        parsed["plans"] = {k: p for k, p in parsed["plans"].items() if keep(*k)}
        info["OUT_OF_SCOPE"] = before - len(parsed["plans"])
        parsed["errors"] = [e for e in parsed["errors"] if "ST_CD" not in e or keep(e["ST_CD"], e["MAJ_CAT"])]
    res = _with_load_errors(cp.check_upload(conn, g, parsed, fix, allow_new, allows, user, allow_unlisted, "zero"),
                            parsed)
    return res, info


def _with_load_errors(res: Dict[str, Any], parsed: Dict[str, Any]) -> Dict[str, Any]:
    """The plans the load itself got wrong (read_month: a value given twice with different numbers, a blank ST_CD or
    MAJ_CAT; user, 2026-12-10: "also validate error") as ERROR rows of the check — so the run, Compare and its Excel
    list them, count them in ERRORS, and leave them out of the update (Master_CONT keeps today's plan)."""
    extra = [{"ST_CD": e["ST_CD"], "MAJ_CAT": e["MAJ_CAT"], "STATUS": "ERROR", "NOTE": e["error"], "DATED": None,
              "TOTAL_TODAY": None, "TOTAL": None, "MOVED": 0, "MAX_MOVE": 0.0, "CHANGES": "", "DIFF": ""}
             for e in parsed.get("errors") or [] if "ST_CD" in e]
    if extra:
        res["rows"] = extra + res["rows"]
        sm = res["summary"]
        sm["PLANS"] += len(extra)
        sm["ERROR"] += len(extra)
    return res


# ── compare and download (Monthly plans tab, 2026-12-08) ─────────────────────
STATUS_KEY = {"READY": "CHANGE", "FIXED": "CHANGE", "SAME": "SAME", "ERROR": "ERROR", "SKIPPED": "SKIPPED"}


def compare(conn, grid_name: str, month=None, mc: Optional[str] = None, user: Optional[str] = None,
            keep: Optional[Callable[[str, str], bool]] = None,
            allows: Optional[Callable[[str, str], bool]] = None) -> Dict[str, Any]:
    """The month of the grid's Get Data table against its plan table (Master_CONT_<grid>), checked as the link's run
    would (blank = zero, its Make 100% / new values / stores not in master choices) — nothing is written.
      no mc  MAJ_CATS: per MAJ_CAT how many plans CHANGE / SAME / ERROR / SKIPPED (changes and errors first)
      mc     that MAJ_CAT in Wide: VALUES (its values in reading order) and ROWS — per store STATUS, NOTE, TOTAL_TODAY,
             TOTAL, CHANGES and CELLS {VALUE: [today %, monthly plan %]} (None = not in that plan)
    keep = the plans to read (the user's data scope); allows = the check's scope test."""
    lk = link(conn, grid_name)
    if not lk["JOB"]:
        raise ValueError(f"No Get Data job loads {lk['GRID']}'s monthly plan yet — an admin sets up the Get Data jobs.")
    table, m = lk["JOB"]["TARGET_TABLE"], month_of(month)
    g = cp.grid(conn, lk["GRID"])
    one = cp._skey(mc) if mc else None
    parsed, info = read_month(conn, table, m, [one] if one else None)
    if keep is not None:
        parsed["plans"] = {k: p for k, p in parsed["plans"].items() if keep(*k)}
        parsed["errors"] = [e for e in parsed["errors"] if "ST_CD" not in e or keep(e["ST_CD"], e["MAJ_CAT"])]
    res = _with_load_errors(cp.check_upload(conn, g, parsed, lk["FIX"], lk["ALLOW_NEW"], allows, user,
                                            lk["ALLOW_UNLISTED"], "zero", text_cols=bool(one)), parsed)
    info = {k: v for k, v in info.items() if k != "STAMP"}
    head = {"GRID": lk["GRID"], "TABLE": table, "PLAN_TABLE": g["TABLE"], "MONTH": m.isoformat(), "INFO": info,
            "LOAD_ID": lk["JOB"].get("LOAD_ID"), "LOADED_AT": lk["JOB"].get("LOADED_AT"), "SUMMARY": res["summary"],
            "FIX": lk["FIX"], "ALLOW_NEW": lk["ALLOW_NEW"], "ALLOW_UNLISTED": lk["ALLOW_UNLISTED"]}
    if not one:
        by: Dict[str, Dict[str, Any]] = {}
        for r in res["rows"]:
            d = by.setdefault(r["MAJ_CAT"], {"MAJ_CAT": r["MAJ_CAT"], "PLANS": 0, "CHANGE": 0, "SAME": 0, "ERROR": 0,
                                             "SKIPPED": 0})
            d["PLANS"] += 1
            d[STATUS_KEY[r["STATUS"]]] += 1
        return {**head, "MAJ_CATS": sorted(by.values(), key=lambda d: (-(d["CHANGE"] + d["ERROR"]), d["MAJ_CAT"]))}
    live = cp.live_plans(conn, g, one)
    weight: Dict[str, float] = {}
    rows = []
    for r in res["rows"]:
        s = r["ST_CD"]
        have = {v: round(c * 100, 4) for v, c in live.get(s, {}).items()}
        given = parsed["plans"].get((s, one), {})
        after = {**{v: 0.0 for v in have}, **given} if given else dict(have)
        cells = {v: [have.get(v), after.get(v)] for v in set(have) | set(after)}
        for v, (a, b) in cells.items():
            weight[v] = weight.get(v, 0.0) + (b if b is not None else a or 0.0)
        rows.append({**{k: r[k] for k in ("ST_CD", "STATUS", "NOTE", "TOTAL_TODAY", "TOTAL", "MOVED", "CHANGES")},
                     "CELLS": cells})
    rows.sort(key=lambda r: (r["ST_CD"] != cp.CO, r["ST_CD"]))
    return {**head, "MAJ_CAT": one, "VALUES": _order_values(weight, g["SIZE"], weight), "ROWS": rows}


def wide_frame(conn, grid_name: str, month=None, mcs: Optional[List[str]] = None,
               keep: Optional[Callable[[str, str], bool]] = None, layout: str = "wide"):
    """The month of the grid's Get Data table as an Upload file, CONT in % — (frame, read info, link). Whatever the
    table holds:
      wide  GRID, ST_CD, MAJ_CAT and a column per value (blank = not in the plan)
      long  GRID, ST_CD, MAJ_CAT, VALUE, CONT_PCT — a row per value of a plan"""
    import pandas as pd
    lk = link(conn, grid_name)
    if not lk["JOB"]:
        raise ValueError(f"No Get Data job loads {lk['GRID']}'s monthly plan yet — an admin sets up the Get Data jobs.")
    g = cp.grid(conn, lk["GRID"])
    parsed, info = read_month(conn, lk["JOB"]["TARGET_TABLE"], month_of(month), mcs)
    plans = {k: p for k, p in parsed["plans"].items() if keep is None or keep(*k)}
    share: Dict[str, float] = {}
    for p in plans.values():
        for v, x in p.items():
            share[v] = share.get(v, 0.0) + x
    values = _order_values(share, g["SIZE"], share)
    if str(layout).lower() != "long" and len(values) + 3 > cp.MAX_COLS:
        raise ValueError(f"{len(values):,} values do not fit in the columns of an Excel sheet.")
    keys = sorted(plans, key=lambda k: (k[1], k[0] != cp.CO, k[0]))
    if str(layout).lower() == "long":
        order = {v: i for i, v in enumerate(values)}
        df = pd.DataFrame([{"GRID": g["GRID"], "ST_CD": s, "MAJ_CAT": mc, "VALUE": v, "CONT_PCT": x}
                           for s, mc in keys for v, x in sorted(plans[(s, mc)].items(), key=lambda e: order[e[0]])],
                          columns=["GRID", "ST_CD", "MAJ_CAT", "VALUE", "CONT_PCT"])
        return df, info, lk
    df = pd.DataFrame([{"GRID": g["GRID"], "ST_CD": s, "MAJ_CAT": mc, **plans[(s, mc)]} for s, mc in keys],
                      columns=["GRID", "ST_CD", "MAJ_CAT"] + values)
    return df, info, lk


# ── a run (Run now / auto) ───────────────────────────────────────────────────
def _claim(conn, grid_name: str, auto: bool, load_id: Optional[int]) -> Optional[str]:
    """Take the link's run lock — None when another run has it, or (auto) the turn is gone: a run after a load needs a
    load newer than the one the last run acted on. The load acted on is remembered (Update now too, so the run after
    the load does not do it again)."""
    now = now_ist()
    tok = uuid.uuid4().hex
    sets, cond = ["RUN_LOCK = :tk", "RUN_LOCK_AT = :now"], ["GRID = :g", "(RUN_LOCK IS NULL OR RUN_LOCK_AT < :stale)"]
    if auto:
        cond += ["(NEXT_TRY_AT IS NULL OR NEXT_TRY_AT <= :now)", "ISNULL(LAST_LOAD_ID, 0) < :ld"]
    if load_id:
        sets.append("LAST_LOAD_ID = :ld")
    n = conn.execute(text(f"UPDATE [{SRC}] SET {', '.join(sets)} WHERE {' AND '.join(cond)}"),
                     {"tk": tok, "now": now, "g": grid_name, "stale": now - LOCK_STALE, "ld": int(load_id or 0)}).rowcount
    return tok if n else None


def _end(engine, run_id: int, grid_name: str, tok: str, status: str, message: str, retry: bool = False,
         stamp: Optional[str] = None, **cols) -> None:
    """Log the run's end and free the link. stamp = the month's numbers this run acted on (the next auto
    run with the same numbers does nothing); retry = a run after a load that could not read: the same load again in
    30 minutes (LAST_LOAD_ID cleared), three tries a day."""
    now = now_ist()
    sets = ", ".join(f"{k} = :{k}" for k in cols)
    with engine.begin() as conn:
        conn.execute(text(f"UPDATE [{RUN}] SET STATUS = :s, MESSAGE = :m, ENDED_AT = :at{', ' + sets if sets else ''} "
                          f"WHERE RUN_ID = :r"), {"s": status, "m": (message or "")[:2000], "at": now, "r": run_id, **cols})
        p = {"g": grid_name, "tk": tok, "r": run_id, "st": stamp}
        if retry:                                       # try again later — three tries a day
            tries = conn.execute(text(f"SELECT COUNT(*) FROM [{RUN}] WHERE GRID = :g AND TRIGGER_BY IN ('AUTO', 'LOAD') "
                                      f"AND STATUS = 'FAILED' AND STARTED_AT >= :d"),
                                 {"g": grid_name, "d": datetime.combine(now.date(), datetime.min.time())}).scalar()
            if int(tries or 0) < TRIES:
                conn.execute(text(f"UPDATE [{SRC}] SET LAST_LOAD_ID = NULL, NEXT_TRY_AT = :nt WHERE GRID = :g AND RUN_LOCK = :tk"),
                             {**p, "nt": now + timedelta(minutes=RETRY_MIN)})
        conn.execute(text(f"UPDATE [{SRC}] SET RUN_LOCK = NULL, RUN_LOCK_AT = NULL, LAST_RUN_ID = :r"
                          f"{', LAST_STAMP = :st, NEXT_TRY_AT = NULL' if stamp else ''} WHERE GRID = :g AND RUN_LOCK = :tk"), p)


def _withdraw_auto(engine, grid_name: str, keep: Optional[int] = None) -> List[int]:
    """The earlier auto requests of the grid still waiting — a newer monthly plan replaces them."""
    with engine.connect() as conn:
        if not cp._exists(conn, cp.REQ):
            return []
        ids = [r for (r,) in conn.execute(text(f"SELECT REQ_ID FROM [{cp.REQ}] WHERE GRID = :g AND CREATED_BY = :u "
                                               f"AND STATUS IN ('DRAFT', 'PARKED', 'RETURNED')"),
                                          {"g": grid_name, "u": AUTO_USER}).fetchall() if r != keep]
    for rid in ids:
        try:
            cp.withdraw(engine, AUTO_USER, AUTO_NAME, rid)
        except Exception as e:                          # it moved on meanwhile (approved): leave it
            logger.warning(f"[cont-plan-sf] could not withdraw REQ-{rid}: {e}")
    return ids



def _stale_auto(engine, grid_name: str) -> List[Tuple[int, int, int]]:
    """[(REQ_ID, out-of-date plans, plans)] of the grid's auto requests still waiting whose plans changed in the table
    since they were made — approving them is refused (cp.OutOfDate), so a run with the same numbers makes a fresh one
    instead of NO_CHANGE (2026-12-14). One read of the plan table per request (cp.stale_counts)."""
    out = []
    with engine.connect() as conn:
        if not cp._exists(conn, cp.REQ):
            return []
        ids = [r for (r,) in conn.execute(text(f"SELECT REQ_ID FROM [{cp.REQ}] WHERE GRID = :g AND CREATED_BY = :u "
                                               f"AND STATUS IN ('DRAFT', 'PARKED', 'RETURNED') ORDER BY REQ_ID"),
                                          {"g": grid_name, "u": AUTO_USER}).fetchall()]
        for rid in ids:
            s = cp.stale_counts(conn, rid)
            if s["TOTAL"]:
                out.append((rid, s["TOTAL"], s["PLANS"]))
    return out


def start_run(engine, grid_name: str, user: str, auto: bool = False, month=None) -> Optional[int]:
    """Claim the link and log a RUNNING run; None when another run has the link (or, auto = after a new load, the turn
    is taken or 'after each load' is off). The work is run_claimed()."""
    m = month_of(month)
    with engine.begin() as conn:
        ensure_tables(conn)
        lk = link(conn, grid_name)
        if auto and not lk["ON_LOAD"]:
            return None
        job = lk["JOB"]
        if not job and not auto:
            raise ValueError(f"No Get Data job loads {lk['GRID']}'s monthly plan — set up the Get Data jobs first.")
        tok = _claim(conn, lk["GRID"], auto, job and job.get("LOAD_ID"))
        if not tok:
            if auto:
                return None
            raise ValueError(f"A monthly plan run of {lk['GRID']} is going on now — wait for it to finish.")
        rid = conn.execute(text(f"""INSERT INTO [{RUN}] (GRID, GD_JOB_ID, GD_TABLE, LOAD_ID, LOADED_AT, MONTH, TRIGGER_BY, MODE,
            BY_USER, STATUS, STARTED_AT) OUTPUT INSERTED.RUN_ID
            VALUES (:g, :j, :t, :ld, :la, :m, :tb, :md, :u, 'RUNNING', :at)"""),
                           {"g": lk["GRID"], "j": lk["JOB_ID"], "t": job and job["TARGET_TABLE"], "ld": job and job.get("LOAD_ID"),
                            "la": job and job.get("LOADED_AT"), "m": m,
                            "tb": "LOAD" if auto else "MANUAL", "md": lk["UPDATE_MODE"], "u": user,
                            "at": now_ist()}).scalar()
    _tokens[int(rid)] = (tok, m, auto)
    return int(rid)


_tokens: Dict[int, Tuple[str, date, bool]] = {}


_GATE = threading.Lock()     # one update at a time on this server (2026-12-10: 7 loads ended together → 7 updates at
                             # once → 2 failed on SQL Server deadlocks, one hung) — the others wait their turn


def run_claimed(engine, run_id: int) -> Dict[str, Any]:
    """Do a started run: read the month from the job's table, compare it with the plan table, then the plans that
    change by the link's UPDATE_MODE — SUBMIT: a 'Snowflake auto' request sent for approval; APPLY: written at once.
    One at a time on a server (_GATE): after-load updates, the beat and Update now queue behind each other."""
    with _GATE:
        return _run_claimed(engine, run_id)


def _run_claimed(engine, run_id: int) -> Dict[str, Any]:
    tok, m, auto = _tokens.pop(run_id)
    with engine.connect() as conn:
        r = dict(conn.execute(text(f"SELECT * FROM [{RUN}] WHERE RUN_ID = :r"), {"r": run_id}).mappings().first())
        lk = link(conn, r["GRID"])
    gname, mode, table = lk["GRID"], lk["UPDATE_MODE"], r.get("GD_TABLE")
    try:
        try:
            if not table:
                raise ValueError(f"No Get Data job loads {gname}'s monthly plan — set up the Get Data jobs "
                                 f"(CONT% Plan › Monthly plans).")
            with engine.connect() as conn:
                parsed, info = read_month(conn, table, m)
        except Exception as e:                          # not loaded yet / the table broken: auto tries again later
            msg = str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"
            _end(engine, run_id, gname, tok, "FAILED", msg, retry=auto)
            return {"RUN_ID": run_id, "STATUS": "FAILED", "MESSAGE": msg}
        stamp = info["STAMP"]
        with engine.connect() as conn:
            how = _load_how(conn, r.get("LOAD_ID"))
        load_txt = f"load #{r['LOAD_ID']}{how}" if r.get("LOAD_ID") else "the table"
        again = ""
        if auto and stamp == lk.get("LAST_STAMP"):
            stale = _stale_auto(engine, gname)          # its request waiting can never be approved: make a fresh one
            if not stale:
                msg = (f"{table} ({load_txt}) has the same numbers for {month_text(m)} as at run #{lk.get('LAST_RUN_ID')} "
                       f"({info['PLANS']:,} plans, updated {info.get('UPDATED') or '—'}) — nothing to do")
                _end(engine, run_id, gname, tok, "NO_CHANGE", msg, False, stamp, SF_ROWS=info["PLANS"],
                     SF_UPDATED=info.get("UPDATED"))
                return {"RUN_ID": run_id, "STATUS": "NO_CHANGE", "MESSAGE": msg}
            again = ("; same numbers as at run #" + str(lk.get("LAST_RUN_ID")) + ", but "
                     + ", ".join(f"REQ-{q} is out of date ({n:,} of {t:,} plans changed in the table since)" for q, n, t in stale)
                     + " — checked again against today's plans")
        with engine.connect() as conn:
            g = cp.grid(conn, gname)
            res = _with_load_errors(cp.check_upload(conn, g, parsed, lk["FIX"], lk["ALLOW_NEW"], None, AUTO_USER,
                                                    lk["ALLOW_UNLISTED"], "zero", text_cols=False), parsed)
        sm = res["summary"]
        bad = [{k: x[k] for k in ("ST_CD", "MAJ_CAT", "STATUS", "NOTE")} for x in res["rows"] if x["STATUS"] in ("ERROR", "SKIPPED")]
        counts = {"SF_ROWS": info["PLANS"], "SF_UPDATED": info.get("UPDATED"), "PLANS": sm["PLANS"], "CHANGED": sm["CHANGED"],
                  "SAME": sm["SAME"], "ERRORS": sm["ERROR"], "SKIPPED": sm["SKIPPED"],
                  "DETAIL": json.dumps(bad[:DETAIL_ROWS], default=str) if bad else None}
        in_load = sum(1 for e in parsed.get("errors") or [] if "ST_CD" in e)
        head = (f"{month_text(m)} from {table} ({load_txt}): {sm['PLANS']:,} plans — {sm['CHANGED']:,} change, "
                f"{sm['SAME']:,} no change, {sm['ERROR']:,} errors"
                f"{f' ({in_load:,} in the load itself, left out)' if in_load else ''}, {sm['SKIPPED']:,} skipped "
                f"(read in {info['SECONDS']} s)")
        gone = _withdraw_auto(engine, gname)
        gone_txt = again + (f"; withdrew the earlier auto request {', '.join(f'REQ-{x}' for x in gone)}" if gone else "")
        if not res["ok"]:
            tail = (" — the plans already match the monthly plan" if not sm["ERROR"] else
                    f" — nothing to update; the {sm['ERROR']:,} plan(s) with errors are listed (Update history › the run)")
            _end(engine, run_id, gname, tok, "NO_CHANGE", head + tail + gone_txt,
                 False, stamp, **counts)
            return {"RUN_ID": run_id, "STATUS": "NO_CHANGE", "MESSAGE": head}
        req = cp.commit_upload(engine, AUTO_USER, AUTO_NAME, gname, label(table, m, info, r.get("LOAD_ID"), r.get("LOADED_AT")),
                               res["ok"], None, SOURCE, MAX_SF_PLANS)
        rid = req["REQ_ID"]
        why = f"after {load_txt}" if r["TRIGGER_BY"] == "LOAD" else f"Update now by {r['BY_USER']}"
        remarks = f"Monthly plan {table} for {month_text(m)}: {sm['CHANGED']:,} plans change (run #{run_id}, {why})"
        try:
            if mode == "APPLY":
                note = (f"no approval needed — the monthly plan link of {gname} is set to update directly "
                        f"(by {lk.get('UPDATED_BY') or 'an admin'})")
                out = cp.submit(engine, AUTO_USER, AUTO_NAME, rid, remarks, direct=(AUTO_NAME, note))
            else:
                out = cp.submit(engine, AUTO_USER, AUTO_NAME, rid, remarks)
        except Exception as e:                          # e.g. nobody set up to approve, a deadlock: the draft stays and
            why_not = str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"   # is named here; no stamp,
            _end(engine, run_id, gname, tok, "FAILED",  # so the next run makes it again (and withdraws this one)
                 f"{head}; REQ-{rid} made but not sent: {why_not}{gone_txt}"[:1990], REQ_ID=rid, REQ_STATUS="DRAFT", **counts)
            return {"RUN_ID": run_id, "STATUS": "FAILED", "REQ_ID": rid}
        st = out.get("STATUS")
        what = "written (no approval)" if st == "APPLIED" else "sent for approval" if st == "PARKED" else str(st).lower()
        _end(engine, run_id, gname, tok, "OK", f"{head}; REQ-{rid} {what}{gone_txt}", False, stamp, REQ_ID=rid, REQ_STATUS=st,
             **counts)
        return {"RUN_ID": run_id, "STATUS": "OK", "REQ_ID": rid, "REQ_STATUS": st}
    except Exception as e:
        msg = str(e) if isinstance(e, ValueError) else f"{type(e).__name__}: {e}"
        logger.warning(f"[cont-plan-sf] run #{run_id} ({gname}) failed: {msg}")
        try:
            _end(engine, run_id, gname, tok, "FAILED", msg)
        except Exception as e2:                         # the log write itself: the lock goes stale after LOCK_STALE
            logger.warning(f"[cont-plan-sf] run #{run_id}: could not log the failure: {e2}")
        return {"RUN_ID": run_id, "STATUS": "FAILED", "MESSAGE": msg}


def run_now(engine, grid_name: str, user: str, month=None) -> int:
    """Update now (admins): the link's run on the job's last load, in a background thread — the run id to follow on
    the Monthly plans tab. month = which month (none = the month running now)."""
    rid = start_run(engine, grid_name, user, month=month)
    threading.Thread(target=run_claimed, args=(engine, rid), name=f"ContPlanSF-{rid}", daemon=True).start()
    return rid


_auto: Optional[threading.Thread] = None


def due(conn, now: Optional[datetime] = None) -> List[str]:
    """The grids whose update is due: 'after each load' on, no retry waiting, the job not loading now, and the job has
    a newer good load than the last run acted on (its schedule is Get Data's — user, 2026-12-08: "when execute job
    than perform")."""
    now = now or now_ist()
    if not cp._exists(conn, SRC):
        return []
    out = []
    for r in conn.execute(text(f"SELECT * FROM [{SRC}] WHERE ON_LOAD = 1")).mappings().fetchall():
        if r["NEXT_TRY_AT"] is not None and r["NEXT_TRY_AT"] > now:
            continue
        job = job_state(conn, r["GD_JOB_ID"] or _default_job(conn, r["GRID"], _x_of(r)))
        if job and job["RUNNING"]:                      # its table is being loaded: after it
            continue
        if job and job["LOAD_ID"] and _old_month(conn, job, now):   # a new month: after its load (month_loads)
            continue
        if job and job["LOAD_ID"] and int(r["LAST_LOAD_ID"] or 0) < int(job["LOAD_ID"]):
            out.append(r["GRID"])
    return out


def _old_month(conn, job: Dict[str, Any], now: Optional[datetime] = None) -> bool:
    """The job's one-month table holds a month before the one running now (IST)."""
    info = table_info(conn, job["TARGET_TABLE"], job.get("LOAD_ID")) if job.get("TARGET_TABLE") else None
    return bool(info and info.get("MONTH") and month_of(info["MONTH"]) < month_of(now or now_ist()))


def month_loads(engine, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """A new month (2026-12-08): each linked job whose one-month table still holds an earlier month is loaded now —
    whatever its trigger (a schedule's 00:15 run brings it anyway; When the source changes waits for a change or the
    06:00 safety run, skipped when it loaded in the last 23 hours). At most once an hour per grid (MONTH_LOAD_AT,
    claimed so two servers start one load); not while the job loads or is switched off. The update runs after the
    load ('after each load' on)."""
    now = now or now_ist()
    todo = []
    with engine.connect() as conn:
        if not cp._exists(conn, SRC):
            return []
        for lk in links(conn):
            j = lk["JOB"]
            if not j or not j["ENABLED"] or j["RUNNING"] or not j["LOAD_ID"] or not _old_month(conn, j, now):
                continue
            at = lk.get("MONTH_LOAD_AT")
            if at is not None and at > now - MONTH_LOAD_GAP:
                continue
            todo.append((lk["GRID"], lk["JOB_ID"], (lk.get("TABLE_INFO") or {}).get("MONTH")))
    out = []
    for g, jid, had in todo:
        with engine.begin() as conn:
            got = conn.execute(text(f"UPDATE [{SRC}] SET MONTH_LOAD_AT = :now WHERE GRID = :g "
                                    f"AND (MONTH_LOAD_AT IS NULL OR MONTH_LOAD_AT <= :cut)"),
                               {"now": now, "g": g, "cut": now - MONTH_LOAD_GAP}).rowcount
        if not got:
            continue
        try:
            rid = _start_load(jid, MONTH_USER)
            out.append({"GRID": g, "JOB_ID": jid, "GD_RUN_ID": rid, "HELD": had})
            logger.info(f"[cont-plan-sf] {g}: its table holds {had} — new month {month_text(month_of(now))}, "
                        f"Get Data run #{rid} started")
        except Exception as e:
            logger.warning(f"[cont-plan-sf] {g}: the new month's load did not start: {e}")
    return out


def on_gd_load(job_id: int, run_id: int, engine=None, wait: bool = False) -> List[str]:
    """Get Data's after-load hook (get_data_sync_service.after_load; user, 2026-12-08: "simple mai chahta hun ki run
    automate after complete job related the same"): a good load of a job that a grid's link uses, 'after each load'
    on, starts that grid's update at once (compare the month with Master_CONT, update the changed plans as the link
    says) — in a thread of its own (wait = here, for tests). Every load, whatever started it — the job's schedule,
    a source change, or Run now / a 'Manual only' job run by hand (user, 2026-12-10: "in case run job manual than
    also complete process after get data") — on the server that ran the load, scheduled work on it or not; the claim
    (_claim: LAST_LOAD_ID) keeps it to one update per load across servers, and the 5-minute beat (due) is the safety
    net when this one does not get to run. The grids started."""
    if engine is None:
        from app.database.session import get_data_engine
        engine = get_data_engine()
    with engine.connect() as conn:
        if not cp._exists(conn, SRC):
            return []
        grids = [r["GRID"] for r in conn.execute(text(f"SELECT * FROM [{SRC}] WHERE ON_LOAD = 1")).mappings().fetchall()
                 if int(r["GD_JOB_ID"] or _default_job(conn, r["GRID"], _x_of(r)) or 0) == int(job_id)]
    if not grids:
        return []

    def work():
        for gname in grids:
            try:
                rid = start_run(engine, gname, AUTO_USER, auto=True)
                if rid:
                    run_claimed(engine, rid)
            except Exception as e:
                logger.warning(f"[cont-plan-sf] {gname}: the update after Get Data run #{run_id} failed to start: {e}")
    logger.info(f"[cont-plan-sf] Get Data run #{run_id} (job {job_id}) loaded — updating {', '.join(grids)}")
    if wait:
        work()
    else:
        threading.Thread(target=work, name=f"ContPlanSFAfterLoad-{run_id}", daemon=True).start()
    return grids


def _register_hook() -> None:
    try:
        from app.services import get_data_sync_service as gds
        gds.after_load(on_gd_load)
    except Exception as e:                              # the 5-minute beat still does it
        logger.warning(f"[cont-plan-sf] could not hook into Get Data's loads: {e}")


def run_due(engine) -> Dict[str, Any]:
    """The 5-minute beat (with the dated changes): a new month's loads (month_loads), then the due auto runs, one
    after another, in a thread of their own — never two at once on this server; the claim keeps two servers from
    running the same link."""
    global _auto
    try:
        loads = month_loads(engine)
    except Exception as e:
        logger.warning(f"[cont-plan-sf] new month loads: {e}")
        loads = []
    if _auto is not None and _auto.is_alive():
        return {"running": True, "month_loads": loads}
    with engine.connect() as conn:
        todo = due(conn)
    if not todo:
        return {"due": 0, "month_loads": loads}

    def work():
        for gname in todo:
            try:
                rid = start_run(engine, gname, AUTO_USER, auto=True)
                if rid:
                    run_claimed(engine, rid)
            except Exception as e:
                logger.warning(f"[cont-plan-sf] auto run of {gname} failed to start: {e}")
    _auto = threading.Thread(target=work, name="ContPlanSFAuto", daemon=True)
    _auto.start()
    return {"due": len(todo), "grids": list(todo), "month_loads": loads}


_register_hook()
