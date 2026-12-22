"""
Back-dated runs from the Get Data archive (<TABLE>__ARCH) — SUPER_ADMIN only.

MSA Stock Calculation and Grid Builder read live tables that Get Data replaces every
day (ET_MSA_STK, ET_STORE_STOCK). When the job has Keep archive on, a dated copy of
each load is kept in <TABLE>__ARCH, one copy per _GD_SNAP_DATE (the IST run day; the
stock DATE inside is the day before). A super admin can run MSA or Grid Builder on
such a copy: the run reads that copy instead of the live table. Everything else the
run reads stays live (pending, holds, masters, sales …) — the screen says which.

The choice is per run and never saved, so a scheduled / listing / normal run always
reads live. Results land where a normal run's land (a new MSA sequence; the grid's
output table), so the back-dated results are what Listing reads until the next run.

User, 2026-12-11: "in msa stock calculation and stock builder need option for pick
other data from arch tables as required. in case i need to run msa stock and grid
builder back data than can change and run. only super admin can run this."
"""
from __future__ import annotations

import re
import threading
import time
from datetime import date
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from loguru import logger
from sqlalchemy import text

from app.core.ist_time import ist_iso
from app.services.get_data_archive import (
    ARCHIVED_AT_COL, SNAP_COL, archive_table, columns as table_columns, q, ref,
)

SUPER_ADMIN = "SUPER_ADMIN"

# Per module: the live tables it reads that can come from an archive copy …
MSA_SOURCES = ("ET_MSA_STK",)
GRID_SOURCES = ("ET_STORE_STOCK",)
# … and what it still reads live in a back-dated run (shown on screen).
MSA_LIVE_INPUTS = (
    "ARS_PEND_ALC — open pending",
    "ARS_NL_TBL_HOLD_TRACKING — open holds",
    "VW_MASTER_PRODUCT — product master",
    "SLOC settings",
)
GRID_LIVE_INPUTS = (
    "ARS_PEND_ALC — open pending",
    "ARS_MSA_TOTAL — latest MSA sequence (run the back-dated MSA first)",
    "Sales and calc tables (ARS_CALC_ST_MAJ_CAT / _ART)",
    "Store / product / CONT masters, SLOC settings",
)

MSA_VIEW = "VW_ET_MSA_STK_WITH_MASTER"
COPIES_CACHE_SEC = 600          # the copy list of a 35 M-row-a-day archive takes ~9 s

_cache: Dict[str, tuple] = {}
_cache_lock = threading.Lock()


# ── who may ──────────────────────────────────────────────────────────────────
def is_super_admin(user: Any) -> bool:
    return SUPER_ADMIN in set(getattr(user, "role_codes", None) or [])


def require_super_admin(user: Any, what: str = "A back-dated run") -> None:
    if not is_super_admin(user):
        raise HTTPException(status_code=403,
                            detail=f"{what} (archive data) is for Super Admin only.")


# ── the archive date ─────────────────────────────────────────────────────────
def snap(value: Any) -> Optional[str]:
    """'' / None / 'LIVE' → None (live tables). Else a strict yyyy-mm-dd string."""
    s = "" if value is None else str(value).strip()
    if s == "" or s.upper() == "LIVE":
        return None
    try:
        if len(s) != 10:
            raise ValueError(s)
        return date.fromisoformat(s).isoformat()
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Archive date must be yyyy-mm-dd, got '{value}'.")


def day_text(d: Optional[str]) -> str:
    """'2026-12-05' → '05-Dec-2026' (how dates are said on screen)."""
    if not d:
        return ""
    try:
        return date.fromisoformat(str(d)[:10]).strftime("%d-%b-%Y")
    except ValueError:
        return str(d)


def label(sources: Dict[str, str]) -> str:
    """{'ET_MSA_STK': '2026-12-05'} → 'ET_MSA_STK from archive copy 05-Dec-2026'."""
    return "; ".join(f"{t} from archive copy {day_text(d)}" for t, d in sources.items())


# ── the copies ───────────────────────────────────────────────────────────────
def copies(conn, base: str, refresh: bool = False) -> List[Dict[str, Any]]:
    """One line per archive copy of a live table, newest first:
    snap_date, rows, data_from / data_to (the stock DATE inside), archived_at (IST)."""
    key = base.upper()
    now = time.time()
    if not refresh:
        with _cache_lock:
            hit = _cache.get(key)
        if hit and now - hit[0] < COPIES_CACHE_SEC:
            return hit[1]
    arch = archive_table(base)
    cols = {c["name"].upper() for c in table_columns(conn, arch)}
    if not cols:
        items: List[Dict[str, Any]] = []
    else:
        d = "TRY_CAST([DATE] AS DATE)" if "DATE" in cols else "CAST(NULL AS DATE)"
        rows = conn.execute(text(f"""
            SELECT {q(SNAP_COL)} AS snap_date, COUNT_BIG(*) AS n,
                   MIN({d}) AS data_from, MAX({d}) AS data_to,
                   MAX({q(ARCHIVED_AT_COL)}) AS archived_at
            FROM {ref(arch)} WITH (NOLOCK)
            GROUP BY {q(SNAP_COL)} ORDER BY {q(SNAP_COL)} DESC
        """)).fetchall()
        items = [{
            "snap_date": r[0].isoformat() if hasattr(r[0], "isoformat") else str(r[0]),
            "rows": int(r[1] or 0),
            "data_from": r[2].isoformat() if r[2] else None,
            "data_to": r[3].isoformat() if r[3] else None,
            "archived_at": ist_iso(r[4]) if r[4] else None,
        } for r in rows]
    with _cache_lock:
        _cache[key] = (now, items)
    return items


def sources_info(conn, bases, live_inputs, refresh: bool = False) -> Dict[str, Any]:
    """What a module's Data source picker shows."""
    out = []
    for b in bases:
        arch = archive_table(b)
        out.append({"table": b, "archive": arch, "copies": copies(conn, b, refresh)})
    return {"sources": out, "live_inputs": list(live_inputs)}


def check_copy(conn, base: str, snap_date: str) -> Dict[str, Any]:
    """The copy must exist and have rows — else 400 with what to do."""
    arch = archive_table(base)
    cols = {c["name"].upper() for c in table_columns(conn, arch)}
    if not cols:
        raise HTTPException(status_code=400, detail=(
            f"{base} has no archive ({arch}). Turn on Keep archive for its job in "
            f"Get Data › Sync Jobs; copies start with the next load."))
    d = "TRY_CAST([DATE] AS DATE)" if "DATE" in cols else "CAST(NULL AS DATE)"
    r = conn.execute(text(f"""
        SELECT COUNT_BIG(*), MIN({d}), MAX({d}) FROM {ref(arch)} WITH (NOLOCK)
        WHERE {q(SNAP_COL)} = '{snap_date}'
    """)).fetchone()
    n = int(r[0] or 0) if r else 0
    if not n:
        raise HTTPException(status_code=400, detail=(
            f"No archive copy of {base} for {day_text(snap_date)} in {arch} "
            f"(copies are kept for the job's archive days only)."))
    return {"table": base, "snap_date": snap_date, "rows": n,
            "data_from": r[1].isoformat() if r[1] else None,
            "data_to": r[2].isoformat() if r[2] else None}


def select_sql(conn, base: str, snap_date: str) -> str:
    """A derived table that stands in for dbo.<base>: the live table's columns, read
    from the archive copy of that date. The date is a literal (validated by snap()):
    a parameter would not survive the SELECT … INTO #temp the callers use."""
    d = date.fromisoformat(snap_date).isoformat()
    arch = archive_table(base)
    arch_cols = {c["name"].upper() for c in table_columns(conn, arch)}
    if not arch_cols:
        raise HTTPException(status_code=400, detail=f"{base} has no archive ({arch}).")
    live = [c["name"] for c in table_columns(conn, base)]
    cols = [c for c in live if c.upper() in arch_cols]
    if not cols:
        raise HTTPException(status_code=500, detail=f"{arch} has none of {base}'s columns.")
    return (f"(SELECT {', '.join(q(c) for c in cols)} FROM {ref(arch)} WITH (NOLOCK) "
            f"WHERE {q(SNAP_COL)} = '{d}')")


# ── MSA: the view over the archive copy ──────────────────────────────────────
_COMMENTS = re.compile(r"/\*.*?\*/|--[^\n]*", re.S)
_VIEW_HEAD = re.compile(
    r"^\s*CREATE\s+(?:OR\s+ALTER\s+)?VIEW\s+[^\s(]+(?:\s*\([^)]*\))?\s+AS\s+", re.I | re.S)


def swap_table(sql: str, base: str, replacement: str) -> str:
    """Put `replacement` where `sql` names the table `base` ([dbo].[x], dbo.x or x) —
    exactly once, else ValueError. VW_<base>_… and <base>__ARCH are not the table."""
    pat = re.compile(
        r"(?<![\w\[.])(?:\[?dbo\]?\s*\.\s*)?\[?" + re.escape(base) + r"\]?(?![\w\]])", re.I)
    out, n = pat.subn(lambda _m: replacement, sql)
    if n != 1:
        raise ValueError(f"expected the view to read {base} once, found {n} times")
    return out


def view_over_copy(view_def: str, base: str, snap_sql: str, alias: str) -> str:
    """CREATE VIEW text → '(<its SELECT with base swapped for the copy>) AS alias'."""
    body = _COMMENTS.sub(" ", view_def or "")
    m = _VIEW_HEAD.match(body)
    if not m:
        raise ValueError("could not read the view's SELECT")
    select = body[m.end():].strip().rstrip(";").strip()
    return f"({swap_table(select, base, snap_sql)}) AS {alias}"


def msa_source_sql(conn, snap_date: str) -> str:
    """The FROM of MSA for an archive copy: VW_ET_MSA_STK_WITH_MASTER as it is today,
    with ET_MSA_STK read from ET_MSA_STK__ARCH of that date (same columns, same join
    to the product master), so the back-dated run follows any later view change."""
    view_def = conn.execute(text("SELECT OBJECT_DEFINITION(OBJECT_ID(:v))"),
                            {"v": f"dbo.{MSA_VIEW}"}).scalar()
    try:
        return view_over_copy(view_def, "ET_MSA_STK", select_sql(conn, "ET_MSA_STK", snap_date),
                              "MSA_SRC")
    except ValueError as e:
        raise HTTPException(status_code=500, detail=(
            f"Back-dated MSA can't be built: {MSA_VIEW} — {e}. The view must read "
            f"ET_MSA_STK once."))


# ── audit ────────────────────────────────────────────────────────────────────
def audit(user: Any, module: str, sources: Dict[str, str], note: str = "", rows: int = 1) -> None:
    """audit_log row for a back-dated run (best effort — never blocks the run)."""
    try:
        from app.audit.service import AuditService
        from app.database.session import SessionLocal
        db = SessionLocal()
        try:
            AuditService(db).log(
                table_name=module, action_type="BACK_DATED_RUN",
                changed_by=getattr(user, "username", None) or "unknown",
                new_data={"sources": sources}, row_count=rows, source="UI",
                notes=(f"{module} back-dated run: {label(sources)}. {note}")[:1000])
        finally:
            db.close()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[arch-source] audit_log for {module} back-dated run failed: {e}")
