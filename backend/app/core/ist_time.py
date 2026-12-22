"""
India Standard Time helpers — every time ARS stores, sends and shows is IST
(UTC+05:30). Rule and status: docs/obsidian/Time Standard (IST).md.

Two clocks still write timestamps into ARS tables:
  * IST  — SQL Server SYSDATETIME()/GETDATE() and now_ist() (the DB server runs
           on IST). Stored naive; the API sends them naive or ist_iso() and the
           UI reads a naive value as IST. Never shift.
  * UTC  — older parts not switched yet (users/audit/jobs, allocation, MSA …).
           Stored naive, so the API zones them: `utc_iso(v)` → "...+05:30".

Switching a part from UTC to IST (section "The switch" below): its code asks
db_now(part) / py_now(part) / stamp_iso(v, part) instead of naming a clock.
Until the switch script (backend/scripts/045_times_ist_switch.py) has converted
that part's old rows +5:30 and recorded the moment in ARS_TIME_IST_SWITCH, the
answers are the old UTC ones; after it, IST — on every server within
SWITCH_CACHE_SEC, whatever code version each one deployed first.

The UI side is frontend/src/utils/istTime.js.
"""
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, Optional

from loguru import logger
from sqlalchemy import text

# India has no daylight saving, so a fixed offset is exact (and needs no tzdata).
IST = timezone(timedelta(hours=5, minutes=30), "IST")
IST_OFFSET = timedelta(hours=5, minutes=30)


def now_ist() -> datetime:
    """Current IST wall time, naive — the clock schedules are written in."""
    return datetime.now(IST).replace(tzinfo=None)


def utc_to_ist(v: Optional[datetime]) -> Optional[datetime]:
    """A naive-UTC (or zoned) datetime as an aware IST datetime."""
    if v is None:
        return None
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return v.astimezone(IST)


def ist_to_utc(v: Optional[datetime]) -> Optional[datetime]:
    """An IST wall time (naive) or zoned datetime as naive UTC — for filtering a
    UTC-stored column by a time the user picked in IST."""
    if v is None:
        return None
    if v.tzinfo is None:
        v = v.replace(tzinfo=IST)
    return v.astimezone(timezone.utc).replace(tzinfo=None)


def _parse(v: Any) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):  # a plain date is a business date — leave it to the caller
        return None
    if isinstance(v, str) and v.strip():
        s = v.strip().replace(" ", "T", 1)
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(s)
        except ValueError:
            return None
    return None


def utc_iso(v: Any) -> Any:
    """Serialize a value stored in UTC as zoned IST ISO ("2026-10-17T12:34:58+05:30").
    Accepts datetime or ISO string; anything else (None, '', dates) passes through."""
    dt = _parse(v)
    if dt is None:
        return v
    return utc_to_ist(dt).isoformat()


def ist_iso(v: Any) -> Any:
    """Serialize a naive IST value as zoned ISO ("...+05:30"). Already-zoned values
    are converted to IST. Anything else passes through."""
    dt = _parse(v)
    if dt is None:
        return v
    if dt.tzinfo is None:
        return dt.replace(tzinfo=IST).isoformat()
    return dt.astimezone(IST).isoformat()


def zone_utc_fields(row: Any, fields: Iterable[str]) -> Any:
    """In-place: zone each named UTC field of a dict row (case-sensitive keys).
    Returns the row so it can be used in comprehensions."""
    if isinstance(row, dict):
        for f in fields:
            if f in row:
                row[f] = utc_iso(row[f])
    return row


def zone_utc_fields_ci(row: Any, fields: Iterable[str]) -> Any:
    """Like zone_utc_fields, but matches keys case-insensitively (raw table rows)."""
    if isinstance(row, dict):
        want = {f.upper() for f in fields}
        for k in list(row.keys()):
            if isinstance(k, str) and k.upper() in want:
                row[k] = utc_iso(row[k])
    return row


# ── The switch from UTC to IST, part by part ─────────────────────────────────
SWITCH_TABLE = "ARS_TIME_IST_SWITCH"      # Rep_Data: PART, SWITCHED_AT (IST), … — one row per part
SWITCH_CACHE_SEC = 30
STEP1 = "STEP1"                           # Get Data, SAP Data Pulls, Settings › connections

# Columns a part stores in UTC until it switches (all naive). The switch script
# moves exactly these +5:30, then the part writes IST.
PART_COLUMNS: Dict[str, Dict[str, tuple]] = {
    STEP1: {
        "GD_JOB": ("CREATED_AT", "UPDATED_AT", "LOCK_HEARTBEAT", "LAST_RUN_AT", "NEXT_RUN_AT",
                   "RETRY_AT", "NEXT_CHECK_AT", "CHECKED_AT", "CHANGE_AT"),
        "GD_RUN": ("STARTED_AT", "HEARTBEAT_AT", "COMPLETED_AT", "STOP_REQUESTED_AT"),
        "GD_VIEW": ("CREATED_AT", "UPDATED_AT"),
        "GD_VIEW_VERSION": ("CHANGED_AT",),
        "GD_SETTING": ("UPDATED_AT",),
        "GD_FAIL_REVIEW": ("UPDATED_AT",),
        "GD_FAIL_REVIEW_LOG": ("CHANGED_AT",),
        "SAP_PULL_DEF": ("CREATED_AT", "UPDATED_AT", "LAST_RUN_AT"),   # NEXT_RUN_AT was always IST
        "SAP_PULL_RUN": ("STARTED_AT", "COMPLETED_AT", "CREATED_AT"),
        "SAP_CONNECTION": ("CREATED_DATE", "MODIFIED_DATE", "LAST_VERIFIED"),
        "SNOWFLAKE_CONNECTION": ("CREATED_DATE", "MODIFIED_DATE", "LAST_VERIFIED"),
        "APP_WHATSAPP_SETTINGS": ("CREATED_DATE", "MODIFIED_DATE", "LAST_VERIFIED"),
        "APP_WHATSAPP_AUDIT_LOG": ("LOG_DATE",),
    },
}

# Load stamps the app adds to tables it lands, and the part that writes them.
# Not converted by the switch (the tables are big, a full reload restamps them):
# a value is UTC when written before the part's switch moment, IST after it.
LOAD_STAMP_PART = {"_PULLED_AT": STEP1, "_GD_LOADED_AT": STEP1}
UTC_AUDIT_COLUMNS = tuple(LOAD_STAMP_PART)          # older name, kept for callers

# Rep_Data tables of parts NOT switched yet (step 3) — for the generic table viewer.
UTC_TABLE_COLUMNS = {
    "ARS_RUN_PARAMS_AUDIT": ("RUN_TS",),
    "MSA_CALCULATION_SEQUENCE": ("CALCULATION_DATE", "CREATED_AT"),
}

_switch_cache: Dict[str, Any] = {"at": -1e9, "parts": {}}
_switch_lock = threading.Lock()


def _read_switches() -> Dict[str, datetime]:
    from app.database.session import get_data_engine     # late: core must not import the DB at load
    with get_data_engine().connect() as c:
        if not c.execute(text(f"SELECT OBJECT_ID('dbo.{SWITCH_TABLE}', 'U')")).scalar():
            return {}
        rows = c.execute(text(f"SELECT PART, SWITCHED_AT FROM dbo.{SWITCH_TABLE} "
                              f"WHERE UNDONE_AT IS NULL")).fetchall()
    return {str(p): at for p, at in rows if at is not None}


def switch_moments(force: bool = False) -> Dict[str, datetime]:
    """{part: the IST moment it switched}. Cached SWITCH_CACHE_SEC; if the DB
    can't be read the last known answer stands (never flips on an error)."""
    now = time.monotonic()
    if not force and now - _switch_cache["at"] < SWITCH_CACHE_SEC:
        return _switch_cache["parts"]
    with _switch_lock:
        if not force and now - _switch_cache["at"] < SWITCH_CACHE_SEC:
            return _switch_cache["parts"]
        try:
            parts = _read_switches()
        except Exception as e:
            logger.warning(f"[ist] time switch state not read, keeping the last one: {e}")
            _switch_cache["at"] = now
            return _switch_cache["parts"]
        _switch_cache.update(at=now, parts=parts)
        return parts


def switched_at(part: str) -> Optional[datetime]:
    return switch_moments().get(part)


def switched(part: str) -> bool:
    """Has this part been switched to IST (its old rows converted)?"""
    return switched_at(part) is not None


IST_SQL = "SYSDATETIME()"         # HOPC871's clock is IST (SYSDATETIME − SYSUTCDATETIME = 330 min)
UTC_SQL = "SYSUTCDATETIME()"      # the old clock of parts not switched yet — only via db_now()


def db_now(part: str) -> str:
    """The SQL clock this part writes with: SYSDATETIME() (IST) once switched."""
    return IST_SQL if switched(part) else UTC_SQL


def py_now(part: str) -> datetime:
    """Naive 'now' on this part's stored clock (IST once switched)."""
    return now_ist() if switched(part) else datetime.now(timezone.utc).replace(tzinfo=None)


def stored_offset(part: str) -> timedelta:
    """What to add to a value of this part to read it as IST wall time (0 once switched)."""
    return timedelta(0) if switched(part) else IST_OFFSET


def from_utc(v: Optional[datetime], part: str) -> Optional[datetime]:
    """A naive UTC time from outside (Snowflake, an epoch) on this part's stored clock."""
    return None if v is None else v + (IST_OFFSET if switched(part) else timedelta(0))


def aware_to_stored(v: datetime, part: str) -> datetime:
    """A zoned datetime as a naive value on this part's stored clock."""
    return v.astimezone(IST if switched(part) else timezone.utc).replace(tzinfo=None)


def stamp_iso(v: Any, part: str) -> Any:
    """Serialize a stamp of this part as zoned IST ISO, whichever clock it was stored in."""
    return ist_iso(v) if switched(part) else utc_iso(v)


def load_stamp_iso(v: Any, part: str = STEP1) -> Any:
    """A _GD_LOADED_AT / _PULLED_AT value as zoned IST ISO: UTC if written before the
    part's switch moment, IST after it (old rows are not converted)."""
    dt = _parse(v)
    if dt is None:
        return v
    at = switched_at(part)
    if dt.tzinfo is None and (at is None or dt < at):
        return utc_iso(dt)
    return ist_iso(dt)


def load_stamp_to_ist(v: Any, part: str = STEP1) -> Optional[datetime]:
    """Same as load_stamp_iso, as a naive IST datetime (for ages)."""
    s = load_stamp_iso(v, part)
    dt = _parse(s)
    return dt.astimezone(IST).replace(tzinfo=None) if dt is not None and dt.tzinfo else dt


def utc_columns(table: str, columns: Iterable[str]) -> set:
    """The columns among a table's columns that may hold UTC (names as given)."""
    return set(cell_zoners(table, columns))


def cell_zoners(table: str, columns: Iterable[str]) -> Dict[str, Callable[[Any], Any]]:
    """{column: value → zoned IST ISO} for the columns of a table that may hold UTC —
    for the generic table viewer. A Get Data archive (<TABLE>__ARCH) is all IST."""
    name = (table or "").split(".")[-1].strip("[]").upper()
    out: Dict[str, Callable[[Any], Any]] = {}
    if name.endswith("__ARCH"):
        return out
    part_cols = {}
    for part, tables in PART_COLUMNS.items():
        for c in tables.get(name, ()):
            part_cols[c] = part
    utc_left = set(UTC_TABLE_COLUMNS.get(name, ()))
    for col in columns:
        if not isinstance(col, str):
            continue
        u = col.upper()
        if u in LOAD_STAMP_PART:
            p = LOAD_STAMP_PART[u]
            out[col] = lambda v, p=p: load_stamp_iso(v, p)
        elif u in part_cols:
            p = part_cols[u]
            if not switched(p):
                out[col] = utc_iso
        elif u in utc_left:
            out[col] = utc_iso
    return out
