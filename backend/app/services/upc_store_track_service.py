"""
UPC Store Tracking service — store-opening lifecycle tracker.

Replaces the manual "STORE OPENING DATES *.xlsx" workbook with a dynamic module.

What is PERSISTED (three tables, see scripts/024_upc_store_tracking.sql):
  • ARS_UPC_STORE_TRACK              — one row/store: current tracking state +
                                       derived counters (dates given/changed,
                                       first/latest dates, remarks count).
  • ARS_UPC_STORE_TRACK_DATE_HIST    — immutable event per proposed-date/share.
  • ARS_UPC_STORE_TRACK_REMARK_HIST  — immutable event per remark change.

What is joined LIVE at read time (never copied):
  • Identity   ← Master_ALC_INPUT_ST_MASTER  (ST_NM, RDC, HUB, ST_STATUS, OP_DT,
                                               MANUAL_ST_PRIORITY)
  • Metrics    ← ARS_GRID_MJ aggregated per store (SUM over all MAJ_CAT):
                 SUM(MBQ) = MBQ 100 %, SUM(STK_TTL) = total stock,
                 SUM(DISP_Q) = display, fill-rate = total stock ÷ MBQ, and the
                 SLOC-wise stock columns (0001/0002/0004/0006/0099/0017,
                 HUB_INTRA, HUB_PRD_Q, V06/V07, PTL, STO, PEND_ALC). These grid
                 columns map directly to the manual workbook's SLOC-wise block.

The user uploads/edits only ST_CD + proposed opening date + share date
(+ optional remarks / layout). Everything else is derived or joined.

History is EVENT-BASED: each submission appends a *_HIST row, so
"how many times a date was given / changed" and "last remark / remark change
count" are auditable, not manually dragged.
"""
from __future__ import annotations

import io
import json
import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional

import pandas as pd
from loguru import logger
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.ist_time import now_ist
from app.database.session import data_engine

HEAD   = "ARS_UPC_STORE_TRACK"
DHIST  = "ARS_UPC_STORE_TRACK_DATE_HIST"
RHIST  = "ARS_UPC_STORE_TRACK_REMARK_HIST"
SHIST  = "ARS_UPC_STORE_TRACK_STATUS_HIST"
UPREF  = "ARS_UPC_STORE_TRACK_USER_PREF"   # per-user table layout (hidden cols, widths)
MASTER = "Master_ALC_INPUT_ST_MASTER"
GRID   = "ARS_GRID_MJ"
MPROD  = "VW_MASTER_PRODUCT"     # MAJ_CAT → SEG (APP/GM/…) authoritative view

# Lifecycle status. ACTIVE = still being tracked (default when unset).
VALID_STATUS = {"ACTIVE", "OPENED", "HOLD", "CANCELLED"}

# Segments (from MASTER_PRODUCT.SEG). MBQ / stock / SLOC are computed for the
# selected segments only — default APP + GM. The B-prefixed grid categories that
# aren't in MASTER_PRODUCT are simply left out of the segment filter (as-is).
VALID_SEG    = ("APP", "GM", "MKT", "ACC", "NT", "FAB", "NA")
DEFAULT_SEG  = ("APP", "GM")


def _clean_segments(segments) -> tuple:
    segs = tuple(s for s in (segments or ()) if s in VALID_SEG)
    return segs or DEFAULT_SEG

# The SLOC-wise / stock breakdown is read from ARS_GRID_MJ on EVERY request (see
# _sloc_cols) rather than hardcoded or kept in memory: the Grid Builder adds a
# column for each new SLOC and DROPS the column of every SLOC that is inactive in
# the build (grid_builder.py, "Drop columns for inactive SLOCs"). A column name
# kept from an earlier build makes every request 500 with "Invalid column name"
# (seen 04-Dec / 07-Dec-2026: DH24_PTL_V05_Q, DK04_PTL_V09_Q dropped).
# A SLOC bucket = any numeric grid column that isn't the store/category grain, an
# aggregate we already surface under its own name (MBQ / STK_TTL / DISP_Q), or a
# derived metric. Maintain the exclude set below; new stock columns appear and
# removed ones disappear on the next request, with no code change and no restart.
_GRID_NON_SLOC = {
    "WERKS", "MAJ_CAT",                 # grain (identity)
    "MBQ", "STK_TTL", "DISP_Q",         # surfaced separately as mbq_100/total_stock/disp_q
    "L-7 DAYS SALE-Q", "LISTING", "ACS_D", "ALC_D", "SAL_PD",
    "DISP_GR_DGR", "LW_ACT_SL_GR_DGR", "BGT_SL_GR_DGR",
    "CONT", "OPT_CNT", "STR",           # derived metrics, not stock buckets
}
_SLOC_NUMERIC_TYPES = ("numeric", "float", "int", "bigint", "decimal",
                       "real", "smallint", "money")


def _sloc_cols(conn=None) -> List[str]:
    """SLOC-wise stock columns that exist in ARS_GRID_MJ right now, read from
    INFORMATION_SCHEMA on every call. The Grid Builder adds / drops SLOC columns on
    each build (grid_builder.py, "Drop columns for inactive SLOCs"), so the list
    must never be kept between requests. Pass the request's open connection so the
    column list and the data query run on the same connection, close together in
    time; read it once per request and hand the list on. Order follows the grid's
    column order."""
    types = ", ".join(f"'{t}'" for t in _SLOC_NUMERIC_TYPES)
    sql = text(f"""SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS
                   WHERE TABLE_NAME = :t AND DATA_TYPE IN ({types})
                   ORDER BY ORDINAL_POSITION""")
    if conn is not None:
        rows = conn.execute(sql, {"t": GRID}).fetchall()
    else:
        with data_engine.connect() as c:
            rows = c.execute(sql, {"t": GRID}).fetchall()
    return [r[0] for r in rows if r[0] not in _GRID_NON_SLOC]


def _is_missing_column(e: Exception) -> bool:
    """SQL Server error 207 / SQLSTATE 42S22 'Invalid column name'."""
    msg = str(getattr(e, "orig", e))
    return "42S22" in msg or "(207)" in msg or "Invalid column name" in msg


def _with_grid_cols(run):
    """run(conn, sloc_cols) with the SLOC columns read on that connection just before.
    If a grid build drops a column between that read and the data query (a few ms),
    SQL Server answers 207 'Invalid column name': read the list again and retry ONCE on a
    new connection. Never loops; any other error, or a second 207, is raised as is."""
    for attempt in (1, 2):
        try:
            with data_engine.connect() as c:
                return run(c, _sloc_cols(c))
        except DBAPIError as e:
            if attempt == 2 or not _is_missing_column(e):
                raise
            logger.warning(f"UPC: {GRID} columns changed during the read (grid build?); reading them again: {e.orig}")


# ══════════════════════════════════════════════════════════════════════════════
# Provisioning
# ══════════════════════════════════════════════════════════════════════════════
def ensure_tables() -> None:
    """Lazily create the three tracking tables (mirrors scripts/024)."""
    ddl = [
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{HEAD}')
        CREATE TABLE {HEAD} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            st_cd NVARCHAR(20) NOT NULL,
            first_proposed_dt DATE NULL,
            latest_proposed_dt DATE NULL,
            first_share_dt DATE NULL,
            latest_share_dt DATE NULL,
            date_given_count INT NOT NULL DEFAULT 0,
            date_change_count INT NOT NULL DEFAULT 0,
            layout_generated BIT NOT NULL DEFAULT 0,
            layout_rec_dt DATE NULL,
            display_generated BIT NOT NULL DEFAULT 0,
            first_disp_dt DATE NULL,
            actual_open_dt DATE NULL,
            status NVARCHAR(20) NULL,
            status_priority NVARCHAR(40) NULL,
            last_remarks NVARCHAR(MAX) NULL,
            remarks_change_count INT NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT GETDATE(),
            updated_at DATETIME NOT NULL DEFAULT GETDATE(),
            CONSTRAINT UQ_{HEAD} UNIQUE (st_cd)
        );""",
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{DHIST}')
        CREATE TABLE {DHIST} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            st_cd NVARCHAR(20) NOT NULL,
            proposed_opening_dt DATE NULL,
            share_dt DATE NULL,
            changed BIT NOT NULL DEFAULT 0,
            prev_proposed_dt DATE NULL,
            source NVARCHAR(20) NOT NULL DEFAULT 'upload',
            note NVARCHAR(400) NULL,
            changed_by NVARCHAR(100) NULL,
            changed_at DATETIME NOT NULL DEFAULT GETDATE()
        );""",
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{RHIST}')
        CREATE TABLE {RHIST} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            st_cd NVARCHAR(20) NOT NULL,
            remarks NVARCHAR(MAX) NULL,
            prev_remarks NVARCHAR(MAX) NULL,
            source NVARCHAR(20) NOT NULL DEFAULT 'edit',
            changed_by NVARCHAR(100) NULL,
            changed_at DATETIME NOT NULL DEFAULT GETDATE()
        );""",
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{SHIST}')
        CREATE TABLE {SHIST} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            st_cd NVARCHAR(20) NOT NULL,
            status NVARCHAR(20) NULL,
            prev_status NVARCHAR(20) NULL,
            source NVARCHAR(20) NOT NULL DEFAULT 'edit',
            changed_by NVARCHAR(100) NULL,
            changed_at DATETIME NOT NULL DEFAULT GETDATE()
        );""",
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{UPREF}')
        CREATE TABLE {UPREF} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            username NVARCHAR(100) NOT NULL,
            prefs NVARCHAR(MAX) NULL,
            updated_at DATETIME NOT NULL DEFAULT GETDATE(),
            CONSTRAINT UQ_{UPREF} UNIQUE (username)
        );""",
    ]
    with data_engine.begin() as c:
        for stmt in ddl:
            c.execute(text(stmt))
        # add columns to tables that pre-existed without them
        c.execute(text(
            f"IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS "
            f"WHERE TABLE_NAME='{HEAD}' AND COLUMN_NAME='status') "
            f"ALTER TABLE {HEAD} ADD status NVARCHAR(20) NULL;"))
        c.execute(text(
            f"IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS "
            f"WHERE TABLE_NAME='{HEAD}' AND COLUMN_NAME='display_generated') "
            f"ALTER TABLE {HEAD} ADD display_generated BIT NOT NULL DEFAULT 0;"))


# ══════════════════════════════════════════════════════════════════════════════
# Small helpers
# ══════════════════════════════════════════════════════════════════════════════
def _to_date(v: Any) -> Optional[date]:
    if v is None or v == "" or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if not s:
        return None
    # ISO strings from the API/date-inputs must NOT be parsed dayfirst (that
    # would flip 2026-07-01 → 7 Jan). Try ISO first, then fall back to the
    # Indian DD-MM-YYYY that hand-typed / Excel-text dates use.
    try:
        return datetime.fromisoformat(s[:10]).date()
    except Exception:
        pass
    ts = pd.to_datetime(s, dayfirst=True, errors="coerce")
    return None if pd.isna(ts) else ts.date()


def _iso(d: Optional[date]) -> Optional[str]:
    return d.isoformat() if d else None


def _clean_text(v: Any) -> Optional[str]:
    """Return trimmed text, or None for blanks and NaN-like junk ('nan', 'none',
    'nat') that pandas/Excel produce for empty cells."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = str(v).strip()
    return None if s == "" or s.lower() in ("nan", "none", "nat") else s


def _num(v: Any) -> Optional[float]:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    try:
        return round(float(v), 3)
    except Exception:
        return None


# ══════════════════════════════════════════════════════════════════════════════
# Event recorders (called inside a transaction)
# ══════════════════════════════════════════════════════════════════════════════
def _get_head(conn, st_cd: str) -> Optional[dict]:
    row = conn.execute(text(f"SELECT * FROM {HEAD} WHERE st_cd=:s"), {"s": st_cd}).mappings().first()
    return dict(row) if row else None


def _record_date_event(conn, st_cd: str, proposed_dt: Optional[date],
                       share_dt: Optional[date], source: str,
                       user: Optional[str], note: Optional[str] = None) -> dict:
    """Append a date event and roll the head counters. Returns
    {'changed': proposed value differs from prev latest,
     'recorded': a history row was written (baseline or change)}."""
    if proposed_dt is None and share_dt is None:
        return {"changed": False, "recorded": False}
    head = _get_head(conn, st_cd)
    prev = head["latest_proposed_dt"] if head else None
    is_first = head is None
    # The first date ever given is the baseline, not a "change". A change is only
    # a later submission whose value differs from the previous latest.
    changed = proposed_dt is not None and prev is not None and proposed_dt != prev

    # Record a history row ONLY when an opening date is actually given AND it's
    # the baseline (first) or a genuine change. A share with NO date (blank →
    # cancel signal) or an unchanged re-share does not add a history entry.
    if proposed_dt is not None and (is_first or changed):
        conn.execute(text(f"""
            INSERT INTO {DHIST} (st_cd, proposed_opening_dt, share_dt, changed,
                                 prev_proposed_dt, source, note, changed_by)
            VALUES (:s,:p,:sh,:ch,:pv,:src,:note,:usr)"""),
            {"s": st_cd, "p": proposed_dt, "sh": share_dt, "ch": 1 if changed else 0,
             "pv": prev, "src": source, "note": note, "usr": user})

    if head is None:
        conn.execute(text(f"""
            INSERT INTO {HEAD} (st_cd, first_proposed_dt, latest_proposed_dt,
                                first_share_dt, latest_share_dt,
                                date_given_count, date_change_count)
            VALUES (:s,:p,:p,:sh,:sh,:gc,0)"""),
            {"s": st_cd, "p": proposed_dt, "sh": share_dt,
             "gc": 1 if proposed_dt is not None else 0})
    else:
        # latest_share_dt tracks the share date of the CURRENT proposed value, so it
        # only advances on the baseline or a genuine change — an unchanged re-share
        # still counts toward date_given_count but must NOT move the share date.
        # latest_share_dt tracks the share date of the CURRENT proposed value: it
        # advances on a genuine change, or on a blank share (:pblank — no date given,
        # i.e. a cancel signal), but NOT on an unchanged re-share.
        conn.execute(text(f"""
            UPDATE {HEAD} SET
                first_proposed_dt = COALESCE(first_proposed_dt, :p),
                latest_proposed_dt = CASE WHEN :chinc=1 AND :p IS NOT NULL THEN :p ELSE latest_proposed_dt END,
                first_share_dt = COALESCE(first_share_dt, :sh),
                latest_share_dt = CASE WHEN :sh IS NOT NULL AND (:chinc=1 OR :pblank=1) THEN :sh ELSE latest_share_dt END,
                date_given_count = date_given_count + CASE WHEN :p IS NOT NULL THEN 1 ELSE 0 END,
                date_change_count = date_change_count + :chinc,
                updated_at = GETDATE()
            WHERE st_cd = :s"""),
            {"s": st_cd, "p": proposed_dt, "sh": share_dt,
             "chinc": 1 if changed else 0, "pblank": 1 if proposed_dt is None else 0})
    return {"changed": changed, "recorded": (is_first or changed) and proposed_dt is not None}


def _record_remark_event(conn, st_cd: str, remarks: Optional[str],
                         source: str, user: Optional[str]) -> bool:
    """Append a remark event only when the text actually changes. Ensures a head
    row exists. Returns True if recorded."""
    remarks = _clean_text(remarks)
    if remarks is None:
        return False
    head = _get_head(conn, st_cd)
    prev = _clean_text((head or {}).get("last_remarks"))
    if prev is not None and prev == remarks:
        return False

    if head is None:
        conn.execute(text(f"INSERT INTO {HEAD} (st_cd) VALUES (:s)"), {"s": st_cd})

    conn.execute(text(f"""
        INSERT INTO {RHIST} (st_cd, remarks, prev_remarks, source, changed_by)
        VALUES (:s,:r,:pv,:src,:usr)"""),
        {"s": st_cd, "r": remarks, "pv": prev, "src": source, "usr": user})
    conn.execute(text(f"""
        UPDATE {HEAD} SET last_remarks=:r,
               remarks_change_count = remarks_change_count + 1,
               updated_at = GETDATE()
        WHERE st_cd=:s"""), {"s": st_cd, "r": remarks})
    return True


def _record_status_event(conn, st_cd: str, new_status: Any, user: Optional[str],
                         source: str = "edit") -> bool:
    """Change lifecycle status and append a STATUS_HIST row (who/when, from→to)
    only when it actually changes. Returns True if recorded."""
    if new_status is None:
        return False
    new_status = str(new_status).strip().upper()
    if new_status not in VALID_STATUS:
        return False
    head = _get_head(conn, st_cd)
    prev = (head or {}).get("status")
    prev_eff = prev if prev in VALID_STATUS else ("OPENED" if (head or {}).get("actual_open_dt") else "ACTIVE")
    if head is None:
        conn.execute(text(f"INSERT INTO {HEAD} (st_cd) VALUES (:s)"), {"s": st_cd})
    if new_status == prev_eff:
        # effective status unchanged — just persist the value, no history noise
        conn.execute(text(f"UPDATE {HEAD} SET status=:st WHERE st_cd=:s"), {"st": new_status, "s": st_cd})
        return False
    conn.execute(text(f"""
        INSERT INTO {SHIST} (st_cd, status, prev_status, source, changed_by)
        VALUES (:s,:st,:pv,:src,:usr)"""),
        {"s": st_cd, "st": new_status, "pv": prev_eff, "src": source, "usr": user})
    conn.execute(text(f"UPDATE {HEAD} SET status=:st, updated_at=GETDATE() WHERE st_cd=:s"),
                 {"st": new_status, "s": st_cd})
    return True


def _apply_layout_outcome(conn, st_cd: str, fields: Dict[str, Any]) -> None:
    """Set layout / display / actual-open / priority fields (no history).
    (Status is handled separately by _record_status_event.)

    Convention: a field value of None = "not provided, leave as-is"; an empty
    string = "clear to NULL". This lets the Edit form clear a date/priority while
    inline edits (which omit the field → None) never touch it."""
    updates: Dict[str, Any] = {}
    for col in ("layout_rec_dt", "first_disp_dt", "actual_open_dt"):
        raw = fields.get(col)
        if raw is None:
            continue                                   # untouched
        updates[col] = None if str(raw).strip() == "" else _to_date(raw)  # '' clears
    if fields.get("layout_generated") is not None:
        updates["layout_generated"] = 1 if fields["layout_generated"] else 0
    if fields.get("display_generated") is not None:
        updates["display_generated"] = 1 if fields["display_generated"] else 0
    # status_priority handled separately by _apply_priority (writes the store master)
    if not updates:
        return
    if _get_head(conn, st_cd) is None:
        conn.execute(text(f"INSERT INTO {HEAD} (st_cd) VALUES (:s)"), {"s": st_cd})
    assigns = ", ".join(f"{k}=:{k}" for k in updates)
    updates["s"] = st_cd
    conn.execute(text(f"UPDATE {HEAD} SET {assigns}, updated_at=GETDATE() WHERE st_cd=:s"), updates)


def _apply_priority(conn, st_cd: str, raw: Any) -> None:
    """Store priority — the store master (Master_ALC_INPUT_ST_MASTER.
    MANUAL_ST_PRIORITY, INT) is the single source of truth. Editing priority in
    UPC writes it there (so allocation/ranking see it) AND mirrors a copy into the
    tracker head. Reading is done live from the master. '' clears to NULL; a
    non-integer is ignored."""
    s = str(raw).strip()
    if s == "":
        prio = None
    else:
        try:
            prio = int(float(s))
        except (TypeError, ValueError):
            return
    # 1) source of truth: the store master (no-op if the store isn't in it)
    conn.execute(text(f"UPDATE {MASTER} SET MANUAL_ST_PRIORITY=:p WHERE ST_CD=:s"),
                 {"p": prio, "s": st_cd})
    # 2) mirror into the tracker for the module's own record / export
    if _get_head(conn, st_cd) is None:
        conn.execute(text(f"INSERT INTO {HEAD} (st_cd) VALUES (:s)"), {"s": st_cd})
    conn.execute(text(f"UPDATE {HEAD} SET status_priority=:sp, updated_at=GETDATE() WHERE st_cd=:s"),
                 {"sp": (str(prio) if prio is not None else None), "s": st_cd})


# ══════════════════════════════════════════════════════════════════════════════
# Write ops
# ══════════════════════════════════════════════════════════════════════════════
def save_store(st_cd: str, proposed_opening_dt: Any = None, share_dt: Any = None,
               remarks: Optional[str] = None, source: str = "edit",
               user: Optional[str] = None, note: Optional[str] = None,
               **outcome) -> Dict[str, Any]:
    """Create/update one store's tracking. Appends history where values change."""
    st_cd = (st_cd or "").strip().upper()
    if not st_cd:
        raise ValueError("st_cd is required")
    ensure_tables()
    p = _to_date(proposed_opening_dt)
    sh = _to_date(share_dt)
    reactivated = False
    with data_engine.begin() as c:
        dres = _record_date_event(c, st_cd, p, sh, source, user, note)
        remark_changed = _record_remark_event(c, st_cd, remarks, source, user)
        status_changed = _record_status_event(c, st_cd, outcome.get("status"), user, source)
        _apply_layout_outcome(c, st_cd, outcome)
        if outcome.get("status_priority") is not None:
            _apply_priority(c, st_cd, outcome["status_priority"])
        # Auto status from the share (only when this call didn't set a status):
        #  • shared WITHOUT an opening date  → auto-CANCELLED (no date given).
        #  • a freshly given/changed date    → auto-ACTIVE (revive a dormant store,
        #    e.g. one previously cancelled/held/unset). OPENED is left as-is.
        auto_status = None
        if outcome.get("status") is None:
            if sh is not None and p is None:
                auto_status = "CANCELLED" if _record_status_event(c, st_cd, "CANCELLED", user, "auto-noshare") else None
            elif dres["recorded"]:
                cur = (_get_head(c, st_cd) or {}).get("status")
                if cur not in ("ACTIVE", "OPENED"):
                    auto_status = "ACTIVE" if _record_status_event(c, st_cd, "ACTIVE", user, "auto-date") else None
    return {"st_cd": st_cd, "date_changed": dres["changed"],
            "remark_changed": remark_changed, "status_changed": status_changed,
            "auto_status": auto_status}


def ingest_upload(file_bytes: bytes, user: Optional[str] = None) -> Dict[str, Any]:
    """Ingest an uploaded workbook. Columns (case/space-insensitive): ST_CD,
    PROPOSED_OPENING_DATE (/ OP_DATE / BGT_OP_DT), SHARE_DATE (/ DATE_OF_SHARING) —
    all three must exist. Per row: ST_CD + SHARE_DATE are required;
    PROPOSED_OPENING_DATE may be blank → the store shared with no date is
    auto-CANCELLED (a date given auto-reactivates it to ACTIVE). Remarks are NOT
    ingested — they are added in the UI after review."""
    ensure_tables()
    df = pd.read_excel(io.BytesIO(file_bytes), engine="openpyxl")
    # normalise headers → snake keys
    norm = {c: str(c).strip().lower().replace(" ", "_").replace("-", "_").replace("\n", "_")
            for c in df.columns}
    df = df.rename(columns=norm)

    def pick(*names):
        for n in names:
            if n in df.columns:
                return n
        return None

    c_st  = pick("st_cd", "stcd", "store", "store_code", "site_code")
    c_op  = pick("proposed_opening_date", "proposed_opening_dt", "op_date",
                 "opening_date", "bgt_op_dt", "latest_bgt_op_dt", "proposed_date")
    c_sh  = pick("share_date", "date_of_sharing", "share_dt", "shared_on",
                 "date_sharing", "1st_date_share")
    missing_cols = [name for name, col in
                    (("ST_CD", c_st), ("PROPOSED_OPENING_DATE", c_op), ("SHARE_DATE", c_sh))
                    if not col]
    if missing_cols:
        raise ValueError("Upload is missing mandatory column(s): " + ", ".join(missing_cols)
                         + ". Download the template.")

    processed = changed = created = skipped = cancelled = 0
    errors: List[str] = []
    seen: set = set()          # every valid store code present in this upload
    for i, r in df.iterrows():
        st_cd = str(r.get(c_st) or "").strip().upper()
        if not st_cd or st_cd in ("NAN", "NONE"):
            skipped += 1
            continue
        seen.add(st_cd)
        # ST_CD + SHARE_DATE are mandatory per row. PROPOSED_OPENING_DATE may be
        # blank — a store shared on a date WITHOUT an opening date is a cancel
        # signal (auto-set to CANCELLED); a date given (re)activates it.
        p, sh = _to_date(r.get(c_op)), _to_date(r.get(c_sh))
        if sh is None:
            errors.append(f"row {int(i) + 2} ({st_cd}): missing SHARE_DATE")
            continue
        try:
            existed = get_head_exists(st_cd)
            res = save_store(st_cd, proposed_opening_dt=p, share_dt=sh,
                             source="upload", user=user)
            processed += 1
            if not existed:
                created += 1
            if res["date_changed"]:
                changed += 1
            if res.get("auto_status") == "CANCELLED":
                cancelled += 1
        except Exception as e:
            errors.append(f"{st_cd}: {e}")
    # Each upload is the full current schedule: active stores absent from it were
    # not given a date this share → auto-cancel. Guarded on a non-empty upload.
    absent_cancelled = _cancel_absent(seen, user) if seen else 0
    return {"rows": int(len(df)), "processed": processed, "created": created,
            "changed": changed, "cancelled": cancelled + absent_cancelled,
            "absent_cancelled": absent_cancelled, "skipped": skipped,
            "errors": errors[:50], "error_count": len(errors)}


def _cancel_absent(present: set, user: Optional[str]) -> int:
    """Auto-cancel every currently-ACTIVE tracked store that is NOT in `present`
    (the set of store codes in the latest upload). Treats each upload as the full
    current schedule — a store dropped from it was 'not given a date' → CANCELLED.
    Leaves OPENED / HOLD / already-CANCELLED stores alone. Never runs on an empty
    upload (guarded by the caller)."""
    n = 0
    with data_engine.begin() as c:
        rows = c.execute(text(
            f"SELECT st_cd, status, actual_open_dt FROM {HEAD} "
            f"WHERE (status IS NULL OR status='ACTIVE')")).fetchall()
        for st_cd, status, ao in rows:
            if st_cd in present:
                continue
            if ao is not None:          # opened stores are terminal, don't cancel
                continue
            if _record_status_event(c, st_cd, "CANCELLED", user, "auto-absent"):
                n += 1
    return n


# ══════════════════════════════════════════════════════════════════════════════
# Bulk update — layout / display / remarks for many stores in one sheet
# ══════════════════════════════════════════════════════════════════════════════
_YES = {"y", "yes", "true", "1", "1.0", "done", "✓", "✔"}
_NO  = {"n", "no", "false", "0", "0.0", "✕", "✗", "x"}

_BULK_ALIASES = {
    "st":     ("st_cd", "stcd", "store", "store_code", "site_code"),
    "lay":    ("layout_generated", "layout", "layout_gen", "layout_status"),
    "lay_dt": ("layout_rec_date", "layout_rec_dt", "layout_received_date",
               "layout_received", "layout_date"),
    "dsp":    ("display_shared", "display_generated", "display", "display_status"),
    "dsp_dt": ("first_display_date", "first_disp_dt", "1st_display_date",
               "first_display_shared_date", "display_shared_date", "display_date"),
    "rmk":    ("remarks", "remark", "last_remarks", "last_remark"),
}


def _flag(v: Any) -> Any:
    """Y/N cell → True/False; blank → None; anything else → the raw text (an
    error for the caller to report)."""
    s = _clean_text(v)
    if s is None:
        return None
    if isinstance(v, bool):
        return v
    k = s.lower()
    if k in _YES:
        return True
    if k in _NO:
        return False
    return s


def parse_bulk(file_bytes: bytes) -> Dict[str, Any]:
    """Read a bulk-update sheet into per-store change requests. Pure — no DB.

    Columns (case/space-insensitive, aliases in _BULK_ALIASES): ST_CD (required)
    + any of LAYOUT_GENERATED (Y/N), LAYOUT_REC_DATE, DISPLAY_SHARED (Y/N),
    FIRST_DISPLAY_DATE, REMARKS. A blank cell means "leave as is". A date given
    with its Y/N cell blank implies Y. Returns {rows, items, errors, skipped}."""
    df = pd.read_excel(io.BytesIO(file_bytes), engine="openpyxl", dtype=object)
    norm = {c: str(c).strip().lower().replace(" ", "_").replace("-", "_").replace("\n", "_")
            for c in df.columns}
    df = df.rename(columns=norm)
    col = {k: next((n for n in names if n in df.columns), None) for k, names in _BULK_ALIASES.items()}
    if not col["st"]:
        raise ValueError("Bulk sheet is missing the ST_CD column. Download the bulk template.")
    if not any(col[k] for k in ("lay", "lay_dt", "dsp", "dsp_dt", "rmk")):
        raise ValueError("Bulk sheet has nothing to update — add LAYOUT_GENERATED, LAYOUT_REC_DATE, "
                         "DISPLAY_SHARED, FIRST_DISPLAY_DATE and/or REMARKS columns.")

    items: List[dict] = []
    errors: List[str] = []
    seen: Dict[str, int] = {}
    skipped = 0
    for i, r in df.iterrows():
        rowno = int(i) + 2
        st_cd = (_clean_text(r.get(col["st"])) or "").upper()
        if not st_cd:
            skipped += 1
            continue
        if st_cd in seen:
            errors.append(f"row {rowno} ({st_cd}): duplicate — already on row {seen[st_cd]}")
            continue
        seen[st_cd] = rowno
        item: Dict[str, Any] = {"row": rowno, "st_cd": st_cd}
        bad = []
        for fk, dk, label, dlabel in (("lay", "lay_dt", "LAYOUT_GENERATED", "LAYOUT_REC_DATE"),
                                      ("dsp", "dsp_dt", "DISPLAY_SHARED", "FIRST_DISPLAY_DATE")):
            flag = _flag(r.get(col[fk])) if col[fk] else None
            if flag is not None and not isinstance(flag, bool):
                bad.append(f"{label} must be Y or N (got '{flag}')")
                flag = None
            raw_dt = r.get(col[dk]) if col[dk] else None
            dt = _to_date(raw_dt) if _clean_text(raw_dt) is not None else None
            if _clean_text(raw_dt) is not None and dt is None:
                bad.append(f"{dlabel} is not a date (got '{_clean_text(raw_dt)}')")
            if dt is not None and flag is None:
                flag = True                      # a received/shared date implies Y
            item[fk], item[dk] = flag, dt
        item["rmk"] = _clean_text(r.get(col["rmk"])) if col["rmk"] else None
        if bad:
            errors.append(f"row {rowno} ({st_cd}): " + "; ".join(bad))
            continue
        items.append(item)
    return {"rows": int(len(df)), "items": items, "errors": errors, "skipped": skipped}


def ingest_bulk(file_bytes: bytes, user: Optional[str] = None) -> Dict[str, Any]:
    """Validate the whole bulk sheet first; apply only when it is clean (one
    transaction). Layout / display are plain state (no history, like the inline
    edit); a remark is recorded in REMARK_HIST only when its text changes. Y with
    no date fills today's date when the store has none yet (same as ticking the
    box in the UI). Stores must already be tracked."""
    ensure_tables()
    parsed = parse_bulk(file_bytes)
    items, errors = parsed["items"], list(parsed["errors"])
    with data_engine.connect() as c:
        tracked = {r[0]: dict(r._mapping) for r in c.execute(text(
            f"SELECT st_cd, layout_generated, layout_rec_dt, display_generated, first_disp_dt, "
            f"last_remarks FROM {HEAD}")).fetchall()}
    for it in items:
        if it["st_cd"] not in tracked:
            errors.append(f"row {it['row']} ({it['st_cd']}): store is not tracked — add it or upload the schedule first")
    errors.sort(key=lambda e: int(re.match(r"row (\d+)", e).group(1)) if re.match(r"row (\d+)", e) else 0)
    out = {"rows": parsed["rows"], "skipped": parsed["skipped"], "applied": False,
           "stores": 0, "layout_updated": 0, "display_updated": 0, "remarks_changed": 0,
           "unchanged": 0, "errors": errors[:50], "error_count": len(errors)}
    if errors:
        return out                               # validate-first: nothing written

    today = now_ist().date()
    with data_engine.begin() as c:
        for it in items:
            head = tracked[it["st_cd"]]
            fields: Dict[str, Any] = {}
            touched = False
            for fk, dk, gcol, dcol, ckey in (("lay", "lay_dt", "layout_generated", "layout_rec_dt", "layout_updated"),
                                             ("dsp", "dsp_dt", "display_generated", "first_disp_dt", "display_updated")):
                flag, dt = it[fk], it[dk]
                if flag is True and dt is None and head[dcol] is None:
                    dt = today
                changed = False
                if flag is not None and bool(head[gcol]) != flag:
                    fields[gcol] = flag
                    changed = True
                if dt is not None and dt != head[dcol]:
                    fields[dcol] = dt.isoformat()
                    changed = True
                if changed:
                    out[ckey] += 1
                    touched = True
            if fields:
                _apply_layout_outcome(c, it["st_cd"], fields)
            if it["rmk"] is not None and _record_remark_event(c, it["st_cd"], it["rmk"], "bulk", user):
                out["remarks_changed"] += 1
                touched = True
            if touched:
                out["stores"] += 1
            else:
                out["unchanged"] += 1
    out["applied"] = True
    return out


def bulk_template_bytes() -> bytes:
    """Bulk-update sheet pre-filled with every tracked store's CURRENT layout /
    display / last remark, so the user edits only what changed and re-uploads.
    SITE_NAME and STATUS are for reference only (ignored on upload)."""
    ensure_tables()
    with data_engine.connect() as c:
        rows = c.execute(text(f"""
            SELECT h.st_cd, m.ST_NM AS site_name, h.status, h.actual_open_dt,
                   h.layout_generated, h.layout_rec_dt, h.display_generated,
                   h.first_disp_dt, h.last_remarks
            FROM {HEAD} h LEFT JOIN {MASTER} m ON m.ST_CD = h.st_cd""")).mappings().all()
    order = {"ACTIVE": 0, "HOLD": 1, "OPENED": 2, "CANCELLED": 3}
    recs = []
    for r in rows:
        st = (r["status"] or "").upper()
        if st not in VALID_STATUS:
            st = "OPENED" if r["actual_open_dt"] else "ACTIVE"
        recs.append({
            "ST_CD": r["st_cd"], "SITE_NAME": r["site_name"] or "", "STATUS": st,
            "LAYOUT_GENERATED": "Y" if r["layout_generated"] else "N",
            "LAYOUT_REC_DATE": r["layout_rec_dt"],
            "DISPLAY_SHARED": "Y" if r["display_generated"] else "N",
            "FIRST_DISPLAY_DATE": r["first_disp_dt"],
            "REMARKS": _clean_text(r["last_remarks"]) or "",
        })
    recs.sort(key=lambda x: (order.get(x["STATUS"], 9), x["ST_CD"]))
    cols = ["ST_CD", "SITE_NAME", "STATUS", "LAYOUT_GENERATED", "LAYOUT_REC_DATE",
            "DISPLAY_SHARED", "FIRST_DISPLAY_DATE", "REMARKS"]
    data = pd.DataFrame(recs, columns=cols)
    notes = pd.DataFrame([
        ["ST_CD", "Yes", "Store code — must already be tracked in UPC Store Tracking."],
        ["SITE_NAME / STATUS", "Info", "For reference only — ignored on upload."],
        ["LAYOUT_GENERATED", "Optional", "Y or N. Blank = leave as is. Y with no date fills today's date if the store has none."],
        ["LAYOUT_REC_DATE", "Optional", "Layout received date. A date with LAYOUT_GENERATED blank counts as Y."],
        ["DISPLAY_SHARED", "Optional", "Y or N. Blank = leave as is. Y with no date fills today's date if the store has none."],
        ["FIRST_DISPLAY_DATE", "Optional", "1st display shared date. A date with DISPLAY_SHARED blank counts as Y."],
        ["REMARKS", "Optional", "New remark. Recorded in remark history only if it differs from the current one. Blank = leave as is."],
        ["", "", ""],
        ["Blank cells", "", "Never clear anything — use the Edit form on the page to clear a date or remark."],
        ["Validation", "", "The whole sheet is checked first. If any row has an error, NOTHING is saved — fix the rows listed and upload again."],
        ["Date format", "", "Excel date, YYYY-MM-DD (2026-07-22) or DD-MM-YYYY (22-07-2026)."],
    ], columns=["Column", "Required", "Description"])
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        data.to_excel(w, index=False, sheet_name="Bulk Update")
        notes.to_excel(w, index=False, sheet_name="Instructions")
        ws = w.sheets["Bulk Update"]
        for i, width in enumerate([10, 28, 12, 18, 18, 16, 20, 60]):
            ws.column_dimensions[chr(65 + i)].width = width
        for cell in ws["E"][1:] + ws["G"][1:]:
            cell.number_format = "yyyy-mm-dd"
        from openpyxl.worksheet.datavalidation import DataValidation
        dv = DataValidation(type="list", formula1='"Y,N"', allow_blank=True)
        ws.add_data_validation(dv)
        last = max(len(recs) + 1, 500)
        dv.add(f"D2:D{last}")
        dv.add(f"F2:F{last}")
        ws.freeze_panes = "B2"
        wi = w.sheets["Instructions"]
        for i, width in enumerate([22, 10, 100]):
            wi.column_dimensions[chr(65 + i)].width = width
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════════════════════
# Per-user table layout (which columns are hidden, column widths)
# ══════════════════════════════════════════════════════════════════════════════
_PREF_KEY = re.compile(r"^[A-Za-z0-9_]{1,64}$")
_TABLE_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def _clean_prefs(prefs: Any) -> Dict[str, Any]:
    """Keep only well-formed keys: hidden = list of column keys, widths = {key: px},
    font = table text size S / M / L (default S), order = column keys in the
    user's display order ([] = page default)."""
    prefs = prefs if isinstance(prefs, dict) else {}
    hidden = [k for k in (prefs.get("hidden") or []) if isinstance(k, str) and _PREF_KEY.match(k)][:80]
    widths: Dict[str, int] = {}
    for k, v in (prefs.get("widths") or {}).items():
        if isinstance(k, str) and _PREF_KEY.match(k):
            try:
                widths[k] = max(30, min(1200, int(v)))
            except (TypeError, ValueError):
                continue
    font = prefs.get("font") if prefs.get("font") in ("S", "M", "L") else "S"
    order: List[str] = []
    for k in (prefs.get("order") or []):
        if isinstance(k, str) and _PREF_KEY.match(k) and k not in order and len(order) < 80:
            order.append(k)                                  # keep the user's sequence, drop repeats
    # popup tables (Excess control, MAJ_CAT gap, SLOC …): their own columns / order / widths
    tables: Dict[str, Any] = {}
    raw_tables = prefs.get("tables") if isinstance(prefs.get("tables"), dict) else {}
    for tid, tp in raw_tables.items():
        if isinstance(tid, str) and _TABLE_ID.match(tid) and isinstance(tp, dict) and len(tables) < 30:
            sub = _clean_prefs({"hidden": tp.get("hidden"), "widths": tp.get("widths"), "order": tp.get("order")})
            tables[tid] = {k: sub[k] for k in ("hidden", "widths", "order")}
    return {"hidden": sorted(set(hidden)), "widths": widths, "font": font, "order": order,
            "charts": bool(prefs.get("charts")),                    # charts panel open?
            "tables": tables}


def get_prefs(username: str) -> Dict[str, Any]:
    ensure_tables()
    with data_engine.connect() as c:
        raw = c.execute(text(f"SELECT prefs FROM {UPREF} WHERE username=:u"),
                        {"u": username}).scalar()
    if not raw:
        return {"hidden": None, "widths": {}, "saved": False}   # None hidden = page default
    try:
        return {**_clean_prefs(json.loads(raw)), "saved": True}
    except ValueError:
        return {"hidden": None, "widths": {}, "saved": False}


def save_prefs(username: str, prefs: Any) -> Dict[str, Any]:
    ensure_tables()
    clean = _clean_prefs(prefs)
    payload = json.dumps(clean)
    with data_engine.begin() as c:
        n = c.execute(text(f"UPDATE {UPREF} SET prefs=:p, updated_at=GETDATE() WHERE username=:u"),
                      {"p": payload, "u": username}).rowcount
        if not n:
            c.execute(text(f"INSERT INTO {UPREF} (username, prefs) VALUES (:u, :p)"),
                      {"u": username, "p": payload})
    return {**clean, "saved": True}


def get_head_exists(st_cd: str) -> bool:
    with data_engine.connect() as c:
        return c.execute(text(f"SELECT 1 FROM {HEAD} WHERE st_cd=:s"),
                         {"s": st_cd.strip().upper()}).first() is not None


def delete_store(st_cd: str) -> None:
    st_cd = st_cd.strip().upper()
    with data_engine.begin() as c:
        for t in (RHIST, DHIST, SHIST, HEAD):
            c.execute(text(f"DELETE FROM {t} WHERE st_cd=:s"), {"s": st_cd})


def compare_master() -> Dict[str, Any]:
    """Reconcile this tracker against the store master (ST_STATUS UPC = upcoming).
    Stores whose two statuses agree are NOT listed (e.g. Opened here and OLD in
    the master is consistent). Three mismatch buckets:
    • missing  — UPC in the master but never scheduled here (no tracker row).
    • not_upc  — still Active / Hold here, but the master no longer says UPC (it
                 says OLD = already open) or the store isn't in the master.
    • stale    — Cancelled or Opened here, but the master still says UPC, so the
                 grid / allocation still treat it as an upcoming store."""
    ensure_tables()
    eff = (f"CASE WHEN h.status IN ('ACTIVE','OPENED','HOLD','CANCELLED') THEN h.status "
           f"WHEN h.actual_open_dt IS NOT NULL THEN 'OPENED' ELSE 'ACTIVE' END")
    with data_engine.connect() as c:
        missing = c.execute(text(f"""
            SELECT m.ST_CD AS st_cd, m.ST_NM AS site_name, m.RDC AS rdc, m.HUB AS hub, m.OP_DT AS op_dt
            FROM {MASTER} m
            WHERE m.ST_STATUS = 'UPC'
              AND NOT EXISTS (SELECT 1 FROM {HEAD} h WHERE h.st_cd = m.ST_CD)
            ORDER BY m.OP_DT, m.ST_CD""")).mappings().all()
        rows = c.execute(text(f"""
            SELECT h.st_cd AS st_cd, m.ST_NM AS site_name, m.RDC AS rdc, m.HUB AS hub,
                   m.ST_STATUS AS master_status, m.OP_DT AS op_dt, {eff} AS status,
                   h.latest_proposed_dt AS latest_dt, h.actual_open_dt AS actual_open_dt
            FROM {HEAD} h
            LEFT JOIN {MASTER} m ON m.ST_CD = h.st_cd
            ORDER BY h.st_cd""")).mappings().all()
        upc_total = c.execute(text(f"SELECT COUNT(*) FROM {MASTER} WHERE ST_STATUS='UPC'")).scalar() or 0
        tracked_total = c.execute(text(f"SELECT COUNT(*) FROM {HEAD}")).scalar() or 0
    today = now_ist().date()

    def ident(r):
        return {"st_cd": r["st_cd"], "site_name": r["site_name"], "rdc": r["rdc"], "hub": r["hub"]}

    miss = []
    for r in missing:
        op = r["op_dt"].date() if isinstance(r["op_dt"], datetime) else r["op_dt"]
        bad = op is None or op.year < 2000                     # 01-Jan-1900 style placeholders
        miss.append({**ident(r), "op_dt": None if bad else _iso(op), "date_invalid": bad,
                     "days_to_open": None if bad else (op - today).days})
    not_upc, stale = [], []
    for r in rows:
        ms, st = r["master_status"], r["status"]
        if ms == "UPC" and st in ("CANCELLED", "OPENED"):
            stale.append({**ident(r), "status": st, "master_status": ms,
                          "actual_open_dt": _iso(r["actual_open_dt"])})
        elif ms != "UPC" and st in ("ACTIVE", "HOLD"):
            not_upc.append({**ident(r), "status": st, "master_status": ms or "(not in master)",
                            "master_op_dt": _iso(r["op_dt"]), "latest_dt": _iso(r["latest_dt"])})
    return {
        "upc_master_total": upc_total, "tracked_total": tracked_total,
        "missing": miss, "missing_count": len(miss),
        "missing_due_60": sum(1 for x in miss if x["days_to_open"] is not None and x["days_to_open"] <= 60),
        "not_upc": not_upc, "not_upc_count": len(not_upc),
        "stale": stale, "stale_count": len(stale),
    }


def reset_all() -> Dict[str, Any]:
    """Wipe ALL module-owned data (head + date/remark/status history) and reset
    identity seeds to 0 (fresh start). Does NOT touch the external sources (store
    master, grid, product view) — including the priorities already written to
    Master_ALC_INPUT_ST_MASTER.MANUAL_ST_PRIORITY. Idempotent."""
    ensure_tables()
    tables = [HEAD, DHIST, RHIST, SHIST]
    removed: Dict[str, int] = {}
    for t in tables:
        with data_engine.connect() as c:
            removed[t] = c.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar() or 0
        try:
            # TRUNCATE clears rows AND reseeds identity to 0 (true "from 0").
            with data_engine.begin() as c:
                c.execute(text(f"TRUNCATE TABLE {t}"))
        except Exception:
            # fallback where TRUNCATE isn't permitted: DELETE + reseed identity.
            with data_engine.begin() as c:
                c.execute(text(f"DELETE FROM {t}"))
                try:
                    c.execute(text(f"DBCC CHECKIDENT ('{t}', RESEED, 0)"))
                except Exception:
                    pass
    return {"cleared": removed, "total": sum(removed.values())}


def compact_history() -> Dict[str, Any]:
    """Clean up date history built under the old rule: for each store keep only
    the baseline (first) row + rows where the proposed date genuinely changed,
    deleting redundant same-date re-shares. Re-flags `changed`/`prev_proposed_dt`
    and recomputes `date_change_count` on the head. `date_given_count` (how many
    times a date was shared) is preserved. Idempotent."""
    ensure_tables()
    removed = stores = 0
    with data_engine.begin() as c:
        st_cds = [r[0] for r in c.execute(text(f"SELECT DISTINCT st_cd FROM {DHIST}")).fetchall()]
        for st in st_cds:
            rows = c.execute(text(
                f"SELECT id, proposed_opening_dt FROM {DHIST} WHERE st_cd=:s "
                f"ORDER BY changed_at, id"), {"s": st}).fetchall()
            prev = None
            first_seen = False
            changes = 0
            for rid, pod in rows:
                if not first_seen:
                    first_seen = True
                    c.execute(text(f"UPDATE {DHIST} SET changed=0, prev_proposed_dt=NULL WHERE id=:i"), {"i": rid})
                    prev = pod
                    continue
                is_change = pod is not None and prev is not None and pod != prev
                if is_change:
                    c.execute(text(f"UPDATE {DHIST} SET changed=1, prev_proposed_dt=:p WHERE id=:i"),
                              {"p": prev, "i": rid})
                    prev = pod
                    changes += 1
                else:
                    c.execute(text(f"DELETE FROM {DHIST} WHERE id=:i"), {"i": rid})
                    removed += 1
            # recompute first/latest proposed + share dates from the surviving rows,
            # so a re-share that wrongly advanced latest_share_dt is corrected.
            surv = c.execute(text(
                f"SELECT proposed_opening_dt, share_dt FROM {DHIST} WHERE st_cd=:s "
                f"ORDER BY changed_at, id"), {"s": st}).fetchall()
            if surv:
                fp, fsh = surv[0]
                lp = next((p for p, _ in reversed(surv) if p is not None), fp)
                lsh = next((sh for _, sh in reversed(surv) if sh is not None), fsh)
                c.execute(text(f"""UPDATE {HEAD} SET date_change_count=:n,
                        first_proposed_dt=:fp, latest_proposed_dt=:lp,
                        first_share_dt=:fsh, latest_share_dt=:lsh, updated_at=GETDATE()
                        WHERE st_cd=:s"""),
                        {"n": changes, "fp": fp, "lp": lp, "fsh": fsh, "lsh": lsh, "s": st})
            else:
                c.execute(text(f"UPDATE {HEAD} SET date_change_count=:n, updated_at=GETDATE() WHERE st_cd=:s"),
                          {"n": changes, "s": st})
            stores += 1

        # scrub NaN-like junk remarks ("nan"/"none"/"") left by earlier uploads
        bad_remarks = 0
        rrows = c.execute(text(f"SELECT id, remarks FROM {RHIST}")).fetchall()
        for rid, rm in rrows:
            if _clean_text(rm) is None:
                c.execute(text(f"DELETE FROM {RHIST} WHERE id=:i"), {"i": rid})
                bad_remarks += 1
        # recompute last_remarks + remarks_change_count from the surviving rows
        for st in [r[0] for r in c.execute(text(f"SELECT DISTINCT st_cd FROM {HEAD}")).fetchall()]:
            rr = c.execute(text(f"SELECT remarks FROM {RHIST} WHERE st_cd=:s ORDER BY changed_at, id"),
                           {"s": st}).fetchall()
            last = rr[-1][0] if rr else None
            c.execute(text(f"UPDATE {HEAD} SET last_remarks=:r, remarks_change_count=:n WHERE st_cd=:s"),
                      {"r": last, "n": len(rr), "s": st})
    return {"stores": stores, "removed_rows": removed, "removed_remarks": bad_remarks}


# ══════════════════════════════════════════════════════════════════════════════
# Read ops (live joins + derived)
# ══════════════════════════════════════════════════════════════════════════════
def _grid_agg_cte(segments, sloc_cols: List[str]) -> str:
    """Per-store metrics = SUM over grid rows whose MAJ_CAT falls in the selected
    segments (APP/GM by default), via the MASTER_PRODUCT MAJ_CAT→SEG map.
    `sloc_cols` = the request's _sloc_cols() list (read once, never kept)."""
    segs = _clean_segments(segments)
    inlist = ", ".join(f"'{s}'" for s in segs)   # segs validated → safe to inline
    # bracket-quote the source col (many start with a digit / contain odd chars)
    # and use a positional alias so ANY column name is safe downstream.
    sloc = "".join(f",\n               SUM(g.[{col}]) AS [sloc_{i}]"
                   for i, col in enumerate(sloc_cols))
    return f"""
    WITH seg_cats AS (
        SELECT DISTINCT MAJ_CAT FROM {MPROD} WHERE SEG IN ({inlist})
    ),
    grid_agg AS (
        SELECT g.WERKS AS ST_CD,
               SUM(g.MBQ)      AS mbq_100,
               SUM(g.STK_TTL)  AS total_stock,
               SUM(g.DISP_Q)   AS disp_q{sloc}
        FROM {GRID} g
        JOIN seg_cats sc ON sc.MAJ_CAT = g.MAJ_CAT
        GROUP BY g.WERKS
    ),
    {_mj_ctes()},
    mj_gap AS (
        -- MAJ_CAT-wise gap, then summed per store: excess in one MJ never
        -- offsets a shortage in another. stock_bu = stock up to MBQ per MJ.
        SELECT WERKS AS ST_CD,
               SUM(short_q)  AS short_q,
               SUM(excess_q) AS excess_q,
               SUM(stock_bu) AS stock_bu,
               SUM(CASE WHEN short_q  > 0 THEN 1 ELSE 0 END) AS short_mj,
               SUM(CASE WHEN excess_q > 0 THEN 1 ELSE 0 END) AS excess_mj
        FROM mj
        GROUP BY WERKS
    )"""


def _mj_ctes(werks_filter: str = "") -> str:
    """`mj` = one row per store × MAJ_CAT (selected segments) with MBQ, stock and
    the gap: short = MBQ − stock, excess = stock − MBQ (each floored at 0),
    stock_bu = MIN(stock, MBQ). Needs the `seg_cats` CTE before it."""
    return f"""mj AS (
        SELECT g.WERKS, g.MAJ_CAT, x.mbq, x.stk,
               CASE WHEN x.mbq > x.stk THEN x.mbq - x.stk ELSE 0 END AS short_q,
               CASE WHEN x.stk > x.mbq THEN x.stk - x.mbq ELSE 0 END AS excess_q,
               CASE WHEN x.stk < x.mbq THEN x.stk ELSE x.mbq END     AS stock_bu
        FROM (SELECT g.WERKS, g.MAJ_CAT, SUM(ISNULL(g.MBQ, 0)) AS mbq, SUM(ISNULL(g.STK_TTL, 0)) AS stk
              FROM {GRID} g JOIN seg_cats sc ON sc.MAJ_CAT = g.MAJ_CAT
              {werks_filter}
              GROUP BY g.WERKS, g.MAJ_CAT) g
        CROSS APPLY (SELECT g.mbq AS mbq, CASE WHEN g.stk < 0 THEN 0 ELSE g.stk END AS stk) x
    )"""


_HIER_TTL = 900                                  # seconds the MAJ_CAT → SEG / DIV / SUB_DIV / SSN map is kept
_hier_cache: Dict[str, Any] = {"at": 0.0, "map": {}}


def _mj_hierarchy() -> Dict[str, Dict[str, Any]]:
    """MAJ_CAT → {seg, div, sub_div, ssn} from the product master (cached 15 min; ~0.9 s to read).
    SEG / DIV / SUB_DIV are one value per MAJ_CAT; SSN is per article, so a MAJ_CAT whose
    articles carry more than one season gets the season most of its articles have."""
    import time
    if _hier_cache["map"] and time.time() - _hier_cache["at"] < _HIER_TTL:
        return _hier_cache["map"]
    sql = f"""SELECT MAJ_CAT, SEG, DIV, SUB_DIV, SSN FROM (
                SELECT MAJ_CAT, MAX(SEG) AS SEG, MAX(DIV) AS DIV, MAX(SUB_DIV) AS SUB_DIV, SSN,
                       ROW_NUMBER() OVER (PARTITION BY MAJ_CAT ORDER BY COUNT(*) DESC, SSN) AS rn
                FROM {MPROD} WHERE MAJ_CAT IS NOT NULL GROUP BY MAJ_CAT, SSN) x
              WHERE rn = 1"""
    with data_engine.connect() as c:
        rows = c.execute(text(sql)).fetchall()
    _hier_cache["map"] = {str(r[0]).strip().upper(): {"seg": r[1], "div": r[2], "sub_div": r[3], "ssn": r[4]}
                          for r in rows}
    _hier_cache["at"] = time.time()
    return _hier_cache["map"]


def _mj_sloc(c, st_cd: str, cols: List[str]) -> Dict[str, Dict[str, float]]:
    """MAJ_CAT → {grid SLOC column: qty} for one store, non-zero only. STK_TTL is the sum of
    these columns (the grid builds it that way), so they say where the stock is.
    `cols` = _sloc_cols(c), read on the same connection just before."""
    if not cols:
        return {}
    sel = ", ".join(f"SUM(g.[{col}]) AS [s{i}]" for i, col in enumerate(cols))
    out: Dict[str, Dict[str, float]] = {}
    for r in c.execute(text(f"SELECT g.MAJ_CAT, {sel} FROM {GRID} g WHERE g.WERKS = :s GROUP BY g.MAJ_CAT"),
                       {"s": st_cd}).mappings().all():
        d = {col: _num(r[f"s{i}"]) for i, col in enumerate(cols)}
        out[r["MAJ_CAT"]] = {k: v for k, v in d.items() if v}
    return out


def _sloc_kinds(c, slocs) -> Dict[str, Any]:
    """What each SLOC is (Data Validation → Store Sloc Validation categories): {"of": {sloc: code},
    "list": [{code, label, step}]} in the stop-step order. Falls back to the names when the
    category tables can't be read."""
    from app.services import sloc_category as slc
    try:
        cats = slc.load(c)
        of = {s: v["category"] for s, v in slc.categories_for(c, slocs, cats).items()}
    except Exception as e:                                     # read-only users / missing table
        logger.warning(f"UPC mj: SLOC categories by name only ({e})")
        cats = slc._order(slc._builtin_rows())
        of = {s: slc.name_rule(s) for s in slocs}
    used = set(of.values())
    return {"of": of, "list": [{"code": k["code"], "label": k["label"], "step": k["step"]}
                               for k in cats if k["code"] in used]}


def mj_breakdown(st_cd: str, segments=DEFAULT_SEG) -> Dict[str, Any]:
    """One store's MAJ_CAT-wise MBQ / stock / short / excess / stock BU (selected
    segments) — the detail behind the Short / Excess columns. Each MAJ_CAT also carries
    its SEG / DIV / SUB_DIV / SSN (to filter on) and `sloc` = where its stock is
    (grid SLOC → qty); `sloc_kinds` says what each SLOC is."""
    st_cd = st_cd.strip().upper()
    inlist = ", ".join(f"'{s}'" for s in _clean_segments(segments))
    sql = (f"WITH seg_cats AS (SELECT DISTINCT MAJ_CAT FROM {MPROD} WHERE SEG IN ({inlist})), "
           + _mj_ctes("WHERE g.WERKS = :s")
           + " SELECT MAJ_CAT, mbq, stk, short_q, excess_q, stock_bu FROM mj")
    def run(c, cols):
        rows = c.execute(text(sql), {"s": st_cd}).mappings().all()
        sloc = _mj_sloc(c, st_cd, cols)
        return rows, sloc, _sloc_kinds(c, sorted({k for d in sloc.values() for k in d}))

    rows, sloc, kinds = _with_grid_cols(run)
    hier = _mj_hierarchy()
    mjs = []
    for r in rows:
        h = hier.get(str(r["MAJ_CAT"]).strip().upper(), {})
        mbq, stk = _num(r["mbq"]), _num(r["stk"])
        mjs.append({"seg": h.get("seg"), "div": h.get("div"), "sub_div": h.get("sub_div"), "ssn": h.get("ssn"),
                    "maj_cat": r["MAJ_CAT"], "mbq": mbq, "stock": stk,
                    "short_q": _num(r["short_q"]), "excess_q": _num(r["excess_q"]), "stock_bu": _num(r["stock_bu"]),
                    "fr_pct": round(stk / mbq * 100, 1) if mbq else None,
                    "sloc": sloc.get(r["MAJ_CAT"], {})})
    tot = {k: round(sum(m[k] or 0 for m in mjs), 3) for k in ("mbq", "stock", "short_q", "excess_q", "stock_bu")}
    return {"st_cd": st_cd, "segments": list(_clean_segments(segments)), "mj_count": len(mjs), "totals": tot,
            "sloc_kinds": kinds,
            "short": sorted([m for m in mjs if (m["short_q"] or 0) > 0], key=lambda m: -m["short_q"]),
            "excess": sorted([m for m in mjs if (m["excess_q"] or 0) > 0], key=lambda m: -m["excess_q"]),
            # every MAJ_CAT (MBQ detail), biggest MBQ first
            "all": sorted(mjs, key=lambda m: -(m["mbq"] or 0))}


# ══════════════════════════════════════════════════════════════════════════════
# Short / Excess report — store × MAJ_CAT, to act on
# ══════════════════════════════════════════════════════════════════════════════
GAP_REPORT_STATUSES = ("ACTIVE", "HOLD")          # default stores: those still to open

# what each row asks for — short: send more; excess: stop what is still in the pipeline
# (pending allocation, DO / STO, PRD at RDC, PTL); excess already past the RDC can't be stopped
ACT_SEND, ACT_STOP, ACT_LEFT, ACT_OK = "Send more", "Stop in pipeline", "Excess left RDC", "Balanced"


def _gap_stores(c) -> Dict[str, Dict[str, Any]]:
    """Tracked stores → name, RDC, HUB, status (as the main table shows it), opening date, days left."""
    rows = c.execute(text(f"""SELECT h.st_cd, m.ST_NM AS site_name, m.RDC AS rdc, m.HUB AS hub,
                                     h.status, h.actual_open_dt, h.latest_proposed_dt
                              FROM {HEAD} h LEFT JOIN {MASTER} m ON m.ST_CD = h.st_cd""")).mappings().all()
    today = date.today()
    out = {}
    for r in rows:
        st = (r["status"] or "").strip().upper()
        if st not in VALID_STATUS:
            st = "OPENED" if r["actual_open_dt"] else "ACTIVE"
        lp = r["latest_proposed_dt"]
        lp = lp.date() if isinstance(lp, datetime) else lp
        out[str(r["st_cd"]).strip().upper()] = {
            "site_name": r["site_name"], "rdc": r["rdc"], "hub": r["hub"], "status": st,
            "opening_dt": _iso(lp),
            "bal_days": (lp - today).days if (lp and st not in ("OPENED", "CANCELLED")) else None}
    return out


def gap_report(segments=DEFAULT_SEG, stores: Optional[List[str]] = None, allow=None) -> Dict[str, Any]:
    """Store × MAJ_CAT short and excess (selected segments) for the given stores — default every
    Active / Hold tracked store. Each row: the store, the MAJ_CAT's SEG / DIV / SUB_DIV / SSN, MBQ /
    stock / short / excess / stock BU / FR %, its stock per SLOC category (`k_<CODE>`), how much of
    it is still in the pipeline (`pipeline` = categories with a stop step), the excess that can be
    stopped there (`can_stop` = MIN(excess, pipeline)) and the rest (`left_rdc`), and `action`.
    `allow(store, maj_cat)` → bool limits the rows (the user's data scope). Read-only."""
    segs = _clean_segments(segments)
    inlist = ", ".join(f"'{s}'" for s in segs)
    hier = _mj_hierarchy()

    def run(c, cols):
        info = _gap_stores(c)
        if stores is None:
            want = sorted(s for s, v in info.items() if v["status"] in GAP_REPORT_STATUSES)
        else:
            asked = {str(s).strip().upper() for s in stores if str(s).strip()}
            want = sorted(s for s in info if s in asked)
        if allow is not None:
            want = [s for s in want if allow(s, None)]
        kinds = _sloc_kinds(c, cols)
        gap, sloc = [], []
        if want:
            binds = {f"s{i}": s for i, s in enumerate(want)}
            wf = "WHERE g.WERKS IN (" + ", ".join(f":s{i}" for i in range(len(want))) + ")"
            gap = c.execute(text(
                f"WITH seg_cats AS (SELECT DISTINCT MAJ_CAT FROM {MPROD} WHERE SEG IN ({inlist})), " + _mj_ctes(wf)
                + " SELECT WERKS, MAJ_CAT, mbq, stk, short_q, excess_q, stock_bu FROM mj WHERE mbq > 0 OR stk > 0"),
                binds).mappings().all()
            if cols:
                sel = ", ".join(f"SUM(g.[{col}]) AS [s{i}]" for i, col in enumerate(cols))
                sloc = c.execute(text(f"SELECT g.WERKS, g.MAJ_CAT, {sel} FROM {GRID} g {wf} GROUP BY g.WERKS, g.MAJ_CAT"),
                                 binds).mappings().all()
        return cols, info, kinds, gap, sloc

    cols, info, kinds, gap, sloc = _with_grid_cols(run)
    steps = {k["code"]: k["step"] for k in kinds["list"]}
    of = kinds["of"]
    by_cat: Dict[tuple, Dict[str, float]] = {}
    for r in sloc:
        d: Dict[str, float] = {}
        for i, col in enumerate(cols):
            v = _num(r[f"s{i}"])
            if v:
                code = of.get(col, "OTHER")
                d[code] = round(d.get(code, 0.0) + v, 3)
        by_cat[(r["WERKS"], r["MAJ_CAT"])] = d
    rows = []
    for r in gap:
        st, mj = str(r["WERKS"]).strip().upper(), r["MAJ_CAT"]
        if allow is not None and not allow(st, mj):
            continue
        s, h = info.get(st, {}), hier.get(str(mj).strip().upper(), {})
        mbq, stk = _num(r["mbq"]) or 0.0, _num(r["stk"]) or 0.0
        short, excess = _num(r["short_q"]) or 0.0, _num(r["excess_q"]) or 0.0
        cats = by_cat.get((r["WERKS"], mj), {})
        pipe = round(sum(v for k, v in cats.items() if steps.get(k)), 3)
        can_stop = round(max(0.0, min(excess, pipe)), 3)       # a SLOC can be negative → pipeline < 0
        rows.append({
            "st_cd": st, "site_name": s.get("site_name"), "rdc": s.get("rdc"), "hub": s.get("hub"),
            "status": s.get("status"), "opening_dt": s.get("opening_dt"), "bal_days": s.get("bal_days"),
            "seg": h.get("seg"), "div": h.get("div"), "sub_div": h.get("sub_div"), "ssn": h.get("ssn"), "maj_cat": mj,
            "mbq": mbq, "stock": stk, "short_q": short, "excess_q": excess, "stock_bu": _num(r["stock_bu"]) or 0.0,
            "fr_pct": round(stk / mbq * 100, 1) if mbq else None,
            **{f"k_{k}": v for k, v in cats.items()},
            "pipeline": pipe, "can_stop": can_stop, "left_rdc": round(excess - can_stop, 3),
            "action": ACT_SEND if short > 0 else ACT_STOP if can_stop > 0 else ACT_LEFT if excess > 0 else ACT_OK})
    rows.sort(key=lambda x: (x["st_cd"], -(x["short_q"] + x["excess_q"])))
    per: Dict[str, Dict[str, Any]] = {}
    for x in rows:
        p = per.setdefault(x["st_cd"], {**{k: x[k] for k in ("st_cd", "site_name", "rdc", "hub", "status", "opening_dt", "bal_days")},
                           "mj": 0, "mbq": 0.0, "stock": 0.0, "short_q": 0.0, "excess_q": 0.0, "stock_bu": 0.0,
                              "can_stop": 0.0, "left_rdc": 0.0, "short_mj": 0, "excess_mj": 0})
        p["mj"] += 1
        for k in ("mbq", "stock", "short_q", "excess_q", "stock_bu", "can_stop", "left_rdc"):
            p[k] = round(p[k] + (x[k] or 0), 3)
        p["short_mj"] += x["short_q"] > 0
        p["excess_mj"] += x["excess_q"] > 0
    for p in per.values():
        p["fr_bu_pct"] = round(p["stock_bu"] / p["mbq"] * 100, 2) if p["mbq"] else None
    tot = {k: round(sum(x[k] for x in rows), 3) for k in ("mbq", "stock", "short_q", "excess_q", "stock_bu", "can_stop", "left_rdc")}
    return {"segments": list(segs), "generated_at": now_ist().strftime("%Y-%m-%d %H:%M"),
            "store_count": len(per), "row_count": len(rows), "totals": tot,
            "sloc_kinds": [k for k in kinds["list"]], "stores": sorted(per.values(), key=lambda p: p["st_cd"]),
            "rows": rows}


def gap_report_xlsx(rep: Dict[str, Any]) -> bytes:
    """The Short / Excess report as a workbook: every row, Short, Excess (to act on), By store,
    By MAJ_CAT and how the figures are worked out."""
    cats = rep.get("sloc_kinds") or []
    # store code + name only (user, 2026-11-06: no RDC / status / opening date in the report)
    head = [("st_cd", "ST_CD"), ("site_name", "STORE NAME"), ("seg", "SEG"), ("div", "DIV"),
            ("sub_div", "SUB_DIV"), ("maj_cat", "MAJ_CAT"), ("ssn", "SSN"), ("mbq", "MBQ"), ("stock", "STOCK"),
            ("short_q", "SHORT"), ("excess_q", "EXCESS"), ("stock_bu", "STK BU"), ("fr_pct", "FR %"),
            ("action", "ACTION"), ("can_stop", "EXCESS CAN STOP (UP TO)"), ("left_rdc", "EXCESS LEFT RDC"),
            ("pipeline", "STOCK IN PIPELINE")] + [(f"k_{k['code']}", k["label"].upper()) for k in cats]
    rows = rep.get("rows") or []

    def frame(rs, cols=head):
        return pd.DataFrame([{label: r.get(key) for key, label in cols} for r in rs], columns=[c[1] for c in cols])

    short = sorted([r for r in rows if r["short_q"] > 0], key=lambda r: (r["st_cd"], -r["short_q"]))
    excess = sorted([r for r in rows if r["excess_q"] > 0], key=lambda r: (r["st_cd"], -r["can_stop"], -r["excess_q"]))
    by_mj: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        m = by_mj.setdefault(r["maj_cat"], {"seg": r["seg"], "div": r["div"], "sub_div": r["sub_div"], "maj_cat": r["maj_cat"],
                                            "ssn": r["ssn"], "stores": 0, "mbq": 0.0, "stock": 0.0, "short_q": 0.0,
                                            "excess_q": 0.0, "can_stop": 0.0, "left_rdc": 0.0, "short_st": 0, "excess_st": 0})
        m["stores"] += 1
        for k in ("mbq", "stock", "short_q", "excess_q", "can_stop", "left_rdc"):
            m[k] = round(m[k] + (r[k] or 0), 3)
        m["short_st"] += r["short_q"] > 0
        m["excess_st"] += r["excess_q"] > 0
    st_cols = [("st_cd", "ST_CD"), ("site_name", "STORE NAME"), ("mj", "MAJ_CATS"), ("mbq", "MBQ"),
               ("stock", "STOCK"), ("short_q", "SHORT"), ("short_mj", "MAJ_CATS SHORT"), ("excess_q", "EXCESS"),
               ("excess_mj", "MAJ_CATS IN EXCESS"), ("can_stop", "EXCESS CAN STOP (UP TO)"),
               ("left_rdc", "EXCESS LEFT RDC"), ("stock_bu", "STK BU"), ("fr_bu_pct", "FR BU %")]
    mj_cols = [("seg", "SEG"), ("div", "DIV"), ("sub_div", "SUB_DIV"), ("maj_cat", "MAJ_CAT"), ("ssn", "SSN"),
               ("stores", "STORES"), ("mbq", "MBQ"), ("stock", "STOCK"), ("short_q", "SHORT"), ("short_st", "STORES SHORT"),
               ("excess_q", "EXCESS"), ("excess_st", "STORES IN EXCESS"), ("can_stop", "EXCESS CAN STOP (UP TO)"),
               ("left_rdc", "EXCESS LEFT RDC")]
    about = pd.DataFrame({"What": [
        "Generated", "Segments", "Stores",
        "SHORT", "EXCESS", "STK BU", "FR %", "STOCK IN PIPELINE", "EXCESS CAN STOP (UP TO)", "EXCESS LEFT RDC", "ACTION",
        "Stock categories"], "How": [
        rep.get("generated_at"), " + ".join(rep.get("segments") or []), rep.get("store_count"),
        "MAX(MBQ − stock, 0) per store × MAJ_CAT (MJ grid, ARS_GRID_MJ) — what still has to be sent",
        "MAX(stock − MBQ, 0) per store × MAJ_CAT; MBQ 0 (no display set) = all of its stock",
        "MIN(stock, MBQ)", "stock ÷ MBQ × 100",
        "stock in the SLOC categories that have a stop step: pending allocation, DO / STO, PRD at RDC, PTL",
        "MIN(excess, stock in pipeline) — the most that stopping can take back; UPC Excess Control works out "
        "which gen arts (whole gen art × colour, grid checks)",
        "excess − can stop: already in transit, at the hub or at the store",
        f"{ACT_SEND} (short) · {ACT_STOP} (excess with pipeline stock) · {ACT_LEFT} (excess, none in pipeline) · {ACT_OK}",
        "Data Validation › Store Sloc Validation; stock = the sum of the grid's SLOC columns"]})
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        frame(rows).to_excel(w, index=False, sheet_name="Store x MAJ_CAT")
        frame(short).to_excel(w, index=False, sheet_name="Short - send")
        frame(excess).to_excel(w, index=False, sheet_name="Excess - stop")
        frame(rep.get("stores") or [], st_cols).to_excel(w, index=False, sheet_name="By store")
        frame(sorted(by_mj.values(), key=lambda m: -(m["short_q"] + m["excess_q"])), mj_cols).to_excel(
            w, index=False, sheet_name="By MAJ_CAT")
        about.to_excel(w, index=False, sheet_name="About")
        for ws in w.book.worksheets:
            ws.freeze_panes = "B2"
            for col in ws.columns:
                width = max((len(str(c.value)) for c in col[:200] if c.value is not None), default=6)
                ws.column_dimensions[col[0].column_letter].width = min(max(width + 2, 8), 48)
    return buf.getvalue()


def _derive(row: dict) -> dict:
    """Compute delay / balance-days / delayed flag for one joined row."""
    fp = row.get("first_proposed_dt")
    lp = row.get("latest_proposed_dt")
    ao = row.get("actual_open_dt")
    # effective status: explicit status wins; else OPENED if an actual-open date
    # exists; else ACTIVE.
    status = (row.get("status") or "").strip().upper()
    if status not in VALID_STATUS:
        status = "OPENED" if ao else "ACTIVE"
    today = date.today()
    total_delay = (lp - fp).days if (fp and lp) else None
    if status in ("OPENED", "CANCELLED"):
        bal_days = 0 if status == "OPENED" else None
        delayed = False
    elif lp:
        bal_days = (lp - today).days
        # HOLD stores are paused — not counted as delayed
        delayed = bal_days < 0 and status == "ACTIVE"
    else:
        bal_days, delayed = None, False
    mbq = _num(row.get("mbq_100"))
    stk = _num(row.get("total_stock"))
    fr = _num(row.get("fill_rate"))
    if fr is None and mbq and stk is not None:
        fr = round(stk / mbq, 4) if mbq else None
    bu = _num(row.get("stock_bu"))
    fr_bu = round(bu / mbq * 100, 2) if (mbq and bu is not None) else None
    return {
        "short_q": _num(row.get("short_q")),
        "excess_q": _num(row.get("excess_q")),
        "stock_bu": bu,
        "fr_bu_pct": fr_bu,                     # fill rate counting only stock up to MBQ per MJ
        "short_mj": row.get("short_mj"),
        "excess_mj": row.get("excess_mj"),
        "status": status,
        "total_delay_days": total_delay,
        "bal_days": bal_days,
        "delayed": delayed,
        "mbq_100": mbq,
        "mbq_110": round(mbq * 1.10, 3) if mbq is not None else None,
        "total_stock": stk,
        "fill_rate": fr,
        "fill_rate_pct": round(fr * 100, 2) if fr is not None else None,
    }


def list_stores(segments=DEFAULT_SEG) -> List[Dict[str, Any]]:
    ensure_tables()

    def run(c, sloc_cols):
        # the SLOC columns are read on this connection just before (_with_grid_cols) and
        # used once here, so a grid build that dropped a SLOC column never reaches the SQL
        sloc_sel = "".join(f", g.[sloc_{i}]" for i in range(len(sloc_cols)))
        sql = _grid_agg_cte(segments, sloc_cols) + f"""
        SELECT h.*,
               m.ST_NM AS site_name, m.RDC AS rdc, m.HUB AS hub,
               m.ST_STATUS AS st_status, m.OP_DT AS master_op_dt,
               m.MANUAL_ST_PRIORITY AS master_priority,
               g.mbq_100, g.disp_q, g.total_stock,
               x.short_q, x.excess_q, x.stock_bu, x.short_mj, x.excess_mj,
               CAST(NULL AS DATE) AS metric_dt{sloc_sel},
               (SELECT TOP 1 d.prev_proposed_dt FROM {DHIST} d
                WHERE d.st_cd = h.st_cd AND d.changed = 1
                ORDER BY d.changed_at DESC, d.id DESC) AS prev_proposed_dt
        FROM {HEAD} h
        LEFT JOIN {MASTER} m ON m.ST_CD = h.st_cd
        LEFT JOIN grid_agg g ON g.ST_CD = h.st_cd
        LEFT JOIN mj_gap x ON x.ST_CD = h.st_cd
        ORDER BY h.updated_at DESC"""
        rows = c.execute(text(sql)).mappings().all()
        # lightweight date history per store — lets the UI draw the per-store
        # date-change chart on hover without a second round-trip.
        dh = c.execute(text(f"""SELECT st_cd, proposed_opening_dt, share_dt, changed_at
                    FROM {DHIST} ORDER BY st_cd, changed_at, id""")).fetchall()
        return sloc_cols, rows, dh

    sloc_cols, rows, dh = _with_grid_cols(run)
    out = []
    hist: Dict[str, list] = {}
    for st, pod, sh, cat in dh:
        hist.setdefault(st, []).append({
            "proposed_opening_dt": _iso(pod), "share_dt": _iso(sh),
            "changed_at": cat.isoformat() if cat else None})
    for r in rows:
        r = dict(r)
        d = _derive(r)
        sloc = {col: _num(r.get(f"sloc_{i}")) for i, col in enumerate(sloc_cols)}
        out.append({
            "st_cd": r["st_cd"],
            "site_name": r.get("site_name"),
            "rdc": r.get("rdc"), "hub": r.get("hub"),
            "st_status": r.get("st_status"),
            # master (MANUAL_ST_PRIORITY) is the source of truth; tracker mirror is
            # only a fallback for a store not present in the master.
            "status_priority": (r.get("master_priority") if r.get("master_priority") is not None
                                else r.get("status_priority")),
            "first_proposed_dt": _iso(r.get("first_proposed_dt")),
            "latest_proposed_dt": _iso(r.get("latest_proposed_dt")),
            "prev_proposed_dt": _iso(r.get("prev_proposed_dt")),   # date before the latest change
            "first_share_dt": _iso(r.get("first_share_dt")),
            "latest_share_dt": _iso(r.get("latest_share_dt")),
            "date_given_count": r.get("date_given_count"),
            "date_change_count": r.get("date_change_count"),
            "layout_generated": bool(r.get("layout_generated")),
            "layout_rec_dt": _iso(r.get("layout_rec_dt")),
            "display_generated": bool(r.get("display_generated")),
            "first_disp_dt": _iso(r.get("first_disp_dt")),
            "actual_open_dt": _iso(r.get("actual_open_dt")),
            "last_remarks": r.get("last_remarks"),
            "remarks_change_count": r.get("remarks_change_count"),
            "disp_q": _num(r.get("disp_q")),
            "metric_dt": _iso(r.get("metric_dt")),
            "sloc": sloc,
            "date_history": hist.get(r["st_cd"], []),
            **d,
        })
    return out


def get_store(st_cd: str) -> Dict[str, Any]:
    st_cd = st_cd.strip().upper()
    stores = [s for s in list_stores() if s["st_cd"] == st_cd]
    if not stores:
        raise KeyError(st_cd)
    head = stores[0]
    head.update(get_history(st_cd))
    return head


def get_history(st_cd: str) -> Dict[str, Any]:
    """Date / remark / status history for one store — no grid join, so it is
    cheap enough for the History hover preview."""
    st_cd = st_cd.strip().upper()
    head: Dict[str, Any] = {}
    with data_engine.connect() as c:
        dh = c.execute(text(f"""SELECT proposed_opening_dt, share_dt, changed,
                    prev_proposed_dt, source, note, changed_by, changed_at
                    FROM {DHIST} WHERE st_cd=:s ORDER BY changed_at"""),
                    {"s": st_cd}).mappings().all()
        rh = c.execute(text(f"""SELECT remarks, prev_remarks, source, changed_by, changed_at
                    FROM {RHIST} WHERE st_cd=:s ORDER BY changed_at"""),
                    {"s": st_cd}).mappings().all()
        sh_rows = c.execute(text(f"""SELECT status, prev_status, source, changed_by, changed_at
                    FROM {SHIST} WHERE st_cd=:s ORDER BY changed_at"""),
                    {"s": st_cd}).mappings().all()
    head["date_history"] = [{
        "proposed_opening_dt": _iso(x["proposed_opening_dt"]),
        "share_dt": _iso(x["share_dt"]),
        "changed": bool(x["changed"]),
        "prev_proposed_dt": _iso(x["prev_proposed_dt"]),
        "source": x["source"], "note": x["note"], "changed_by": x["changed_by"],
        "changed_at": x["changed_at"].isoformat() if x["changed_at"] else None,
    } for x in dh]
    head["remark_history"] = [{
        "remarks": x["remarks"], "prev_remarks": x["prev_remarks"],
        "source": x["source"], "changed_by": x["changed_by"],
        "changed_at": x["changed_at"].isoformat() if x["changed_at"] else None,
    } for x in rh]
    head["status_history"] = [{
        "status": x["status"], "prev_status": x["prev_status"],
        "source": x["source"], "changed_by": x["changed_by"],
        "changed_at": x["changed_at"].isoformat() if x["changed_at"] else None,
    } for x in sh_rows]
    return head


# ══════════════════════════════════════════════════════════════════════════════
# Charts + export
# ══════════════════════════════════════════════════════════════════════════════
def charts(segments=DEFAULT_SEG) -> Dict[str, Any]:
    stores = list_stores(segments)

    # 1) date changes over time — each date carries the stores that changed then
    with data_engine.connect() as c:
        rows = c.execute(text(f"""
            SELECT CAST(COALESCE(share_dt, CAST(changed_at AS DATE)) AS DATE) AS d, st_cd
            FROM {DHIST} WHERE changed=1
            ORDER BY d""")).all()
    from collections import OrderedDict
    bydate: "OrderedDict[str, list]" = OrderedDict()
    for d, st in rows:
        bydate.setdefault(_iso(d), []).append(st)
    date_changes = [{"date": k, "changes": len(v), "stores": sorted(set(v))} for k, v in bydate.items()]

    # 2) on-track vs delayed buckets (balance days)
    buckets = {"delayed": 0, "0-7": 0, "8-30": 0, "30+": 0, "opened": 0, "no_date": 0}
    for s in stores:
        if s["actual_open_dt"]:
            buckets["opened"] += 1
        elif s["bal_days"] is None:
            buckets["no_date"] += 1
        elif s["bal_days"] < 0:
            buckets["delayed"] += 1
        elif s["bal_days"] <= 7:
            buckets["0-7"] += 1
        elif s["bal_days"] <= 30:
            buckets["8-30"] += 1
        else:
            buckets["30+"] += 1
    bal_buckets = [{"bucket": k, "count": v} for k, v in buckets.items()]

    # 3) first-given vs latest-budgeted per store (slippage)
    slippage = sorted(
        [{"st_cd": s["st_cd"], "site_name": s["site_name"],
          "first_proposed_dt": s["first_proposed_dt"],
          "latest_proposed_dt": s["latest_proposed_dt"],
          "total_delay_days": s["total_delay_days"]}
         for s in stores if s["total_delay_days"] is not None],
        key=lambda x: (x["total_delay_days"] or 0), reverse=True)[:25]

    # 4) given-days-count distribution
    dist: Dict[int, int] = {}
    for s in stores:
        k = s["date_given_count"] or 0
        dist[k] = dist.get(k, 0) + 1
    given_dist = [{"given_count": k, "stores": dist[k]} for k in sorted(dist)]

    # 5) status distribution
    sc: Dict[str, int] = {}
    for s in stores:
        st = s.get("status") or "ACTIVE"
        sc[st] = sc.get(st, 0) + 1
    status_dist = [{"status": k, "count": sc[k]} for k in ("ACTIVE", "OPENED", "HOLD", "CANCELLED") if k in sc]

    # 6) stores by opening month (from latest budgeted date)
    mc: Dict[str, int] = {}
    for s in stores:
        mk = (s["latest_proposed_dt"] or "")[:7]     # YYYY-MM
        if mk:
            mc[mk] = mc.get(mk, 0) + 1
    month_dist = [{"month": k, "count": mc[k]} for k in sorted(mc)]

    return {
        "total_stores": len(stores),
        "delayed_stores": buckets["delayed"],
        "opened_stores": buckets["opened"],
        "date_changes": date_changes,
        "bal_buckets": bal_buckets,
        "slippage": slippage,
        "given_dist": given_dist,
        "status_dist": status_dist,
        "month_dist": month_dist,
    }


def template_bytes() -> bytes:
    """Blank upload template: the three mandatory headers + a sample row + an
    instructions sheet. All columns are mandatory. Dates as YYYY-MM-DD or
    DD-MM-YYYY. Remarks are NOT uploaded — they are added in the UI after review."""
    cols = ["ST_CD", "PROPOSED_OPENING_DATE", "SHARE_DATE"]
    # Illustrative placeholder codes (not real stores) — replace with your rows.
    sample = pd.DataFrame([
        {"ST_CD": "ZZ01", "PROPOSED_OPENING_DATE": "2026-07-22", "SHARE_DATE": "2026-07-20"},
        {"ST_CD": "ZZ02", "PROPOSED_OPENING_DATE": "2026-08-01", "SHARE_DATE": "2026-07-21"},
    ], columns=cols)

    notes = pd.DataFrame([
        ["ST_CD", "Yes", "Store code. Must exist in the store master; identity (name/RDC/hub) is filled automatically."],
        ["PROPOSED_OPENING_DATE", "Optional", "Currently budgeted opening date. New value → recorded as a change & the store is set ACTIVE. LEAVE BLANK to signal no date given this share → the store is auto-set to CANCELLED."],
        ["SHARE_DATE", "Yes", "Date this row was shared/given. Mandatory on every row."],
        ["", "", ""],
        ["Required per row", "", "ST_CD + SHARE_DATE. PROPOSED_OPENING_DATE may be blank (= cancel this store)."],
        ["Auto status", "", "Each upload = the full current schedule. Date given → ACTIVE (reactivates a cancelled/held store); blank date → CANCELLED; any ACTIVE store NOT in this upload → auto-CANCELLED (opened stores are kept)."],
        ["Date format", "", "YYYY-MM-DD (e.g. 2026-07-22) or DD-MM-YYYY (e.g. 22-07-2026)."],
        ["Header aliases", "", "PROPOSED_OPENING_DATE = OP_DATE / BGT_OP_DT; SHARE_DATE = DATE_OF_SHARING. Case/spaces ignored."],
        ["Remarks", "", "NOT uploaded here — add remarks per store in the UI after review."],
        ["Metrics", "", "MBQ, stock, SLOC-wise and fill-rate are NOT uploaded — they are pulled live from the grid."],
    ], columns=["Column", "Required", "Description"])

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        sample.to_excel(w, index=False, sheet_name="Upload")
        notes.to_excel(w, index=False, sheet_name="Instructions")
        # widen columns for readability
        for sh, widths in (("Upload", [12, 24, 16]), ("Instructions", [26, 12, 90])):
            ws = w.sheets[sh]
            for i, width in enumerate(widths):
                ws.column_dimensions[chr(65 + i)].width = width
    return buf.getvalue()


def export_bytes(segments=DEFAULT_SEG) -> bytes:
    stores = list_stores(segments)
    flat = []
    for s in stores:
        row = {k: v for k, v in s.items() if k not in ("sloc",)}
        for key, val in (s.get("sloc") or {}).items():
            row[f"SLOC_{key}"] = val
        flat.append(row)
    df = pd.DataFrame(flat)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, index=False, sheet_name="UPC Store Tracking")
    return buf.getvalue()
