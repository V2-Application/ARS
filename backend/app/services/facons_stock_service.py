"""
FA & CONS stock service — SLOC on/off on the two LISTING SLOC tables + a dedicated
FA/CONS store-stock + MSA/DC calculation, persisted to SQL.

Model (kept deliberately simple):
  • ARS_STORE_SLOC_SETTINGS  = STORE bucket  → stock from ET_STORE_STOCK
  • ARS_MSA_SLOC_SETTINGS    = MSA/DC bucket → stock from ET_MSA_STK (enriched view)
The *table* decides the bucket. Per stream a SLOC is simply ACTIVE or not
(fa_active / co_active); if active, its stock (from that table's fact) is summed
into the bucket. Only DIV ∈ {FA, CO} counts. Listing's own columns
(status/kpi/sloc_type/is_active) are read-only here and never written by FA/CONS.

Results: ARS_FACONS_STOCK (store) / ARS_FACONS_MSA (dc) / ARS_FACONS_STOCK_SEQUENCE.

A calculation replaces the stream's rows (only the latest run per stream is held); its
sequence row is marked `in_use` and readers filter on it (`in_use_filter`). Allocation
uses `stock_check` to warn when that run's stock is old or its pool is empty (FC-03).
`stock_freshness` says when the stock in use is older than day-1 and whether a new
Calculate would change anything (the page notice, the Allocation stock cards, the bell).
FA & CONS settings live in ARS_FACONS_SETTING; calc + setting changes are logged in
ARS_FACONS_STOCK_RUN_LOG.
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.database.session import data_engine

STORE_SETTINGS = "ARS_STORE_SLOC_SETTINGS"
MSA_SETTINGS = "ARS_MSA_SLOC_SETTINGS"
LEGACY_SLOC_TBL = "ARS_FACONS_SLOC_SETTINGS"
MPROD = "VW_MASTER_PRODUCT"
MASTER = "Master_ALC_INPUT_ST_MASTER"
STOCK_TBL = "ARS_FACONS_STOCK"
MSA_TBL = "ARS_FACONS_MSA"
SEQ_TBL = "ARS_FACONS_STOCK_SEQUENCE"
RUN_LOG = "ARS_FACONS_STOCK_RUN_LOG"
SETTING_TBL = "ARS_FACONS_SETTING"
SLOC_QTY_CACHE = "ARS_FACONS_SLOC_STOCK_CACHE"
# The SLOC-qty probe (per-SLOC live stock for the settings page) is heavy (~6s: a
# cast master-join GROUP BY on ET_STORE_STOCK). It changes at most daily, so cache it
# and serve instantly within this TTL; the manual "Sync from stock" button forces a rebuild.
SLOC_QTY_TTL_MIN = 15

# Each SLOC settings table = one bucket, mapped to its own stock fact.
SLOC_SOURCES = [
    {"key": "STORE", "label": "Store", "settings": STORE_SETTINGS,
     "stock": "ET_STORE_STOCK", "discover": "ET_STORE_STOCK", "qty": "PARTICULARS_VALUE",
     "master_join": True, "loc": "s.WERKS", "target": STOCK_TBL, "loc_col": "st_cd",
     "ttl_col": "store_stk_ttl", "status_expr": "status", "status_kind": "str"},
    {"key": "MSA", "label": "MSA / DC", "settings": MSA_SETTINGS,
     "stock": "VW_ET_MSA_STK_WITH_MASTER", "discover": "ET_MSA_STK", "qty": "STK_Q",
     "master_join": False, "loc": "s.ST_CD", "target": MSA_TBL, "loc_col": "rdc",
     "ttl_col": "dc_stk_ttl", "status_expr": "is_active", "status_kind": "bit"},
]
_SRC_BY_KEY = {s["key"]: s for s in SLOC_SOURCES}

# REF_ART values in VW_MASTER_PRODUCT that mean "no reference article" — for these the
# module auto-generates a per-article key so distinct products never club together.
REF_MISSING = ("", "0", "NA", "N/A")
_REF_MISS_IN = ",".join(f"'{t}'" for t in REF_MISSING)


def _eff_ref_sql(ref_col: str, gen_col: str) -> str:
    """SQL for the EFFECTIVE ref_art: the real REF_ART, or 'G~'+gen_art when REF_ART is
    null/blank/0/NA (auto-generated so standalone items stay on their own line)."""
    return (f"CASE WHEN {ref_col} IS NULL "
            f"OR LTRIM(RTRIM(CAST({ref_col} AS NVARCHAR(50)))) IN ({_REF_MISS_IN}) "
            f"OR TRY_CAST({ref_col} AS FLOAT)=0 "
            f"THEN 'G~'+CAST({gen_col} AS NVARCHAR(30)) "
            f"ELSE CAST({ref_col} AS NVARCHAR(60)) END")


def _is_auto_sql(ref_col: str) -> str:
    return (f"CASE WHEN {ref_col} IS NULL "
            f"OR LTRIM(RTRIM(CAST({ref_col} AS NVARCHAR(50)))) IN ({_REF_MISS_IN}) "
            f"OR TRY_CAST({ref_col} AS FLOAT)=0 THEN 1 ELSE 0 END")

VALID_STREAM = ("FA", "CONS")
# Each stream maps STRICTLY to its own product division: FA→DIV 'FA', CONS→DIV 'CO'
# (matches how MBQ auto-segregates). A stream never captures the other's division —
# otherwise "Calculate ALL" would store each row under BOTH streams (duplicate rows).
STREAM_DIV = {"FA": ("FA",), "CONS": ("CO",)}


def _clean_divs(divs, stream: str) -> tuple:
    own = STREAM_DIV[_norm_stream(stream)]
    # requested divs are intersected with the stream's own division (invalid ones dropped)
    ds = tuple(d for d in (str(x).strip().upper() for x in (divs or ()) if str(x).strip()) if d in own)
    return ds or own


def _norm_stream(stream: str) -> str:
    s = (stream or "").strip().upper()
    if s not in VALID_STREAM:
        raise ValueError(f"stream must be one of {VALID_STREAM}, got {stream!r}")
    return s


def _active_col(stream: str) -> str:
    return "fa_active" if _norm_stream(stream) == "FA" else "co_active"


def _in_clause(vals: List[str], prefix: str, params: Dict[str, Any]) -> str:
    keys = []
    for i, v in enumerate(vals):
        k = f"{prefix}{i}"
        params[k] = v
        keys.append(f":{k}")
    return ", ".join(keys)


# ══════════════════════════════════════════════════════════════════════════════
# Provisioning — result tables + additive fa_active/co_active on both listing tables
# ══════════════════════════════════════════════════════════════════════════════
def ensure_tables() -> None:
    result_ddl = [
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{SEQ_TBL}')
        CREATE TABLE {SEQ_TBL} (
            sequence_id INT IDENTITY(1,1) PRIMARY KEY, stream NVARCHAR(10) NOT NULL, calc_date DATE NULL,
            slocs_store NVARCHAR(MAX) NULL, slocs_msa NVARCHAR(MAX) NULL,
            store_rows INT NOT NULL DEFAULT 0, msa_rows INT NOT NULL DEFAULT 0,
            status NVARCHAR(20) NOT NULL DEFAULT 'COMPLETED',
            created_by NVARCHAR(100) NULL, created_at DATETIME NOT NULL DEFAULT GETDATE());""",
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{STOCK_TBL}')
        CREATE TABLE {STOCK_TBL} (
            id INT IDENTITY(1,1) PRIMARY KEY, sequence_id INT NOT NULL, stream NVARCHAR(10) NOT NULL,
            st_cd NVARCHAR(20) NULL, maj_cat NVARCHAR(50) NULL, ref_art NVARCHAR(30) NULL,
            clr NVARCHAR(20) NULL, store_stk_ttl FLOAT NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT GETDATE());""",
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{MSA_TBL}')
        CREATE TABLE {MSA_TBL} (
            id INT IDENTITY(1,1) PRIMARY KEY, sequence_id INT NOT NULL, stream NVARCHAR(10) NOT NULL,
            rdc NVARCHAR(20) NULL, maj_cat NVARCHAR(50) NULL, ref_art NVARCHAR(30) NULL,
            clr NVARCHAR(20) NULL, dc_stk_ttl FLOAT NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT GETDATE());""",
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{SLOC_QTY_CACHE}')
        CREATE TABLE {SLOC_QTY_CACHE} (
            stream NVARCHAR(10) NOT NULL, source NVARCHAR(10) NOT NULL, sloc NVARCHAR(50) NOT NULL,
            qty FLOAT NOT NULL DEFAULT 0, snap_date DATE NULL,
            refreshed_at DATETIME NOT NULL DEFAULT GETDATE(),
            CONSTRAINT PK_FACONS_SLOC_QTY_CACHE PRIMARY KEY (stream, source, sloc));""",
    ]
    with data_engine.begin() as c:
        for stmt in result_ddl:
            c.execute(text(stmt))
        c.execute(text(f"IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_FACONS_STOCK_seq') CREATE INDEX IX_FACONS_STOCK_seq ON {STOCK_TBL}(stream, sequence_id);"))
        c.execute(text(f"IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_FACONS_MSA_seq') CREATE INDEX IX_FACONS_MSA_seq ON {MSA_TBL}(stream, sequence_id);"))
        # snapshot dates of each source, recorded per run
        c.execute(text(f"IF COL_LENGTH('{SEQ_TBL}','store_date') IS NULL ALTER TABLE {SEQ_TBL} ADD store_date DATE NULL;"))
        c.execute(text(f"IF COL_LENGTH('{SEQ_TBL}','msa_date') IS NULL ALTER TABLE {SEQ_TBL} ADD msa_date DATE NULL;"))
        for t in (STOCK_TBL, MSA_TBL):
            c.execute(text(f"IF COL_LENGTH('{t}','ref_art_desc') IS NULL ALTER TABLE {t} ADD ref_art_desc NVARCHAR(200) NULL;"))
            c.execute(text(f"IF COL_LENGTH('{t}','sloc') IS NULL ALTER TABLE {t} ADD sloc NVARCHAR(50) NULL;"))
            c.execute(text(f"IF COL_LENGTH('{t}','sz') IS NULL ALTER TABLE {t} ADD sz NVARCHAR(20) NULL;"))
            c.execute(text(f"IF COL_LENGTH('{t}','seg') IS NULL ALTER TABLE {t} ADD seg NVARCHAR(20) NULL;"))
            c.execute(text(f"IF COL_LENGTH('{t}','div') IS NULL ALTER TABLE {t} ADD div NVARCHAR(20) NULL;"))
            c.execute(text(f"IF COL_LENGTH('{t}','sub_div') IS NULL ALTER TABLE {t} ADD sub_div NVARCHAR(50) NULL;"))
            # Phase 1 ref_art grain: keep the ACTUAL article (for drill-down) + its gen_art;
            # `ref_art` now holds the EFFECTIVE ref (REF_ART, or 'G~'+gen when REF_ART is NA/blank/0).
            c.execute(text(f"IF COL_LENGTH('{t}','article_number') IS NULL ALTER TABLE {t} ADD article_number NVARCHAR(30) NULL;"))
            c.execute(text(f"IF COL_LENGTH('{t}','gen_art') IS NULL ALTER TABLE {t} ADD gen_art NVARCHAR(30) NULL;"))
            c.execute(text(f"IF COL_LENGTH('{t}','ref_auto') IS NULL ALTER TABLE {t} ADD ref_auto BIT NOT NULL DEFAULT 0;"))
        for t in (STORE_SETTINGS, MSA_SETTINGS):
            # Note whether the active flags exist BEFORE we add them — the legacy
            # role→active migration below must run ONLY on first creation.
            newly = {}
            for ac in ("fa_active", "co_active"):
                newly[ac] = c.execute(text(f"SELECT COL_LENGTH('{t}','{ac}')")).scalar() is None
            for col, typ in (("fa_active", "BIT NOT NULL DEFAULT 0"), ("co_active", "BIT NOT NULL DEFAULT 0"),
                             ("facons_updated_by", "NVARCHAR(100) NULL"), ("facons_updated_at", "DATETIME NULL")):
                c.execute(text(f"IF COL_LENGTH('{t}','{col}') IS NULL ALTER TABLE {t} ADD {col} {typ};"))
            # Migrate the earlier role columns (fa_role/co_role) → active EXACTLY ONCE, on
            # the run that first creates the active flag. Running it on every ensure_tables()
            # would re-activate any SLOC the user later turned OFF, so a Save that deactivates
            # a role-having SLOC would silently revert on the next page load ("save doesn't
            # stick"). Gated on `newly` so it never undoes a user edit again.
            for rc, ac in (("fa_role", "fa_active"), ("co_role", "co_active")):
                if newly.get(ac):
                    c.execute(text(
                        f"IF COL_LENGTH('{t}','{rc}') IS NOT NULL "
                        f"UPDATE {t} SET {ac}=1 WHERE {ac}=0 AND {rc} IS NOT NULL;"))
        _migrate_legacy(c)
        _ensure_run_tables(c)


def _ensure_run_tables(c) -> None:
    """`in_use` on the sequence table (the run readers use), the calc / settings log and
    the FA & CONS settings table. The first time `in_use` is added the newest run per
    stream (the rows the tables hold) is marked in use."""
    newly = c.execute(text(f"SELECT COL_LENGTH('{SEQ_TBL}','in_use')")).scalar() is None
    c.execute(text(f"IF COL_LENGTH('{SEQ_TBL}','in_use') IS NULL ALTER TABLE {SEQ_TBL} ADD in_use BIT NOT NULL DEFAULT 0;"))
    c.execute(text(f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{RUN_LOG}')
        CREATE TABLE {RUN_LOG} (
            id INT IDENTITY(1,1) PRIMARY KEY, sequence_id INT NULL, stream NVARCHAR(10) NULL,
            action NVARCHAR(20) NOT NULL, detail NVARCHAR(400) NULL, reason NVARCHAR(400) NULL,
            changed_by NVARCHAR(100) NULL, changed_at DATETIME NOT NULL DEFAULT SYSDATETIME());"""))
    c.execute(text(f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{SETTING_TBL}')
        CREATE TABLE {SETTING_TBL} (
            k NVARCHAR(60) NOT NULL PRIMARY KEY, v NVARCHAR(400) NULL,
            updated_by NVARCHAR(100) NULL, updated_at DATETIME NOT NULL DEFAULT SYSDATETIME());"""))
    if newly:
        c.execute(text(f"UPDATE {SEQ_TBL} SET in_use=1 WHERE sequence_id IN "
                       f"(SELECT MAX(sequence_id) FROM {SEQ_TBL} WHERE status='COMPLETED' GROUP BY stream)"))


_ENSURED = False


def ensure_once() -> None:
    """ensure_tables() once per process — for the readers in other FA & CONS services
    (Allocation, Gap, MBQ) that filter on `in_use`."""
    global _ENSURED
    if not _ENSURED:
        ensure_tables()
        _ENSURED = True


def in_use_filter(col: str = "sequence_id") -> str:
    """SQL predicate: the row belongs to the run IN USE for its stream (one per stream)."""
    return f"{col} IN (SELECT sequence_id FROM {SEQ_TBL} WHERE in_use=1)"


def _log(conn, seq: Optional[int], stream: Optional[str], action: str, user: Optional[str],
         detail: Optional[str] = None, reason: Optional[str] = None) -> None:
    conn.execute(text(
        f"INSERT INTO {RUN_LOG} (sequence_id, stream, action, detail, reason, changed_by) "
        f"VALUES (:seq, :st, :a, :d, :r, :u)"),
        {"seq": seq, "st": stream, "a": action, "d": (detail or "")[:400] or None,
         "r": (reason or "")[:400] or None, "u": user})


def _migrate_legacy(conn) -> None:
    """Fold the old standalone ARS_FACONS_SLOC_SETTINGS active rows into the listing
    tables' active flags (scope STORE→store table, scope MSA→msa table), then drop it."""
    if not conn.execute(text("SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME=:t"),
                        {"t": LEGACY_SLOC_TBL}).first():
        return
    rows = conn.execute(text(
        f"SELECT stream, scope, sloc FROM {LEGACY_SLOC_TBL} WHERE is_active=1")).fetchall()
    for stream, scope, sloc in rows:
        try:
            ac = _active_col(stream)
        except ValueError:
            continue
        tbl = STORE_SETTINGS if str(scope).upper() == "STORE" else MSA_SETTINGS
        conn.execute(text(
            f"UPDATE {tbl} SET {ac}=1, facons_updated_by='migrate', facons_updated_at=GETDATE() WHERE sloc=:s"),
            {"s": str(sloc).strip()})
    conn.execute(text(f"DROP TABLE {LEGACY_SLOC_TBL}"))
    logger.info(f"[facons] migrated {len(rows)} legacy SLOC(s) to active flags; dropped {LEGACY_SLOC_TBL}")


# ══════════════════════════════════════════════════════════════════════════════
# SLOC on/off (fa_active / co_active on the listing tables)
# ══════════════════════════════════════════════════════════════════════════════
def list_sloc_settings(stream: str, scope: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every SLOC from both listing tables with its FA/CONS active flag for this
    stream + the (read-only) listing status/kpi. `scope` optionally limits to one
    source ('STORE' | 'MSA')."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    stream = _norm_stream(stream)
    ac = _active_col(stream)
    want = (scope or "").strip().upper() or None
    out: List[Dict[str, Any]] = []
    with data_engine.connect() as c:
        for src in SLOC_SOURCES:
            if want and src["key"] != want:
                continue
            rows = c.execute(text(
                f"SELECT sloc, kpi, {src['status_expr']} AS st, {ac} AS active, "
                f"facons_updated_by, facons_updated_at FROM {src['settings']} ORDER BY sloc")).mappings().all()
            for r in rows:
                listing = (("Active" if r["st"] else "Inactive") if src["status_kind"] == "bit"
                           else (r["st"] or "—"))
                out.append({
                    "source": src["key"], "settings_table": src["settings"], "sloc": r["sloc"],
                    "kpi": r["kpi"], "listing_status": listing, "active": bool(r["active"]),
                    "updated_by": r["facons_updated_by"],
                    "updated_at": r["facons_updated_at"].isoformat() if r["facons_updated_at"] else None,
                })
    return out


def bulk_update_sloc_settings(items: List[Dict[str, Any]], user: Optional[str] = None) -> int:
    """Set FA/CONS active on/off for SLOCs. Each item: {source, sloc, stream, active}."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    n = 0
    with data_engine.begin() as c:
        for it in items:
            src = _SRC_BY_KEY.get(str(it.get("source", "")).strip().upper())
            if not src:
                raise ValueError(f"source must be one of {list(_SRC_BY_KEY)}, got {it.get('source')!r}")
            ac = _active_col(it.get("stream"))
            sloc = (it.get("sloc") or "").strip()
            if not sloc:
                continue
            c.execute(text(
                f"UPDATE {src['settings']} SET {ac}=:a, facons_updated_by=:u, facons_updated_at=GETDATE() WHERE sloc=:s"),
                {"a": 1 if it.get("active") else 0, "u": user, "s": sloc})
            n += 1
    return n


def sync_slocs(stream: str, user: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    """Additively insert any SLOC present in each table's stock fact but not yet in
    the listing table (as Inactive) — so the FA/CONS page shows the full list."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    _norm_stream(stream)
    global _SYNC_AT
    # The result does not depend on the stream, and the Stock page asks on every open: read the SLOCs without
    # locks, write only the new ones, and at most once per SYNC_EVERY_S per process (2026-11-30 speed review).
    if not force and _SYNC_AT and time.monotonic() - _SYNC_AT < SYNC_EVERY_S:
        return {"stream": _norm_stream(stream), "added": 0, "recent": True}
    added = 0
    with data_engine.connect() as c:
        missing = []
        for src in SLOC_SOURCES:
            live = {str(r[0]).strip() for r in c.execute(text(
                f"SELECT DISTINCT SLOC FROM {src['discover']} WITH (NOLOCK) WHERE SLOC IS NOT NULL")).fetchall()
                if r[0] and str(r[0]).strip()}
            have = {str(r[0]).strip() for r in c.execute(text(f"SELECT sloc FROM {src['settings']} WITH (NOLOCK)")).fetchall()
                    if r[0] is not None}
            missing += [(src, sl) for sl in sorted(live - have)]
    if missing:
        with data_engine.begin() as c:
            for src, sl in missing:
                if src["status_kind"] == "bit":
                    stmt = (f"IF NOT EXISTS (SELECT 1 FROM {src['settings']} WHERE sloc=:s) "
                            f"INSERT INTO {src['settings']} (sloc, sloc_type, is_active) VALUES (:s,'FRESH',0)")
                else:
                    stmt = (f"IF NOT EXISTS (SELECT 1 FROM {src['settings']} WHERE sloc=:s) "
                            f"INSERT INTO {src['settings']} (sloc, status) VALUES (:s,'Inactive')")
                res = c.execute(text(stmt), {"s": sl})
                added += res.rowcount if res.rowcount and res.rowcount > 0 else 0
    _SYNC_AT = time.monotonic()
    return {"stream": _norm_stream(stream), "added": added}


_SYNC_AT = 0.0
SYNC_EVERY_S = 600          # a new SLOC in the stock shows within 10 minutes; the SLOC Settings Sync button forces it


def _read_qty_cache(conn, stream: str):
    """Return (totals, dates, refreshed_at, fresh) from the cache table, or (…, None, False)
    when empty. `fresh` = youngest cache row is within the TTL."""
    rows = conn.execute(text(
        f"SELECT source, sloc, qty, snap_date, refreshed_at, "
        f"       DATEDIFF(MINUTE, refreshed_at, GETDATE()) AS age_min "
        f"FROM {SLOC_QTY_CACHE} WHERE stream=:st"), {"st": stream}).mappings().all()
    if not rows:
        return {}, {}, None, False
    totals: Dict[str, Dict[str, float]] = {}
    dates: Dict[str, Any] = {}
    refreshed = None
    fresh = True
    for r in rows:
        totals.setdefault(r["source"], {})[str(r["sloc"])] = float(r["qty"] or 0)
        if r["snap_date"] is not None:
            dates[r["source"]] = r["snap_date"].isoformat()
        refreshed = r["refreshed_at"].isoformat() if r["refreshed_at"] else refreshed
        if (r["age_min"] or 0) > SLOC_QTY_TTL_MIN:
            fresh = False
    return totals, dates, refreshed, fresh


def _compute_qty(conn, stream: str, divlist, date: Optional[str]):
    """Live per-SLOC stock probe for both sources at their latest snapshot. Returns
    (totals{src:{sloc:qty}}, dates{src:date})."""
    totals: Dict[str, Dict[str, float]] = {}
    dates: Dict[str, Any] = {}
    for src in SLOC_SOURCES:
        d = date or _latest_date(conn, src["stock"])
        dates[src["key"]] = d
        p: Dict[str, Any] = {}
        din = _in_clause(list(divlist), "dv", p)
        dpred = ""
        if d:
            p["d"] = d
            dpred = " AND TRY_CAST(s.[DATE] AS DATE)=:d"
        qty = f"SUM(ISNULL(TRY_CAST(s.{src['qty']} AS FLOAT),0))"
        if src["master_join"]:
            sql = f"""
                SELECT s.SLOC AS sloc, {qty} AS q
                FROM {src['stock']} s
                INNER JOIN {MPROD} mp ON CAST(mp.ARTICLE_NUMBER AS NVARCHAR(50)) = CAST(s.MATNR AS NVARCHAR(50))
                WHERE s.SLOC IS NOT NULL AND UPPER(mp.DIV) IN ({din}){dpred}
                GROUP BY s.SLOC"""
        else:
            sql = f"""
                SELECT s.SLOC AS sloc, {qty} AS q
                FROM {src['stock']} s
                WHERE s.SLOC IS NOT NULL AND UPPER(s.DIV) IN ({din}){dpred}
                GROUP BY s.SLOC"""
        m: Dict[str, float] = {}
        for r in conn.execute(text(sql), p).fetchall():
            sl = str(r[0] or "").strip()
            if sl:
                # Clamp negative net stock to 0 — a SLOC whose issues exceed receipts has
                # no dispatchable stock (same max(…,0) rule MSA FNL_Q uses). Without this a
                # large negative SLOC (e.g. CONS MSA 0044) shrinks the denominator below a
                # single positive SLOC, producing nonsense shares like 201%.
                m[sl] = max(float(r[1] or 0), 0.0)
        totals[src["key"]] = m
    return totals, dates


def _discover_from_totals(conn, totals) -> int:
    """Fold SLOC discovery into the totals scan — any SLOC the probe surfaced but the
    listing table lacks is inserted as Inactive. Avoids a separate DISTINCT-scan sync."""
    added = 0
    for src in SLOC_SOURCES:
        for sl in totals.get(src["key"], {}):
            if src["status_kind"] == "bit":
                stmt = (f"IF NOT EXISTS (SELECT 1 FROM {src['settings']} WHERE sloc=:s) "
                        f"INSERT INTO {src['settings']} (sloc, sloc_type, is_active) VALUES (:s,'FRESH',0)")
            else:
                stmt = (f"IF NOT EXISTS (SELECT 1 FROM {src['settings']} WHERE sloc=:s) "
                        f"INSERT INTO {src['settings']} (sloc, status) VALUES (:s,'Inactive')")
            res = conn.execute(text(stmt), {"s": sl})
            added += res.rowcount if res.rowcount and res.rowcount > 0 else 0
    return added


def _write_qty_cache(conn, stream: str, totals, dates) -> None:
    conn.execute(text(f"DELETE FROM {SLOC_QTY_CACHE} WHERE stream=:st"), {"st": stream})
    for src_key, m in totals.items():
        d = dates.get(src_key)
        for sl, q in m.items():
            conn.execute(text(
                f"INSERT INTO {SLOC_QTY_CACHE} (stream, source, sloc, qty, snap_date) "
                f"VALUES (:st,:src,:sl,:q,:d)"),
                {"st": stream, "src": src_key, "sl": sl, "q": float(q or 0), "d": d})


def sloc_stock_totals(stream: str, date: Optional[str] = None,
                      force: bool = False) -> Dict[str, Any]:
    """Live per-SLOC stock qty for the stream's OWN division (FA→FA, CONS→CO), across
    ALL SLOCs (active or not) at each source's latest snapshot — powers the SLOC Settings
    page so you can see which SLOCs carry stock before turning them on.

    Cached (TTL {SLOC_QTY_TTL_MIN} min) because the probe is heavy (~6s: a cast master-join
    GROUP BY on ET_STORE_STOCK) and the snapshot changes at most daily. On a cache miss it
    also folds in SLOC discovery (new SLOCs → inserted Inactive) from the same scan, so the
    page needs no separate DISTINCT-scan sync. `force=True` (or an explicit `date`) rebuilds.
    NOT the persisted calc — a direct probe of the fact tables."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    stream = _norm_stream(stream)
    divlist = STREAM_DIV[stream]
    explicit = bool(date)

    if not force and not explicit:
        with data_engine.connect() as c:
            totals, dates, refreshed, fresh = _read_qty_cache(c, stream)
        if totals and fresh:
            return {"stream": stream, "totals": totals, "dates": dates,
                    "cached": True, "refreshed_at": refreshed, "added": 0}

    with data_engine.begin() as c:
        totals, dates = _compute_qty(c, stream, divlist, date)
        added = _discover_from_totals(c, totals)
        if not explicit:
            _write_qty_cache(c, stream, totals, dates)
    return {"stream": stream, "totals": totals, "dates": dates,
            "cached": False, "added": added}


# ══════════════════════════════════════════════════════════════════════════════
# The calc — sum each table's ACTIVE SLOCs from its own fact, DIV ∈ FA/CO
# ══════════════════════════════════════════════════════════════════════════════
def _latest_date(conn, src: str) -> Optional[str]:
    """The newest snapshot day. The store DATE is text: TRY_CAST, so one value that is no date cannot stop every
    read (2026-12-15); over the distinct values, so 36M rows are not converted one by one (0.3 s, was 0.7 - 4 s)."""
    row = conn.execute(text(
        f"SELECT MAX(TRY_CAST(x.d AS DATE)) FROM (SELECT DISTINCT [DATE] AS d FROM {src}) x")).first()
    return row[0].isoformat() if row and row[0] else None


def _active_slocs(conn, src, ac: str) -> List[str]:
    rows = conn.execute(text(
        f"SELECT sloc FROM {src['settings']} WHERE {ac}=1")).fetchall()
    return [str(r[0]).strip() for r in rows if r[0] and str(r[0]).strip()]


ARCH_SUFFIX = "__ARCH"          # Get Data Keep archive: <table>__ARCH holds the last days, column DATE as in the table


def _next_day(d: str) -> str:
    return (date.fromisoformat(str(d)[:10]) + timedelta(days=1)).isoformat()


def _arch_source(conn, src: Dict[str, Any], day: str) -> Optional[Dict[str, Any]]:
    """The source for a back date (user 2026-11-30: "for back date select arch table of stock"): the Get
    Data archive copy <table>__ARCH, or None when it has no rows for that day. STORE reads the archive as it
    is (same columns as ET_STORE_STOCK); MSA reads it through the same product-master join the view
    VW_ET_MSA_STK_WITH_MASTER makes on ET_MSA_STK. DATE is compared as a range (sargable on the
    columnstore; the store DATE is text 'YYYY-MM-DD')."""
    arch = f"{src['discover']}{ARCH_SUFFIX}"
    if not conn.execute(text(f"SELECT OBJECT_ID('{arch}')")).scalar():
        return None
    if not conn.execute(text(f"SELECT TOP 1 1 FROM {arch} WITH (NOLOCK) WHERE [DATE] >= :d AND [DATE] < :d2"),
                        {"d": day, "d2": _next_day(day)}).first():
        return None
    if src["key"] == "STORE":
        return {**src, "stock": arch, "arch": True, "source_table": arch}
    sub = (f"(SELECT stk.[DATE] AS [DATE], stk.WERKS AS ST_CD, stk.SLOC AS SLOC, stk.STK_Q AS STK_Q, "
           f"mas.ARTICLE_NUMBER, mas.GEN_ART_NUMBER, mas.GEN_ART_DESC, mas.SEG, mas.DIV, mas.SUB_DIV, mas.MAJ_CAT, "
           f"mas.CLR, mas.SZ FROM {arch} stk WITH (NOLOCK) "
           f"LEFT JOIN {MPROD} mas ON TRY_CAST(stk.MATNR AS BIGINT) = mas.ARTICLE_NUMBER "
           f"WHERE stk.[DATE] >= :d AND stk.[DATE] < :d2)")
    return {**src, "stock": sub, "arch": True, "source_table": arch}


def _pick_source(conn, src: Dict[str, Any], day: Optional[str]):
    """(source, stock date, from the archive?) for a Calculate: no date or the live table's newest date →
    the live table; an earlier date → its archive (refused when the archive has no rows for it); a date
    after the newest → refused. Read before anything is deleted, so a refusal leaves the run in use."""
    live = _latest_date(conn, src["stock"])
    if not day or day == live:
        return {**src, "source_table": src["discover"]}, (day or live), False
    label = "store stock" if src["key"] == "STORE" else "warehouse stock"
    if live and day > live:
        raise ValueError(f"No {label} for {day}: the newest stock in {src['discover']} is {live}.")
    a = _arch_source(conn, src, day)
    if a is None:
        raise ValueError(f"No {label} for {day}: {src['discover']} holds {live or 'nothing'} and its archive "
                         f"{src['discover']}{ARCH_SUFFIX} has no rows for that day (Get Data keeps only the last days).")
    return a, day, True


def archive_range(conn=None) -> Dict[str, Any]:
    """The days a back-dated Calculate can read: the warehouse archive's first and last DATE (a date
    column — instant); the store archive keeps the same days (both Get Data jobs archive daily, 10 days)."""
    def read(c):
        arch = f"{SLOC_SOURCES[1]['discover']}{ARCH_SUFFIX}"
        if not c.execute(text(f"SELECT OBJECT_ID('{arch}')")).scalar():
            return {"archive_from": None, "archive_to": None}
        mn, mx = c.execute(text(f"SELECT MIN([DATE]), MAX([DATE]) FROM {arch} WITH (NOLOCK)")).first()
        return {"archive_from": _iso(mn) if mn else None, "archive_to": _iso(mx) if mx else None}
    if conn is not None:
        return read(conn)
    with data_engine.connect() as c:
        return read(c)


def _source_select(seq, stream, src, slocs, divlist, date):
    """The SELECT a Calculate inserts for one source (live table or archive) — (sql, params, columns)."""
    p: Dict[str, Any] = {"seq": seq, "st": stream}
    dcpred = ""
    if date and src.get("arch"):
        p["d"], p["d2"] = date, _next_day(date)          # the archive: a range, so the columnstore skips other days
        dcpred = " AND s.[DATE] >= :d AND s.[DATE] < :d2"
    elif date:
        p["d"] = date
        dcpred = " AND TRY_CAST(s.[DATE] AS DATE)=:d"
    sin = _in_clause(slocs, "sl", p)
    din = _in_clause(list(divlist), "dv", p)
    qty = f"SUM(ISNULL(TRY_CAST(s.{src['qty']} AS FLOAT),0))"
    cols = (f"(sequence_id, stream, {src['loc_col']}, sloc, seg, div, sub_div, maj_cat, "
            f"article_number, gen_art, ref_art, ref_auto, ref_art_desc, clr, sz, {src['ttl_col']})")
    if src["master_join"]:
        # STORE: fact ET_STORE_STOCK (article = MATNR); INNER JOIN master for REF_ART + identity.
        eff = _eff_ref_sql("mp.REF_ART", "mp.GEN_ART_NUMBER")
        auto = _is_auto_sql("mp.REF_ART")
        sql = f"""
            SELECT :seq, :st, {src['loc']}, s.SLOC, MAX(mp.SEG), MAX(mp.DIV), MAX(mp.SUB_DIV), MAX(mp.MAJ_CAT),
                   CAST(s.MATNR AS NVARCHAR(30)), MAX(CAST(mp.GEN_ART_NUMBER AS NVARCHAR(30))),
                   MAX({eff}), MAX({auto}), MAX(CAST(mp.GEN_ART_DESC AS NVARCHAR(200))),
                   MAX(CAST(mp.CLR AS NVARCHAR(20))), MAX(ISNULL(mp.SZ,'')), {qty}
            FROM {src['stock']} s
            INNER JOIN {MPROD} mp ON CAST(mp.ARTICLE_NUMBER AS NVARCHAR(50)) = CAST(s.MATNR AS NVARCHAR(50))
            WHERE s.SLOC IN ({sin}) AND UPPER(mp.DIV) IN ({din}){dcpred}
            GROUP BY {src['loc']}, s.SLOC, CAST(s.MATNR AS NVARCHAR(30))
            HAVING {qty} <> 0"""
    else:
        # MSA/DC: fact view already has identity; LEFT JOIN master only to fetch REF_ART
        # (the view has no REF_ART col). Fall back to the view's gen_art if not in master.
        eff = _eff_ref_sql("mp.REF_ART", "COALESCE(mp.GEN_ART_NUMBER, s.GEN_ART_NUMBER)")
        auto = _is_auto_sql("mp.REF_ART")
        sql = f"""
            SELECT :seq, :st, {src['loc']}, s.SLOC, MAX(s.SEG), MAX(s.DIV), MAX(s.SUB_DIV), MAX(s.MAJ_CAT),
                   CAST(s.ARTICLE_NUMBER AS NVARCHAR(30)), MAX(CAST(COALESCE(mp.GEN_ART_NUMBER, s.GEN_ART_NUMBER) AS NVARCHAR(30))),
                   MAX({eff}), MAX({auto}), MAX(CAST(s.GEN_ART_DESC AS NVARCHAR(200))),
                   MAX(CAST(s.CLR AS NVARCHAR(20))), MAX(ISNULL(s.SZ,'')), {qty}
            FROM {src['stock']} s
            LEFT JOIN {MPROD} mp ON CAST(mp.ARTICLE_NUMBER AS NVARCHAR(50)) = CAST(s.ARTICLE_NUMBER AS NVARCHAR(50))
            WHERE s.SLOC IN ({sin}) AND UPPER(s.DIV) IN ({din}){dcpred}
            GROUP BY {src['loc']}, s.SLOC, CAST(s.ARTICLE_NUMBER AS NVARCHAR(30))
            HAVING {qty} <> 0"""
    return sql, p, cols


def _sum_source(conn, seq, stream, src, slocs, divlist, date) -> int:
    if not slocs:
        return 0
    sql, p, cols = _source_select(seq, stream, src, slocs, divlist, date)
    return conn.execute(text(f"INSERT INTO {src['target']} {cols} {sql}"), p).rowcount or 0


def calculate(stream: str, date: Optional[str] = None, divs=None,
              user: Optional[str] = None) -> Dict[str, Any]:
    """Store stock = active SLOCs of ARS_STORE_SLOC_SETTINGS (ET_STORE_STOCK);
    MSA/DC = active SLOCs of ARS_MSA_SLOC_SETTINGS (ET_MSA_STK). DIV ∈ divs (FA+CO).
    Keeps only the latest run per stream (the new run goes in use)."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    stream = _norm_stream(stream)
    ac = _active_col(stream)
    divlist = _clean_divs(divs, stream)
    date = str(date)[:10] if date else None
    with data_engine.begin() as c:
        # which table each source is read from: the live one (no date / its newest date) or, for a back
        # date, its Get Data archive — decided before anything is deleted (a refusal keeps the run in use)
        store_src, store_date, store_arch = _pick_source(c, SLOC_SOURCES[0], date)
        msa_src, msa_date, msa_arch = _pick_source(c, SLOC_SOURCES[1], date)
        seq = c.execute(text(
            f"INSERT INTO {SEQ_TBL} (stream, calc_date, created_by, status) "
            f"OUTPUT INSERTED.sequence_id VALUES (:st,:d,:usr,'RUNNING')"),
            {"st": stream, "d": date, "usr": user}).scalar()
        c.execute(text(f"DELETE FROM {STOCK_TBL} WHERE stream=:st"), {"st": stream})
        c.execute(text(f"DELETE FROM {MSA_TBL} WHERE stream=:st"), {"st": stream})

        store_slocs = _active_slocs(c, store_src, ac)
        msa_slocs = _active_slocs(c, msa_src, ac)
        store_rows = _sum_source(c, seq, stream, store_src, store_slocs, divlist, store_date)
        msa_rows = _sum_source(c, seq, stream, msa_src, msa_slocs, divlist, msa_date)

        # representative snapshot date for the run = whichever source actually had data
        calc_date = store_date if store_rows else (msa_date or store_date)
        c.execute(text(
            f"UPDATE {SEQ_TBL} SET calc_date=:d, store_date=:sd, msa_date=:md, slocs_store=:ss, slocs_msa=:sm, "
            f"store_rows=:sr, msa_rows=:mr, status='COMPLETED' WHERE sequence_id=:seq"),
            {"d": calc_date, "sd": store_date, "md": msa_date, "ss": json.dumps(sorted(store_slocs)),
             "sm": json.dumps(sorted(msa_slocs)), "sr": store_rows, "mr": msa_rows, "seq": seq})
        prev = c.execute(text(
            f"SELECT sequence_id FROM {SEQ_TBL} WHERE stream=:st AND in_use=1 AND sequence_id<>:seq"),
            {"st": stream, "seq": seq}).scalar()
        c.execute(text(f"UPDATE {SEQ_TBL} SET in_use=CASE WHEN sequence_id=:seq THEN 1 ELSE 0 END "
                       f"WHERE stream=:st AND (in_use=1 OR sequence_id=:seq)"), {"st": stream, "seq": seq})
        _log(c, seq, stream, "CALCULATE", user,
             f"{store_rows} store row(s), {msa_rows} pool row(s); in use" + (f" (was run #{prev})" if prev else "")
             + (f"; stock date {store_date} read from {store_src['source_table']}" if store_arch else "")
             + (f"; warehouse {msa_date} read from {msa_src['source_table']}" if msa_arch else ""))

    _fresh_cache["val"] = None                 # the stock age notice reads the new run at once
    logger.info(f"[facons] stock calc stream={stream} seq={seq} store_rows={store_rows} "
                f"msa_rows={msa_rows} store_slocs={sorted(store_slocs)} msa_slocs={sorted(msa_slocs)}")
    warn = []
    if not store_slocs:
        warn.append("Store stock empty — no active SLOC in ARS_STORE_SLOC_SETTINGS.")
    if not msa_slocs:
        warn.append("MSA/DC empty — no active SLOC in ARS_MSA_SLOC_SETTINGS.")
    return {
        "sequence_id": seq, "stream": stream, "calc_date": calc_date, "divs": list(divlist),
        "store_slocs": sorted(store_slocs), "msa_slocs": sorted(msa_slocs),
        "store_rows": store_rows, "msa_rows": msa_rows, "warnings": warn,
        "previous_in_use": prev, "store_date": store_date, "msa_date": msa_date,
        "store_source": store_src["source_table"], "msa_source": msa_src["source_table"],
        "from_archive": bool(store_arch or msa_arch),
    }


# ══════════════════════════════════════════════════════════════════════════════
# Settings + the stock check Allocation runs before it allocates
# ══════════════════════════════════════════════════════════════════════════════
def _iso(v):
    return v.isoformat() if v is not None and hasattr(v, "isoformat") else v


# FA & CONS settings kept in ARS_FACONS_SETTING (settings live in the DB, edited on a page —
# user rule): one place for the rules Allocation and the Gap Report share.
SETTINGS = {
    # how a need becomes whole packs: NEAREST (half a pack or more → one more pack; less
    # than half a pack sends nothing), UP (any part of a pack → a whole pack), DOWN (whole
    # packs only). Allocation AND the Gap Report use it (FC-04).
    "pack_rounding": {"default": "NEAREST", "choices": ("NEAREST", "UP", "DOWN")},
    # actual-article split order (meeting point 4, SN 201): FA takes the article with the
    # MOST warehouse stock first, CONS the one with the LEAST first.
    "split_order_FA": {"default": "STOCK_DESC", "choices": ("STOCK_DESC", "STOCK_ASC")},
    "split_order_CONS": {"default": "STOCK_ASC", "choices": ("STOCK_DESC", "STOCK_ASC")},
    # Allocation asks before running on stock older than this many days (FC-03)
    "stock_max_age_days": {"default": 1, "min": 0, "max": 60},
    # CONS goes to a UPC (not opened) store only from this many days before its opening date
    # (user 2026-11-30, "X days variable and configurable"); a store can have its own days on
    # the FA & CONS Store Master. Opened (OLD) stores are not held back.
    "cons_days_before_open": {"default": 10, "min": 0, "max": 365},
}


def get_settings(conn=None) -> Dict[str, Any]:
    def read(c):
        vals = {str(k): v for k, v in c.execute(text(f"SELECT k, v FROM {SETTING_TBL}")).fetchall()}
        out: Dict[str, Any] = {}
        for k, d in SETTINGS.items():
            v = vals.get(k)
            if "choices" in d:
                out[k] = v if v in d["choices"] else d["default"]
            else:
                try:
                    out[k] = min(max(int(v), d["min"]), d["max"])
                except (TypeError, ValueError):
                    out[k] = d["default"]
        return out
    if conn is not None:
        return read(conn)
    ensure_once()
    with data_engine.connect() as c:
        return read(c)


def save_settings(values: Dict[str, Any], user: Optional[str]) -> Dict[str, Any]:
    """Change FA & CONS settings (only the known keys; each change logged)."""
    ensure_once()
    clean: Dict[str, str] = {}
    for k, v in (values or {}).items():
        d = SETTINGS.get(k)
        if not d:
            raise ValueError(f"Unknown setting {k!r}.")
        if "choices" in d:
            v = str(v or "").strip().upper()
            if v not in d["choices"]:
                raise ValueError(f"{k} must be one of {', '.join(d['choices'])}.")
        else:
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise ValueError(f"{k} must be a whole number.")
            if not d["min"] <= v <= d["max"]:
                raise ValueError(f"{k} must be between {d['min']} and {d['max']}.")
        clean[k] = str(v)
    with data_engine.begin() as c:
        old = get_settings(c)
        for k, v in clean.items():
            if str(old.get(k)) == v:
                continue
            c.execute(text(
                f"MERGE {SETTING_TBL} AS t USING (SELECT :k AS k) AS s ON t.k = s.k "
                f"WHEN MATCHED THEN UPDATE SET v=:v, updated_by=:u, updated_at=SYSDATETIME() "
                f"WHEN NOT MATCHED THEN INSERT (k, v, updated_by) VALUES (:k, :v, :u);"), {"k": k, "v": v, "u": user})
            _log(c, None, None, "SETTING", user, f"{k} = {v} (was {old.get(k)})")
        return get_settings(c)


def stock_check(streams: List[str], conn=None) -> List[Dict[str, Any]]:
    """For Allocation (FC-03): the run in use per stream, how old its stock is and what is
    wrong with it — no run, stock older than `stock_max_age_days`, empty warehouse pool."""
    def read(c):
        st = get_settings(c)
        today = c.execute(text("SELECT CAST(SYSDATETIME() AS DATE)")).scalar()
        out = []
        for s in streams:
            r = c.execute(text(
                f"SELECT s.sequence_id, s.store_date, s.msa_date, s.created_at, "
                f"(SELECT COUNT(*) FROM {STOCK_TBL} t WHERE t.sequence_id=s.sequence_id) store_rows, "
                f"(SELECT COUNT(*) FROM {MSA_TBL} t WHERE t.sequence_id=s.sequence_id) msa_rows "
                f"FROM {SEQ_TBL} s WHERE s.stream=:st AND s.in_use=1"), {"st": s}).mappings().first()
            item = {"stream": s, "sequence_id": None, "store_date": None, "msa_date": None, "age_days": None,
                    "store_rows": 0, "msa_rows": 0, "problems": [], "max_age_days": st["stock_max_age_days"]}
            if not r:
                item["problems"].append(f"{s}: no stock run — Calculate {s} on Stock & MSA first.")
                item["blocking"] = True
                out.append(item)
                continue
            age = (today - r["store_date"]).days if r["store_date"] else None
            item.update(sequence_id=r["sequence_id"], store_date=_iso(r["store_date"]), msa_date=_iso(r["msa_date"]),
                        calculated_at=_iso(r["created_at"]), age_days=age,
                        store_rows=int(r["store_rows"] or 0), msa_rows=int(r["msa_rows"] or 0), blocking=False)
            if age is not None and age > st["stock_max_age_days"]:
                item["problems"].append(f"{s}: stock is {age} day(s) old (run #{r['sequence_id']}, "
                                        f"{_iso(r['store_date'])}) — Calculate {s} on Stock & MSA for today's stock.")
            if not item["msa_rows"]:
                item["problems"].append(f"{s}: the warehouse pool of run #{r['sequence_id']} is empty — "
                                        f"nothing can be sent for {s}.")
            out.append(item)
        return out
    if conn is not None:
        return read(conn)
    ensure_once()
    with data_engine.connect() as c:
        return read(c)


# ══════════════════════════════════════════════════════════════════════════════
# Stock age notice (user 2026-11-27): "in case of stock older than day-1 than notification
# about run and also suggest is this required or not". The stock date of a run is the newest
# DATE in its source when it was calculated, so a new Calculate only changes anything when the
# source now holds a newer DATE, or Get Data reloaded it after the run. Otherwise the fix is
# upstream (the Get Data job), not a new run.
# ══════════════════════════════════════════════════════════════════════════════
GD_RUN_TBL, GD_JOB_TBL = "GD_RUN", "GD_JOB"       # Get Data run log / jobs (Rep_Data)
FRESH_CACHE_SEC = 60             # the bell asks every 60 s per user — one read serves them all
SRC_DATE_MAX_SEC = 900           # newest-DATE read (1–2 s on ET_STORE_STOCK) kept while the load is the same
_fresh_cache: Dict[str, Any] = {"at": -1e9, "val": None}
_src_date_cache: Dict[str, Any] = {}


def _to_date(v) -> Optional[date]:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _to_dt(v) -> Optional[datetime]:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    try:
        return datetime.fromisoformat(str(v).replace("Z", "")).replace(tzinfo=None)
    except ValueError:
        return None


def _day(v) -> str:
    d = _to_date(v)
    return d.strftime("%d-%b-%Y") if d else "—"


def _when(v) -> str:
    t = _to_dt(v)
    return t.strftime("%d-%b %H:%M") if t else "—"


def _gd_load(c, table: str) -> Dict[str, Any]:
    """When Get Data last loaded `table` (IST): its newest successful GD_RUN, the last run's
    status and the job's next run. Empty when no Get Data job writes the table."""
    out: Dict[str, Any] = {"job": None, "loaded_at": None, "load_id": None, "last_status": None,
                           "last_run_at": None, "next_run_at": None}
    have = {r[0] for r in c.execute(text("SELECT name FROM sys.tables WHERE name IN (:r, :j)"),
                                     {"r": GD_RUN_TBL, "j": GD_JOB_TBL}).fetchall()}
    if GD_RUN_TBL not in have:
        return out
    from app.core.ist_time import STEP1, stored_offset
    off = stored_offset(STEP1)                         # GD_* times are UTC until the IST switch of STEP1
    ok = c.execute(text(
        f"SELECT TOP 1 RUN_ID, JOB_NAME, COMPLETED_AT FROM {GD_RUN_TBL} WITH (NOLOCK) "
        f"WHERE TARGET_TABLE=:t AND STATUS='success' ORDER BY RUN_ID DESC"), {"t": table}).mappings().first()
    last = c.execute(text(
        f"SELECT TOP 1 RUN_ID, JOB_NAME, STATUS, COALESCE(COMPLETED_AT, STARTED_AT) AT FROM {GD_RUN_TBL} WITH (NOLOCK) "
        f"WHERE TARGET_TABLE=:t ORDER BY RUN_ID DESC"), {"t": table}).mappings().first()
    job = c.execute(text(
        f"SELECT TOP 1 JOB_NAME, NEXT_RUN_AT, ENABLED FROM {GD_JOB_TBL} WITH (NOLOCK) WHERE TARGET_TABLE=:t "
        f"ORDER BY CASE WHEN ENABLED=1 THEN 0 ELSE 1 END, JOB_ID"), {"t": table}).mappings().first() \
        if GD_JOB_TBL in have else None
    if ok:
        out.update(job=ok["JOB_NAME"], load_id=int(ok["RUN_ID"]),
                   loaded_at=ok["COMPLETED_AT"] + off if ok["COMPLETED_AT"] else None)
    if last:
        out.update(job=out["job"] or last["JOB_NAME"], last_status=str(last["STATUS"] or "").lower() or None,
                   last_run_at=last["AT"] + off if last["AT"] else None)
    if job:
        out.update(job=out["job"] or job["JOB_NAME"],
                   next_run_at=job["NEXT_RUN_AT"] + off if job["NEXT_RUN_AT"] and job["ENABLED"] else None)
    return out


def _source_state(c, src: Dict[str, Any]) -> Dict[str, Any]:
    """A stock source now: its newest DATE (what a Calculate would use) and its last load."""
    load_tbl, date_tbl = src["discover"], src["stock"]
    ld = _gd_load(c, load_tbl)
    tb = c.execute(text("SELECT create_date, modify_date FROM sys.tables WHERE name=:t"), {"t": load_tbl}).first()
    key = (ld["load_id"], tb[0] if tb else None, tb[1] if tb else None)
    hit = _src_date_cache.get(date_tbl)
    if hit and hit["key"] == key and time.monotonic() - hit["at"] < SRC_DATE_MAX_SEC:
        newest = hit["newest"]
    else:
        newest = _latest_date(c, date_tbl)
        _src_date_cache[date_tbl] = {"key": key, "newest": newest, "at": time.monotonic()}
    if ld["loaded_at"] is None and tb:                 # not a Get Data table: when it was last made
        ld["loaded_at"] = tb[0]
    return {"key": src["key"], "label": "store stock" if src["key"] == "STORE" else "warehouse stock",
            "table": load_tbl, "newest_date": newest, **ld}


def stock_advice(run: Dict[str, Any], sources: List[Dict[str, Any]], max_age: int, today: date) -> Dict[str, Any]:
    """Whether a new Calculate of this stream would change its stock, and why (plain words).
    run = a stock_check item; sources = _source_state of STORE then MSA."""
    s = run["stream"]
    age = run.get("age_days")
    calc_at = _to_dt(run.get("calculated_at"))
    run_dates = {"STORE": _to_date(run.get("store_date")), "MSA": _to_date(run.get("msa_date"))}
    old = run.get("sequence_id") is None or (age is not None and age > max_age)
    limit = "today" if max_age == 0 else f"day-{max_age}"
    newer = [x for x in sources if _to_date(x["newest_date"]) and
             (run_dates[x["key"]] is None or _to_date(x["newest_date"]) > run_dates[x["key"]])]
    # loaded again after the run with the SAME date: a fix later in the day for a fresh run (run
    # again); for an old run it means the stock upstream has not moved on (a run would not help)
    after = [x for x in sources if x.get("loaded_at") and calc_at and _to_dt(x["loaded_at"]) > calc_at]
    reloaded = [] if old else after
    behind = [x for x in sources if _to_date(x["newest_date"]) is None
              or (today - _to_date(x["newest_date"])).days > max_age]
    failed = [x for x in sources if x.get("last_status") in ("failed", "error", "stopped", "interrupted")]

    if run.get("sequence_id") is None:
        need, why = True, f"There is no {s} stock run yet — Calculate {s} once."
    elif newer:
        need = True
        pairs = {(_day(x["newest_date"]), _day(run_dates[x["key"]])) for x in newer}
        if len(pairs) == 1:                    # one line when both sources moved on to the same date
            d, rd = next(iter(pairs))
            why = (f"The source now has stock for {d} ({' and '.join(x['label'] for x in newer)}); "
                   f"this run uses {rd} — Calculate {s} to use it.")
        else:
            why = "; ".join(f"the {x['label']} now has stock for {_day(x['newest_date'])} "
                            f"(this run uses {_day(run_dates[x['key']])})" for x in newer)
            why = why[0].upper() + why[1:] + f" — Calculate {s} to use it."
    elif reloaded:
        need = True
        why = "; ".join(f"Get Data reloaded the {x['label']} ({x['table']}) on {_when(x['loaded_at'])}" for x in reloaded)
        why += f", after this run was calculated ({_when(calc_at)}) — the figures may have changed. Calculate {s} again."
    else:
        need = False
        d = _day(sources[0]["newest_date"]) if sources else "—"
        why = (f"The source still has stock for {d} only — a new Calculate would give the same figures.")
        if after:
            why += (" Get Data loaded it again (" + "; ".join(f"{x['job'] or x['table']} {_when(x['loaded_at'])}" for x in after)
                    + f") but the stock date is still {d} — the stock upstream has not moved on.")
        if behind or failed:
            parts = []
            for x in {id(v): v for v in behind + failed}.values():
                txt = f"{x['job'] or x['table']} last loaded {_when(x['loaded_at'])}"
                if x.get("last_status") and x["last_status"] != "success":
                    txt += f" (last run {x['last_status'].upper()} {_when(x['last_run_at'])})"
                if x.get("next_run_at"):
                    txt += f", next run {_when(x['next_run_at'])}"
                parts.append(txt)
            why += " Newer stock has to come from Get Data first: " + "; ".join(parts) + "."
    title = (f"{s}: no stock run yet" if run.get("sequence_id") is None else
             f"{s} stock is {age} day{'' if age == 1 else 's'} old (stock date {_day(run.get('store_date'))})")
    return {"stream": s, "sequence_id": run.get("sequence_id"), "store_date": run.get("store_date"),
            "msa_date": run.get("msa_date"), "calculated_at": run.get("calculated_at"), "age_days": age,
            "max_age_days": max_age, "limit": limit, "old": bool(old), "run_needed": bool(need), "why": why,
            "title": title + (f" — older than {limit}" if old and run.get("sequence_id") is not None else "")}


def _iso_src(x: Dict[str, Any]) -> Dict[str, Any]:
    return {k: (_iso(v) if k in ("newest_date", "loaded_at", "last_run_at", "next_run_at") else v)
            for k, v in x.items() if k != "load_id"}


def stock_freshness(force: bool = False) -> Dict[str, Any]:
    """FA and CONS: the run in use, how old its stock is, the sources' newest stock and last
    Get Data load, and whether a new Calculate is needed (stock_advice). Cached FRESH_CACHE_SEC."""
    now = time.monotonic()
    if not force and _fresh_cache["val"] is not None and now - _fresh_cache["at"] < FRESH_CACHE_SEC:
        return _fresh_cache["val"]
    ensure_once()
    with data_engine.connect() as c:
        checks = stock_check(list(VALID_STREAM), c)
        sources = [_source_state(c, s) for s in SLOC_SOURCES]
        max_age = get_settings(c)["stock_max_age_days"]
        today = c.execute(text("SELECT CAST(SYSDATETIME() AS DATE)")).scalar()
    items = [stock_advice(ch, sources, max_age, today) for ch in checks]
    from app.core.ist_time import now_ist
    val = {"items": items, "sources": [_iso_src(x) for x in sources], "max_age_days": max_age,
           "checked_at": now_ist().isoformat(timespec="seconds")}
    _fresh_cache.update(at=now, val=val)
    return val


def bell_items() -> List[Dict[str, Any]]:
    """The header bell's FA & CONS notices: one per stream whose stock is older than day-1
    (stock_max_age_days), saying whether a Calculate is needed. The ID changes when the run,
    the source's stock date or the verdict changes, so a cleared notice comes back only then."""
    out = []
    fr = stock_freshness()
    src0 = (fr["sources"] or [{}])[0]
    for it in fr["items"]:
        if not it["old"]:
            continue
        out.append({"ID": f"facons-stock-{it['stream']}-{it['sequence_id']}-{src0.get('newest_date')}-{int(it['run_needed'])}",
                    "KIND": "notice", "TITLE": it["title"],
                    "MESSAGE": ("Run needed — " if it["run_needed"] else "No need to run yet — ") + it["why"],
                    "AT": (str(src0.get("loaded_at") or fr["checked_at"])[:16]).replace("T", " "),
                    "LINK": f"/fa-cons/stock?stream={it['stream']}", "MODULE": "FA_CONS", "MODULE_NAME": "FA & CONS",
                    "RUN_NEEDED": it["run_needed"]})
    return out


def latest_stock_maps(conn, stream: str):
    """For MBQ enrichment: {(st_cd, ref_art): store_stk} and {(rdc, ref_art): dc_stk}
    from the run in use for the stream (the latest calculation)."""
    stream = _norm_stream(stream)
    store = {}
    for r in conn.execute(text(
        f"SELECT st_cd, ref_art, SUM(store_stk_ttl) q FROM {STOCK_TBL} WHERE stream=:st AND {in_use_filter()} "
        f"GROUP BY st_cd, ref_art"), {"st": stream}).fetchall():
        store[(str(r[0]), str(r[1]))] = float(r[2] or 0)
    dc = {}
    for r in conn.execute(text(
        f"SELECT rdc, ref_art, SUM(dc_stk_ttl) q FROM {MSA_TBL} WHERE stream=:st AND {in_use_filter()} "
        f"GROUP BY rdc, ref_art"), {"st": stream}).fetchall():
        dc[(str(r[0]), str(r[1]))] = float(r[2] or 0)
    return store, dc


def get_results(stream: str, scope: str, sequence_id: Optional[int] = None,
                limit: int = 500, grain: str = "ref") -> Dict[str, Any]:
    """grain='ref' (default) → one row per effective ref_art, member articles clubbed
    (stock summed). grain='article' → one row per actual ARTICLE_NUMBER (drill-down)."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    st_in = (stream or "").strip().upper()
    is_all = st_in in ("", "ALL")           # ALL → both FA + CONS together
    st = None if is_all else _norm_stream(stream)
    scope = (scope or "").strip().upper()
    if scope not in ("STORE", "MSA"):
        raise ValueError("scope must be STORE or MSA")
    grain = (grain or "ref").strip().lower()
    if grain not in ("ref", "article"):
        raise ValueError("grain must be 'ref' or 'article'")
    tbl = STOCK_TBL if scope == "STORE" else MSA_TBL
    loc_col = "st_cd" if scope == "STORE" else "rdc"
    ttl_col = "store_stk_ttl" if scope == "STORE" else "dc_stk_ttl"
    wheres, params = [], {}
    if st:
        wheres.append("t.stream=:st"); params["st"] = st
        # keep FA strictly FA-division, CONS strictly CO — even if a run mixed DIVs
        divs = STREAM_DIV[st]
        din = _in_clause(list(divs), "gdv", params)
        wheres.append(f"(t.div IS NULL OR UPPER(t.div) IN ({din}))")
    if sequence_id:
        wheres.append("t.sequence_id=:seq"); params["seq"] = sequence_id
    else:
        wheres.append(in_use_filter("t.sequence_id"))   # the run in use per stream
    wc = "WHERE " + " AND ".join(wheres)          # never empty: a run asked for, or the run in use
    # SLOC-wise, summed in SQL (2026-12-01 review follow-up): one row per key × SLOC instead of every stored
    # article × SLOC row pivoted in Python; the store master is joined to the summed rows. The ref grain's
    # #Art hover (each actual article's stock) is a second, equally summed read.
    art_key = "t.article_number, t.sz, " if grain == "article" else ""
    with data_engine.connect() as c:
        rows = c.execute(text(
            f"SELECT g.*, m.ST_NM AS site_name, m.RDC AS rdc, m.HUB AS hub, m.ST_STATUS AS st_status, m.OP_DT AS op_dt "
            f"FROM (SELECT t.stream, t.{loc_col} AS loc, t.maj_cat, t.ref_art, {art_key}t.sloc, "
            f"             MAX(CAST(t.ref_auto AS INT)) AS ref_auto, MAX(t.ref_art_desc) AS ref_art_desc, "
            f"             MAX(t.gen_art) AS gen_art, MAX(t.clr) AS clr, MAX(t.seg) AS seg, MAX(t.div) AS div, "
            f"             MAX(t.sub_div) AS sub_div, SUM(t.{ttl_col}) AS q "
            f"      FROM {tbl} t {wc} "
            f"      GROUP BY t.stream, t.{loc_col}, t.maj_cat, t.ref_art, {art_key}t.sloc) g "
            f"LEFT JOIN {MASTER} m ON m.ST_CD = g.loc"), params).mappings().all()
        art_rows = [] if grain == "article" else c.execute(text(
            f"SELECT t.stream, t.{loc_col} AS loc, t.maj_cat, t.ref_art, t.article_number, SUM(t.{ttl_col}) AS q "
            f"FROM {tbl} t {wc} AND ISNULL(t.article_number, '') <> '' "
            f"GROUP BY t.stream, t.{loc_col}, t.maj_cat, t.ref_art, t.article_number"), params).fetchall()
        # which run the shown rows came from — the run asked for, else the run in use per
        # stream — with its stock date + when it was calculated
        date_col = "store_date" if scope == "STORE" else "msa_date"
        if sequence_id:
            seq_rows = c.execute(text(
                f"SELECT sequence_id, stream, in_use, status, {date_col} AS snap_date, created_at FROM {SEQ_TBL} "
                f"WHERE sequence_id=:seq"), {"seq": sequence_id}).mappings().all()
        else:
            s_and = " AND stream=:st" if st else ""
            seq_rows = c.execute(text(
                f"SELECT sequence_id, stream, in_use, status, {date_col} AS snap_date, created_at FROM {SEQ_TBL} "
                f"WHERE in_use=1{s_and}"), {"st": st} if st else {}).mappings().all()
    slocs: set = set()
    items: Dict[tuple, Dict[str, Any]] = {}
    for r in rows:
        if grain == "article":
            key = (r["stream"], r["loc"], r["maj_cat"], r["ref_art"], r["article_number"], r["sz"])
        else:
            key = (r["stream"], r["loc"], r["maj_cat"], r["ref_art"])
        it = items.get(key)
        if it is None:
            it = items[key] = {
                "stream": r["stream"], "loc": r["loc"], "maj_cat": r["maj_cat"], "ref_art": r["ref_art"],
                "ref_auto": bool(r.get("ref_auto")), "ref_art_desc": r.get("ref_art_desc"),
                "article_number": r.get("article_number") if grain == "article" else None,
                "gen_art": r.get("gen_art"), "clr": r.get("clr"), "sz": r["sz"] if grain == "article" else None,
                "seg": r.get("seg"), "div": r.get("div"), "sub_div": r.get("sub_div"),
                "site_name": r.get("site_name"), "rdc": r.get("rdc"), "hub": r.get("hub"),
                "st_status": r.get("st_status"),
                "op_dt": r["op_dt"].isoformat() if r.get("op_dt") else None,
                "slocs": {}, "stk_ttl": 0.0, "_am": {},
            }
        sl = str(r["sloc"] or "").strip()
        q = float(r["q"]) if r["q"] is not None else 0.0
        if sl:
            slocs.add(sl)
            it["slocs"][sl] = it["slocs"].get(sl, 0.0) + q
        it["stk_ttl"] += q
        art = r.get("article_number")
        if art:                                                   # article grain: the key's own article
            it["_am"][str(art)] = it["_am"].get(str(art), 0.0) + q
    for stream_, loc, maj_cat, ref_art, art, q in art_rows:       # ref grain: each actual article's stock (#Art hover)
        it = items.get((stream_, loc, maj_cat, ref_art))
        if it is not None:
            it["_am"][str(art)] = it["_am"].get(str(art), 0.0) + float(q or 0)
    for it in items.values():
        am = it.pop("_am")
        it["articles"] = len(am)                     # how many actual articles clubbed
        # article breakdown for the #Art hover (ref grain) — article + its stock, biggest first
        it["arts"] = [{"article_number": a, "qty": round(v, 2)}
                      for a, v in sorted(am.items(), key=lambda x: -x[1])] if grain == "ref" else []
    ordered = sorted(items.values(), key=lambda x: x["stk_ttl"], reverse=True)
    total_qty = sum(x["stk_ttl"] for x in ordered)
    seqs = [{"sequence_id": r["sequence_id"], "stream": r["stream"], "in_use": bool(r["in_use"]),
             "status": r["status"],
             "calc_date": r["snap_date"].isoformat() if r["snap_date"] else None,
             "calculated_at": r["created_at"].isoformat() if r["created_at"] else None}
            for r in seq_rows]
    latest = max(seqs, key=lambda x: (x["calculated_at"] or ""), default=None) if seqs else None
    return {
        "stream": st_in or "ALL", "scope": scope, "grain": grain,
        "columns": sorted(slocs),                       # SLOC columns (hideable in UI)
        "row_count": len(ordered),
        "total_qty": total_qty,
        "calc_date": latest["calc_date"] if latest else None,
        "calculated_at": latest["calculated_at"] if latest else None,
        "sequences": seqs,
        "sequence_id": sequence_id or None,     # set = a chosen run, not the run in use
        "items": ordered[:int(limit)],
    }


def get_sequences(stream: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    where = ""
    params: Dict[str, Any] = {}
    if stream:
        where = "WHERE stream=:st"
        params["st"] = _norm_stream(stream)
    with data_engine.connect() as c:
        rows = c.execute(text(
            f"SELECT TOP {int(limit)} sequence_id, stream, calc_date, slocs_store, slocs_msa, "
            f"store_rows, msa_rows, status, created_by, created_at "
            f"FROM {SEQ_TBL} {where} ORDER BY sequence_id DESC"), params).mappings().all()
    out = []
    for r in rows:
        out.append({
            "sequence_id": r["sequence_id"], "stream": r["stream"],
            "calc_date": r["calc_date"].isoformat() if r["calc_date"] else None,
            "store_slocs": json.loads(r["slocs_store"]) if r["slocs_store"] else [],
            "msa_slocs": json.loads(r["slocs_msa"]) if r["slocs_msa"] else [],
            "store_rows": r["store_rows"], "msa_rows": r["msa_rows"],
            "status": r["status"], "created_by": r["created_by"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        })
    return out
