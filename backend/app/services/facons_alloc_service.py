"""
FA & CONS — Allocation engine (Phase B.1: ref-art level).

Runs SEPARATELY from core ARS — its own tables, session-wise. For a chosen stream
(FA/CONS/ALL) and store scope (UPC/OLD/ALL), for every CENTRAL reference article that
has an MBQ for a listed store:

    required   = max(MBQ − current store stock, 0)
    alloc_qty  = min(required, remaining central pool), rounded to whole packs (PAK_SZ)

Stores are processed OLDER→NEWER (OP_DT priority) so older stores draw from a shared
per-RDC×ref central pool first. Engine considers CENTRAL source_type only.

Persisted: ARS_FACONS_ALLOC_SESSION / _REF / _ART (article split filled in B.2).
Reads MBQ + the persisted FA/CONS stock (store) & MSA (DC pool) + VW_MASTER_PRODUCT
(pack size) — all read-only. App-owned writes only.

2026-11-20 (FA & CONS meeting + dossier FC ids):
  • need = MBQ − store stock − OPEN FA/CONS pending (FC-01); the pool is the warehouse stock
    less the OPEN pending drawn on that RDC (allocated, not yet delivered).
  • reads the stock run IN USE; asks before running on stock older than the setting or an
    empty pool (FC-03); refuses when a stream has no run.
  • whole packs by the shared `pack_rounding` setting (NEAREST / UP / DOWN; FC-04).
  • store / MAJ_CAT / RDC selection on top of the UPC / OLD / ALL status (SN 202-204).
  • article split order per stream setting: FA most stock first, CONS least first (SN 201).
  • a session is DRAFT → SUBMITTED → APPROVED (lines go to Pending) / REJECTED / CANCELLED,
    (2026-11-30: REJECTED is closed like CANCELLED — no resubmit, no split edit; run again)
    approved on this page by someone other than the maker (SN 206 / 208 / 215); approval waits
    while the session has manual-add requests open (SN 214); an article split must add up to
    the line before the session can be submitted (FC-10).
"""
from __future__ import annotations

import json
import math
from datetime import date
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.database.session import data_engine
from app.services import facons_store_list_service as store_svc
from app.services import facons_stock_service as stock_svc
from app.services import facons_pend_service as pend_svc

SESS = "ARS_FACONS_ALLOC_SESSION"
REF = "ARS_FACONS_ALLOC_REF"
ART = "ARS_FACONS_ALLOC_ART"
MBQ = "ARS_FACONS_MBQ"
STOCK = "ARS_FACONS_STOCK"
MSA = "ARS_FACONS_MSA"
MPROD = "VW_MASTER_PRODUCT"
VALID_STREAM = ("FA", "CONS")


def ensure_tables() -> None:
    ddl = [
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{SESS}')
        CREATE TABLE {SESS} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            stream NVARCHAR(10) NOT NULL,          -- FA | CONS | ALL
            store_scope NVARCHAR(10) NOT NULL,     -- UPC | OLD | ALL
            run_date DATE NULL,
            n_stores INT NOT NULL DEFAULT 0,
            n_ref INT NOT NULL DEFAULT 0,
            n_units FLOAT NOT NULL DEFAULT 0,
            status NVARCHAR(20) NOT NULL DEFAULT 'COMPLETE',
            created_by NVARCHAR(100) NULL,
            created_at DATETIME NOT NULL DEFAULT GETDATE()
        );""",
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{REF}')
        CREATE TABLE {REF} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            session_id INT NOT NULL,
            stream NVARCHAR(10) NOT NULL,
            st_cd NVARCHAR(20) NOT NULL,
            rdc NVARCHAR(20) NULL,
            ref_art NVARCHAR(30) NOT NULL,
            ref_art_desc NVARCHAR(200) NULL,
            maj_cat NVARCHAR(80) NULL,
            source_type NVARCHAR(10) NULL,
            priority INT NULL,
            mbq FLOAT NULL,
            store_stock FLOAT NULL,
            required FLOAT NULL,
            pack_sz INT NULL,
            alloc_qty FLOAT NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT GETDATE()
        );""",
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{ART}')
        CREATE TABLE {ART} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            session_id INT NOT NULL,
            ref_id INT NOT NULL,
            st_cd NVARCHAR(20) NOT NULL,
            ref_art NVARCHAR(30) NOT NULL,
            article_number NVARCHAR(30) NOT NULL,
            sz NVARCHAR(20) NULL,
            clr NVARCHAR(20) NULL,
            qty FLOAT NOT NULL DEFAULT 0,
            split_rule NVARCHAR(20) NULL,
            manual_override BIT NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL DEFAULT GETDATE()
        );""",
    ]
    idx = [
        f"IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_FACONS_ALLOC_REF_sess') CREATE INDEX IX_FACONS_ALLOC_REF_sess ON {REF}(session_id);",
        f"IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_FACONS_ALLOC_ART_sess') CREATE INDEX IX_FACONS_ALLOC_ART_sess ON {ART}(session_id, ref_id);",
    ]
    with data_engine.begin() as c:
        for s in ddl:
            c.execute(text(s))
        for s in idx:
            c.execute(text(s))
        newly = c.execute(text(f"SELECT COL_LENGTH('{SESS}','approved_at')")).scalar() is None
        for col, typ in (("stock_runs", "NVARCHAR(200) NULL"), ("selection", "NVARCHAR(MAX) NULL"),
                         ("rounding", "NVARCHAR(10) NULL"), ("pend_deducted", "FLOAT NULL"),
                         ("submitted_by", "NVARCHAR(100) NULL"), ("submitted_at", "DATETIME NULL"),
                         ("decided_by", "NVARCHAR(100) NULL"), ("decided_at", "DATETIME NULL"),
                         ("decision_note", "NVARCHAR(500) NULL"), ("approved_at", "DATETIME NULL")):
            c.execute(text(f"IF COL_LENGTH('{SESS}','{col}') IS NULL ALTER TABLE {SESS} ADD {col} {typ};"))
        c.execute(text(f"IF COL_LENGTH('{REF}','open_pending') IS NULL ALTER TABLE {REF} ADD open_pending FLOAT NULL;"))
        if newly:
            # sessions before the approval step: those already in Pending are APPROVED, the rest DRAFT
            c.execute(text(
                f"IF OBJECT_ID('{pend_svc.PEND}','U') IS NOT NULL "
                f"UPDATE s SET status='APPROVED', approved_at=p.first_at, decided_by=p.first_by, decided_at=p.first_at "
                f"FROM {SESS} s JOIN (SELECT alloc_session_id sid, MIN(created_at) first_at, MAX(created_by) first_by "
                f"FROM {pend_svc.PEND} WHERE source='alloc' GROUP BY alloc_session_id) p ON p.sid=s.id"))
            c.execute(text(f"UPDATE {SESS} SET status='DRAFT' WHERE status='COMPLETE'"))
    global _ENSURED
    _ENSURED = True


_ENSURED = False


def ensure_once() -> None:
    """ensure_tables() once per process (2026-11-30 speed review: ~17 set-up statements ran on every request)."""
    if not _ENSURED:
        ensure_tables()


def _stream_list(stream: Optional[str]) -> List[str]:
    s = (stream or "ALL").strip().upper()
    return list(VALID_STREAM) if s in ("", "ALL") else ([s] if s in VALID_STREAM else [])


def _latest_map(conn, table: str, loc_col: str, qty_col: str, streams: List[str]) -> Dict[tuple, float]:
    """Sum the rows of the stock run IN USE per stream (Stock & MSA › Tables) of a
    persisted stock table into {(stream, loc, ref_art): qty}. Older runs are kept in the
    same table, so never read it without the in-use filter."""
    stock_svc.ensure_once()
    sp = ", ".join(f"'{s}'" for s in streams)
    rows = conn.execute(text(f"""
        SELECT stream, {loc_col} AS loc, ref_art, SUM({qty_col}) AS q
        FROM {table}
        WHERE {stock_svc.in_use_filter()}
          AND stream IN ({sp})
        GROUP BY stream, {loc_col}, ref_art""")).fetchall()
    return {(str(a), str(b).strip(), str(c).strip()): float(d or 0) for a, b, c, d in rows}


def _pack_map(conn, ref_arts: List[str]) -> Dict[str, int]:
    keys = sorted({str(r).strip() for r in ref_arts if str(r).strip()})
    if not keys:
        return {}
    out: Dict[str, int] = {}
    for i in range(0, len(keys), 500):
        chunk = keys[i:i + 500]
        inlist = ", ".join(f":k{j}" for j in range(len(chunk)))
        params = {f"k{j}": k for j, k in enumerate(chunk)}
        for ref, pak in conn.execute(text(
                f"SELECT LTRIM(RTRIM(CAST(REF_ART AS NVARCHAR(50)))) ref, MAX(PAK_SZ) pak "
                f"FROM {MPROD} WHERE REF_ART IN ({inlist}) GROUP BY LTRIM(RTRIM(CAST(REF_ART AS NVARCHAR(50))))"),
                params).fetchall():
            try:
                p = int(float(pak or 0))
            except Exception:
                p = 0
            out[str(ref).strip()] = p if p > 0 else 1
    return out


ROUNDING = ("NEAREST", "UP", "DOWN")


def need_packs(required: float, pack: int, rule: str = "NEAREST") -> int:
    """Whole packs for a need (FC-04, one rule for Allocation and the Gap Report):
    NEAREST — half a pack or more is one more pack, less than half sends nothing;
    UP — any part of a pack is a whole pack; DOWN — whole packs only."""
    pack = pack if pack and pack > 0 else 1
    if required <= 0:
        return 0
    x = required / pack
    if rule == "UP":
        return int(math.ceil(x - 1e-9))
    if rule == "DOWN":
        return int(math.floor(x + 1e-9))
    return int(math.floor(x + 0.5 + 1e-9))


def _round_packs(required: float, remaining: float, pack: int, rule: str = "NEAREST") -> float:
    """Whole-pack quantity for the need, capped by the whole packs left in the pool."""
    pack = pack if pack and pack > 0 else 1
    if required <= 0 or remaining < pack:
        return 0.0
    return float(min(need_packs(required, pack, rule), int(remaining // pack)) * pack)


def open_pending(conn, streams: List[str]):
    """OPEN FA/CONS pending balance: {(stream, st_cd, ref): bal} and {(stream, rdc, ref): bal} — what is
    promised to a store and not yet delivered. Since 2026-11-30 (central pending step 2) read from the
    central Pending Allocation: lines of type FA / CONS, ref = GEN_ART_NUMBER, rdc = the ship-from RDC."""
    by_store: Dict[tuple, float] = {}
    by_rdc: Dict[tuple, float] = {}
    if not [s for s in streams if s in VALID_STREAM]:
        return by_store, by_rdc
    for st, sc, rdc, ref, _art, bal in pend_svc.central_open(conn, streams):
        b = max(float(bal or 0), 0.0)
        if not b:
            continue
        k = (str(st), str(sc).strip(), str(ref).strip())
        by_store[k] = by_store.get(k, 0.0) + b
        kr = (str(st), str(rdc or "").strip(), str(ref).strip())
        by_rdc[kr] = by_rdc.get(kr, 0.0) + b
    return by_store, by_rdc


class StockCheck(ValueError):
    """The stock in use is old or the pool is empty — the caller may run anyway."""

    def __init__(self, checks: List[Dict[str, Any]]):
        self.checks = checks
        super().__init__(" ".join(p for c in checks for p in c["problems"]))


STREAM_DIV = {"FA": ("FA",), "CONS": ("CO",)}


def _active_msa_slocs(conn, streams: List[str]) -> List[str]:
    """SLOCs switched on for FA/CONS on the MSA (warehouse) SLOC settings."""
    cols = []
    if "FA" in streams:
        cols.append("fa_active=1")
    if "CONS" in streams:
        cols.append("co_active=1")
    if not cols:
        return []
    try:
        rows = conn.execute(text(
            f"SELECT sloc FROM ARS_MSA_SLOC_SETTINGS WHERE {' OR '.join(cols)}")).fetchall()
        return [str(r[0]).strip() for r in rows if r[0]]
    except Exception as e:
        logger.warning(f"[facons-alloc] active MSA slocs read skipped: {e}")
        return []


def _member_articles(conn, refs: List[str]) -> Dict[str, List[Dict[str, Any]]]:
    """{ref_art: [{article, sz, clr, pack}]} from VW_MASTER_PRODUCT."""
    keys = sorted({str(r).strip() for r in refs if str(r).strip()})
    out: Dict[str, List[Dict[str, Any]]] = {}
    for i in range(0, len(keys), 400):
        chunk = keys[i:i + 400]
        inlist = ", ".join(f":k{j}" for j in range(len(chunk)))
        params = {f"k{j}": k for j, k in enumerate(chunk)}
        rows = conn.execute(text(f"""
            SELECT LTRIM(RTRIM(CAST(REF_ART AS NVARCHAR(50)))) ref, ARTICLE_NUMBER art,
                   MAX(SZ) sz, MAX(CLR) clr, MAX(PAK_SZ) pak
            FROM {MPROD} WHERE REF_ART IN ({inlist}) AND ARTICLE_NUMBER IS NOT NULL
            GROUP BY LTRIM(RTRIM(CAST(REF_ART AS NVARCHAR(50)))), ARTICLE_NUMBER"""), params).mappings().all()
        for r in rows:
            try:
                pak = int(float(r["pak"] or 0)) or 1
            except Exception:
                pak = 1
            out.setdefault(str(r["ref"]).strip(), []).append(
                {"article": str(r["art"]).strip(), "sz": r["sz"], "clr": r["clr"], "pack": pak})
    return out


def _article_stock(conn, articles: List[str], streams: List[str], slocs: List[str]) -> Dict[tuple, float]:
    """{(rdc, article): warehouse stock} from the MSA view, active SLOCs, stream DIVs."""
    arts = sorted({str(a).strip() for a in articles if str(a).strip()})
    if not arts or not slocs:
        return {}
    divs = tuple(d for s in streams for d in STREAM_DIV.get(s, ()))
    if not divs:
        return {}
    out: Dict[tuple, float] = {}
    for i in range(0, len(arts), 400):
        ac = arts[i:i + 400]
        ain = ", ".join(f":a{j}" for j in range(len(ac)))
        sin = ", ".join(f":s{j}" for j in range(len(slocs)))
        din = ", ".join(f":d{j}" for j in range(len(divs)))
        params = {f"a{j}": a for j, a in enumerate(ac)}
        params.update({f"s{j}": s for j, s in enumerate(slocs)})
        params.update({f"d{j}": d for j, d in enumerate(divs)})
        rows = conn.execute(text(f"""
            SELECT ST_CD rdc, ARTICLE_NUMBER art, SUM(STK_Q) q
            FROM VW_ET_MSA_STK_WITH_MASTER
            WHERE ARTICLE_NUMBER IN ({ain}) AND SLOC IN ({sin}) AND UPPER(DIV) IN ({din})
            GROUP BY ST_CD, ARTICLE_NUMBER"""), params).fetchall()
        for rdc, art, q in rows:
            out[(str(rdc).strip(), str(art).strip())] = float(q or 0)
    return out


def _clean_list(v) -> Optional[List[str]]:
    if v is None:
        return None
    vals = [str(x).strip() for x in (v.split(",") if isinstance(v, str) else v) if str(x).strip()]
    return vals or None


def _mbq_ready(table: Optional[str] = None) -> None:
    """MBQ rows can be inactive (is_active, 2026-11-30): make sure the column exists — on the real table only."""
    from app.services import facons_mbq_service as mbq_svc
    if (table or MBQ) == mbq_svc.MBQ:
        mbq_svc.ensure_once()


def _scoped_stores(scope: str, stores=None, rdcs=None, listed=None) -> List[Dict[str, Any]]:
    """Stores of the FA & CONS Store Master in the status scope (UPC / OLD / ALL), with an RDC,
    older first; narrowed to the picked stores / RDCs (SN 202 / 204). Whether FA / CONS may go
    to each one is on the row (fa_ok / cons_ok — store_svc.store_ok)."""
    pick_st = {s.upper() for s in (stores or [])}
    pick_rdc = {r.upper() for r in (rdcs or [])}
    return [s for s in (store_svc.list_stores() if listed is None else listed)
            if s.get("rdc") and (scope == "ALL" and s["status"] in ("UPC", "OLD") or s["status"] == scope)
            and (not pick_st or str(s["st_cd"]).upper() in pick_st)
            and (not pick_rdc or str(s["rdc"]).strip().upper() in pick_rdc)]


LEFT_OUT_CODES = (("opens ", "CONS_LATER"), ("set 0 (inactive)", "INACTIVE"), ("is set IN", "SET_IN"), ("no opening date", "NO_OPEN_DATE"),
                  ("not in the store master", "NOT_IN_MASTER"), ("no RDC", "NO_RDC"), ("not added", "NOT_ADDED"))


def left_out_code(why: str) -> str:
    for part, code in LEFT_OUT_CODES:
        if part in (why or ""):
            return code
    return "OTHER"


def _left_out(listed, picked, mbq_rows, streams, scope, stores, rdcs, mc_pick) -> List[Dict[str, Any]]:
    """The stores this run leaves out although they have CENTRAL MBQ for a stream (and the
    MAJ_CATs picked) and fall in the scope / stores / RDCs picked — with why (Store Master rule)."""
    pick_st = {s.upper() for s in (stores or [])}
    pick_rdc = {r.upper() for r in (rdcs or [])}
    picked_by = {s["st_cd"]: s for s in picked}
    mbq_n: Dict[tuple, int] = {}
    for r in mbq_rows:
        if not mc_pick or str(r["maj_cat"] or "(blank)").upper() in mc_pick:
            k = (r["stream"], str(r["st_cd"]).strip().upper())
            mbq_n[k] = mbq_n.get(k, 0) + 1
    out = []
    for s in listed:
        st = s["st_cd"]
        if pick_st and st.upper() not in pick_st:
            continue
        in_scope = st in picked_by
        if not in_scope:
            # listed but not taken: report only what the user did not choose away (scope / RDC pick)
            if s["status"] == "NOT IN MASTER":
                if scope == "OLD" or pick_rdc:
                    continue
                why = s.get("fa_why") or "not in the store master"
            elif not s.get("rdc"):
                if not (scope == "ALL" or s["status"] == scope):
                    continue
                why = "no RDC in the store master"
            else:
                continue
            for strm in streams:
                if mbq_n.get((strm, st.upper())):
                    out.append({"stream": strm, "st_cd": st, "st_nm": s.get("st_nm"), "status": s["status"],
                                "op_dt": s.get("op_dt"), "why": why, "code": left_out_code(why),
                                "mbq_rows": mbq_n[(strm, st.upper())]})
            continue
        for strm in streams:
            if not mbq_n.get((strm, st.upper())) or s.get(f"{strm.lower()}_ok"):
                continue
            why = s.get(f"{strm.lower()}_why") or "left out"
            out.append({"stream": strm, "st_cd": st, "st_nm": s.get("st_nm"), "status": s["status"],
                        "op_dt": s.get("op_dt"), "why": why, "code": left_out_code(why),
                        "mbq_rows": mbq_n[(strm, st.upper())]})
    return out


# -- Parking mode (user 2026-11-30: "approve session manage also based on Multi-parked runs (parking mode)") ----------
# The same switch as APP / GM Listing: business rule ALC_MULTI_PARKED (Settings › Business Rules). ON = multi-parked:
# several sessions may wait side by side (approval still refuses a store × ref that went into Pending after a session
# ran). OFF = single-parked: a new run is refused while a session of the same stream is still open (Draft / Submitted)
# — approve, reject or cancel it first. A run for ALL streams meets every open session; FA and CONS keep apart.
PARK_RULE = "ALC_MULTI_PARKED"


def multi_parked() -> bool:
    """ALC_MULTI_PARKED; a missing rule keeps the old FA & CONS behaviour (several open sessions)."""
    try:
        from app.services.business_rules import rule_flag
        return rule_flag(PARK_RULE, True)
    except Exception as e:                       # rules table unreachable → as before
        logger.warning(f"[facons alloc] parking-mode rule read failed: {e}")
        return True


def open_sessions(conn, streams: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Sessions still waiting (Draft / Submitted) whose stream meets one of `streams` (ALL meets all)."""
    rows = conn.execute(text(f"SELECT id, stream, status, created_by, created_at FROM {SESS} "
                             f"WHERE status IN ('DRAFT', 'SUBMITTED') ORDER BY id")).mappings().all()
    want = set(streams or VALID_STREAM)
    return [dict(r) for r in rows if not streams or (set(_stream_list(r["stream"]) or VALID_STREAM) & want)]


def parking(conn, streams: Optional[List[str]] = None) -> Dict[str, Any]:
    """For the page: the mode, the open sessions it counts, and whether a run of `streams` may start."""
    multi = multi_parked()
    waiting = open_sessions(conn, streams)
    return {"rule": PARK_RULE, "multi": multi, "open": [{"id": w["id"], "code": label(w["id"]), "stream": w["stream"],
                                                         "status": w["status"]} for w in waiting],
            "blocked": (not multi) and bool(waiting)}


def check_parking(conn, streams: List[str]) -> None:
    """Single-parked: refuse a run while a session of the same stream is open."""
    if multi_parked():
        return
    waiting = open_sessions(conn, streams)
    if waiting:
        ex = ", ".join(f"{label(w['id'])} ({w['stream']}, {w['status'].lower()})" for w in waiting[:4])
        raise ValueError(f"Parking mode is single-parked (Settings › Business Rules › {PARK_RULE} is off): {ex} "
                         f"{'is' if len(waiting) == 1 else 'are'} still open — approve, reject or cancel "
                         f"{'it' if len(waiting) == 1 else 'them'} before a new run.")


def whole_split(qty: float, avail: List[Dict[str, Any]]) -> List[tuple]:
    """Split a ref line's qty over its articles, in the given order, in WHOLE units (user 2026-11-30: "qty should
    be in round figure not decimal"): each article gives at most the whole part of its free stock (250.6 → 250);
    the next article gives the rest. [(article dict, units)] — less than qty only when the stock runs out."""
    rem, out = float(qty or 0), []
    for a in avail:
        if rem <= 0:
            break
        take = min(rem, math.floor(float(a.get("av") or 0) + 1e-9))
        if take > 0:
            out.append((a, take))
            rem -= take
    return out


def options(stream: Optional[str] = "ALL", store_scope: str = "ALL") -> Dict[str, Any]:
    """What an Allocation run can be narrowed to: listed stores (status, RDC), the MAJ_CATs
    with CENTRAL MBQ, the RDCs, the stock run in use per stream and the settings."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    store_svc.ensure_tables()
    streams = _stream_list(stream) or list(VALID_STREAM)
    scope = (store_scope or "ALL").strip().upper()
    _mbq_ready()
    listed = store_svc.list_stores()
    stores = _scoped_stores(scope if scope in ("UPC", "OLD", "ALL") else "ALL", listed=listed)
    sp = ", ".join(f"'{s}'" for s in streams)
    with data_engine.connect() as c:
        mc = c.execute(text(
            f"SELECT ISNULL(maj_cat,'') maj_cat, COUNT(*) n, COUNT(DISTINCT st_cd) stores FROM {MBQ} "
            f"WHERE UPPER(ISNULL(source_type,'CENTRAL'))='CENTRAL' AND ISNULL(is_active,1)=1 AND stream IN ({sp}) "
            f"GROUP BY ISNULL(maj_cat,'') "
            f"ORDER BY 1")).fetchall()
        checks = stock_svc.stock_check(streams, c)
        settings = stock_svc.get_settings(c)
        park = parking(c, streams)
    rdc_n: Dict[str, int] = {}
    for s in stores:
        k = str(s["rdc"]).strip()
        rdc_n[k] = rdc_n.get(k, 0) + 1
    return {
        "stores": [{"st_cd": s["st_cd"], "st_nm": s.get("st_nm"), "rdc": str(s["rdc"]).strip(), "status": s["status"],
                    "op_dt": s.get("op_dt"), "priority": s["priority"],
                    # FA & CONS Store Master: may FA / CONS go there today, and why not
                    "fa_status": s.get("fa_status"), "cons_status": s.get("cons_status"),
                    "fa_ok": s.get("fa_ok"), "cons_ok": s.get("cons_ok"), "fa_why": s.get("fa_why"),
                    "cons_why": s.get("cons_why"), "cons_from": s.get("cons_from")} for s in stores],
        "maj_cats": [{"maj_cat": m or "(blank)", "mbq_rows": int(n), "stores": int(k)} for m, n, k in mc],
        "rdcs": [{"rdc": k, "stores": v} for k, v in sorted(rdc_n.items())],
        "stock": checks, "settings": settings, "parking": park,
    }


def allocate(stream: Optional[str] = "ALL", store_scope: str = "UPC",
             run_date: Optional[str] = None, user: Optional[str] = None,
             stores=None, maj_cats=None, rdcs=None, allow_old_stock: bool = False) -> Dict[str, Any]:
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    store_svc.ensure_tables()
    pend_svc.ensure_tables()
    stock_svc.ensure_once()          # stock runs: read the run in use (before the transaction)
    streams = _stream_list(stream)
    if not streams:
        raise ValueError(f"stream must be FA / CONS / ALL, got {stream!r}")
    scope = (store_scope or "UPC").strip().upper()
    if scope not in ("UPC", "OLD", "ALL"):
        raise ValueError("store_scope must be UPC / OLD / ALL")
    stores, maj_cats, rdcs = _clean_list(stores), _clean_list(maj_cats), _clean_list(rdcs)
    with data_engine.connect() as c:          # parking mode, like APP / GM (ALC_MULTI_PARKED)
        check_parking(c, streams)

    # the stock run in use per stream: none → refuse; old / empty pool → ask first (FC-03)
    checks = stock_svc.stock_check(streams)
    if any(ch.get("blocking") for ch in checks):
        raise ValueError(" ".join(p for ch in checks if ch.get("blocking") for p in ch["problems"]))
    if not allow_old_stock and any(ch["problems"] for ch in checks):
        raise StockCheck(checks)
    settings = stock_svc.get_settings()
    rule = settings["pack_rounding"]

    # stores in scope, older→newer, with an RDC (needed for the central pool)
    _mbq_ready()
    listed = store_svc.list_stores()
    picked = _scoped_stores(scope, stores, rdcs, listed=listed)
    store_rdc = {s["st_cd"]: str(s["rdc"]).strip() for s in picked}
    store_prio = {s["st_cd"]: s["priority"] for s in picked}
    scoped = set(store_rdc)
    if not scoped:
        raise ValueError(f"No stores in scope '{scope}'" + (" for the stores / RDCs picked" if stores or rdcs else "")
                         + ". Add stores on the FA & CONS Store Master first.")
    mc_pick = {m.upper() for m in (maj_cats or [])}
    # FA & CONS Store Master (user 2026-11-30): a stream goes to a store only when it is ACT there
    # and, for CONS, the store is opened or opens within its CONS days
    may = {(strm, s["st_cd"]): bool(s.get(f"{strm.lower()}_ok")) for s in picked for strm in streams}

    with data_engine.connect() as c:
        mbq_rows = c.execute(text(f"""
            SELECT stream, st_cd, ref_art, mbq_q, maj_cat, ref_art_desc
            FROM {MBQ} WHERE UPPER(ISNULL(source_type,'CENTRAL'))='CENTRAL' AND ISNULL(is_active,1)=1 AND stream IN ({", ".join("'" + s + "'" for s in streams)})""")).mappings().all()
        store_stock = _latest_map(c, STOCK, "st_cd", "store_stk_ttl", streams)
        pool = _latest_map(c, MSA, "rdc", "dc_stk_ttl", streams)
        packs = _pack_map(c, [r["ref_art"] for r in mbq_rows])
        pend_store, pend_rdc = open_pending(c, streams)

    # the pool less what is promised from it and not yet delivered (FC-01)
    for k, b in pend_rdc.items():
        if k in pool:
            pool[k] = max(pool[k] - b, 0.0)

    # only stores in scope (+ the MAJ_CATs picked) that may get the line's stream; order by priority (older first)
    work = [r for r in mbq_rows if r["st_cd"] in scoped and may.get((r["stream"], r["st_cd"]))
            and (not mc_pick or str(r["maj_cat"] or "(blank)").upper() in mc_pick)]
    work.sort(key=lambda r: (store_prio.get(r["st_cd"], 1e9), str(r["ref_art"])))
    left_out = _left_out(listed, picked, mbq_rows, streams, scope, stores, rdcs, mc_pick)

    out_rows: List[Dict[str, Any]] = []
    for r in work:
        st, ref, strm = r["st_cd"], str(r["ref_art"]).strip(), r["stream"]
        rdc = store_rdc.get(st, "")
        mbq = float(r["mbq_q"] or 0)
        stk = store_stock.get((strm, st, ref), 0.0)
        pend = pend_store.get((strm, st, ref), 0.0)
        required = max(mbq - stk - pend, 0.0)
        pack = packs.get(ref, 1)
        pkey = (strm, rdc, ref)
        remaining = pool.get(pkey, 0.0)
        qty = _round_packs(required, remaining, pack, rule)
        if qty > 0:
            pool[pkey] = remaining - qty
        out_rows.append({"stream": strm, "st_cd": st, "rdc": rdc, "ref_art": ref,
                         "ref_art_desc": r["ref_art_desc"], "maj_cat": r["maj_cat"],
                         "priority": store_prio.get(st), "mbq": mbq, "store_stock": stk,
                         "open_pending": pend, "required": required, "pack_sz": pack, "alloc_qty": qty})

    shipped = [r for r in out_rows if r["alloc_qty"] > 0]       # already in priority order
    n_units = sum(r["alloc_qty"] for r in shipped)

    # B.2 — ref → actual article split (max-qty-first on warehouse stock), drawing down a
    # shared per-(rdc, article) pool across stores in the same priority order.
    with data_engine.connect() as c:
        members = _member_articles(c, [r["ref_art"] for r in shipped])
        art_slocs = _active_msa_slocs(c, streams)
        all_arts = [m["article"] for lst in members.values() for m in lst]
        artstk = _article_stock(c, all_arts, streams, art_slocs)
    used: Dict[tuple, float] = {}
    n_art_units = 0.0
    # article stock already promised to OPEN pending lines is not free to split again
    with data_engine.connect() as c:
        for _st, _sc, rdc_, _ref, art_, bal in pend_svc.central_open(c, streams):   # central pending (step 2)
            if not art_:
                continue
            k = (str(rdc_ or "").strip(), str(art_).strip())
            used[k] = used.get(k, 0.0) + max(float(bal or 0), 0.0)
    order = {s: settings.get(f"split_order_{s}", "STOCK_DESC") for s in VALID_STREAM}
    runs = ", ".join(f"{ch['stream']} #{ch['sequence_id']}" for ch in checks if ch.get("sequence_id"))
    selection = {"store_scope": scope, "stores": stores, "maj_cats": maj_cats, "rdcs": rdcs,
                 "split_order": {s: order[s] for s in streams},
                 "stock": [{k: ch.get(k) for k in ("stream", "sequence_id", "store_date", "age_days", "problems")}
                           for ch in checks],
                 "ran_with_stock_warning": bool(any(ch["problems"] for ch in checks)),
                 # the stores the Store Master rule kept out of this run (store × stream, with why)
                 "cons_days_before_open": settings.get("cons_days_before_open"),
                 "left_out": left_out[:1000], "left_out_count": len(left_out)}
    pend_used = sum(min(r["open_pending"], max(r["mbq"] - r["store_stock"], 0.0)) for r in out_rows)

    with data_engine.begin() as c:
        sid = c.execute(text(f"""
            INSERT INTO {SESS} (stream, store_scope, run_date, n_stores, n_ref, n_units, created_by, status,
                                stock_runs, selection, rounding, pend_deducted)
            OUTPUT INSERTED.id
            VALUES (:s,:sc,:d,:ns,:nr,:nu,:u,'DRAFT',:runs,:sel,:rnd,:pd)"""),
            {"s": (stream or "ALL").upper(), "sc": scope, "d": run_date or date.today().isoformat(),
             "ns": len({r["st_cd"] for r in shipped}), "nr": len(shipped), "nu": n_units, "u": user,
             "runs": runs, "sel": json.dumps(selection), "rnd": rule, "pd": pend_used}).scalar()
        for r in shipped:
            ref_id = c.execute(text(f"""
                INSERT INTO {REF} (session_id, stream, st_cd, rdc, ref_art, ref_art_desc, maj_cat,
                                   source_type, priority, mbq, store_stock, required, pack_sz, alloc_qty, open_pending)
                OUTPUT INSERTED.id
                VALUES (:sid,:st,:sc,:rdc,:ra,:desc,:mc,'CENTRAL',:pr,:mbq,:stk,:req,:pk,:q,:op)"""),
                {"sid": sid, "st": r["stream"], "sc": r["st_cd"], "rdc": r["rdc"], "ra": r["ref_art"],
                 "desc": r["ref_art_desc"], "mc": r["maj_cat"], "pr": r["priority"], "mbq": r["mbq"],
                 "stk": r["store_stock"], "req": r["required"], "pk": r["pack_sz"], "q": r["alloc_qty"],
                 "op": r["open_pending"]}).scalar()
            # split alloc_qty across member articles in the stream's order (SN 201):
            # STOCK_DESC = most warehouse stock first (FA), STOCK_ASC = least first (CONS)
            rdc, rem = r["rdc"], r["alloc_qty"]
            rule_s = order.get(r["stream"], "STOCK_DESC")
            avail = sorted(
                ({"art": m["article"], "sz": m["sz"], "clr": m["clr"],
                  "av": max(artstk.get((rdc, m["article"]), 0.0) - used.get((rdc, m["article"]), 0.0), 0.0)}
                 for m in members.get(r["ref_art"], [])),
                key=lambda x: (x["av"] if rule_s == "STOCK_ASC" else -x["av"], x["art"]))
            for a, take in whole_split(rem, avail):
                c.execute(text(f"""
                    INSERT INTO {ART} (session_id, ref_id, st_cd, ref_art, article_number, sz, clr, qty, split_rule)
                    VALUES (:sid,:rid,:st,:ra,:art,:sz,:clr,:q,:rule)"""),
                    {"sid": sid, "rid": ref_id, "st": r["st_cd"], "ra": r["ref_art"], "art": a["art"],
                     "sz": a["sz"], "clr": a["clr"], "q": take, "rule": rule_s})
                used[(rdc, a["art"])] = used.get((rdc, a["art"]), 0.0) + take
                n_art_units += take
    logger.info(f"[facons-alloc] session {sid}: {len(shipped)} ref rows, {n_units} units, {n_art_units} article units")
    return {"session_id": int(sid), "stream": (stream or "ALL").upper(), "store_scope": scope,
            "stores": len({r["st_cd"] for r in shipped}), "ref_rows": len(shipped),
            "considered": len(out_rows), "units": n_units, "article_units": n_art_units,
            "unsplit": round(n_units - n_art_units, 3), "pend_deducted": pend_used,
            "rounding": rule, "stock_runs": runs, "stock": checks,
            "left_out": left_out, "left_out_count": len(left_out)}


def _selection(raw, full: bool = False) -> Optional[Dict[str, Any]]:
    """A session's stored selection. The list sends it without the left-out stores (up to 1,000 rows each, 50
    sessions on every page open — 2026-11-30 speed review); the Left out window asks for them (left_out)."""
    if not raw:
        return None
    sel = json.loads(raw)
    if not full:
        sel.pop("left_out", None)
    return sel


def list_sessions(limit: int = 50) -> List[Dict[str, Any]]:
    ensure_once()
    with data_engine.connect() as c:
        rows = c.execute(text(
            f"SELECT TOP {int(limit)} id, stream, store_scope, run_date, n_stores, n_ref, n_units, "
            f"status, created_by, created_at, stock_runs, selection, rounding, pend_deducted, submitted_by, "
            f"submitted_at, decided_by, decided_at, decision_note, approved_at "
            f"FROM {SESS} WITH (NOLOCK) ORDER BY created_at DESC, id DESC")).mappings().all()
    iso = lambda v: v.isoformat() if v else None   # noqa: E731
    return [{"id": r["id"], "stream": r["stream"], "store_scope": r["store_scope"],
             "run_date": iso(r["run_date"]), "n_stores": r["n_stores"], "n_ref": r["n_ref"], "n_units": r["n_units"],
             "status": r["status"], "created_by": r["created_by"], "created_at": iso(r["created_at"]),
             "stock_runs": r["stock_runs"], "selection": _selection(r["selection"]),
             "rounding": r["rounding"], "pend_deducted": r["pend_deducted"],
             "submitted_by": r["submitted_by"], "submitted_at": iso(r["submitted_at"]),
             "decided_by": r["decided_by"], "decided_at": iso(r["decided_at"]),
             "decision_note": r["decision_note"], "approved_at": iso(r["approved_at"])} for r in rows]


def left_out(session_id: int) -> Dict[str, Any]:
    """The store × stream a session's run left out (Store Master rule), for the Left out window."""
    ensure_once()
    with data_engine.connect() as c:
        raw = c.execute(text(f"SELECT selection FROM {SESS} WITH (NOLOCK) WHERE id = :s"), {"s": int(session_id)}).scalar()
    sel = _selection(raw, full=True) or {}
    return {"session_id": int(session_id), "left_out": sel.get("left_out") or [],
            "left_out_count": sel.get("left_out_count", 0), "cons_days_before_open": sel.get("cons_days_before_open")}


def _session(conn, session_id: int) -> Dict[str, Any]:
    r = conn.execute(text(f"SELECT id, stream, status, created_by, created_at FROM {SESS} WHERE id=:s"),
                     {"s": int(session_id)}).mappings().first()
    if not r:
        raise ValueError(f"Allocation session {session_id} not found.")
    return dict(r)


# a session still open: its split can change, it can be cancelled, manual-add requests can join it.
# REJECTED is closed like CANCELLED (user 2026-11-30) — its stock picture is old; run the allocation again.
EDITABLE = ("DRAFT", "SUBMITTED")
CLOSED_TEXT = {"REJECTED": ("was rejected", "Run the allocation again to send these stores."),
               "CANCELLED": ("was cancelled", "Run the allocation again to send these stores."),
               "APPROVED": ("is already approved", "Its lines are in Pending Allocation.")}


def label(session_id) -> str:
    """How a session is named to people: FACONS-<n>, the SESSION_ID its lines carry in Pending Allocation."""
    return f"FACONS-{int(session_id)}"


def closed_text(session_id: int, status: str, doing: str) -> str:
    """Plain refusal for a session that is no longer open."""
    was, nxt = CLOSED_TEXT.get(status, (f"is {status}", ""))
    return f"Session {label(session_id)} {was}, so it is closed and cannot {doing}. {nxt}".strip()


def split_problems(conn, session_id: int) -> List[Dict[str, Any]]:
    """Ref lines whose actual-article split does not add up to the line (FC-10)."""
    rows = conn.execute(text(
        f"SELECT r.id, r.st_cd, r.ref_art, r.alloc_qty, ISNULL(SUM(a.qty),0) art_qty FROM {REF} r "
        f"LEFT JOIN {ART} a ON a.session_id=r.session_id AND a.ref_id=r.id WHERE r.session_id=:s GROUP BY r.id, r.st_cd, r.ref_art, r.alloc_qty "
        f"HAVING ABS(r.alloc_qty - ISNULL(SUM(a.qty),0)) > 0.0005"), {"s": int(session_id)}).mappings().all()
    return [dict(r) for r in rows]


def submit_session(session_id: int, user: Optional[str] = None) -> Dict[str, Any]:
    """DRAFT → SUBMITTED (for approval). Every ref line must be split into actual articles that add
    up to it. A rejected session is closed (2026-11-30) — run the allocation again."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    with data_engine.begin() as c:
        s = _session(c, session_id)
        if s["status"] == "SUBMITTED":
            raise ValueError(f"Session {label(session_id)} is already submitted — only a draft session can be submitted.")
        if s["status"] != "DRAFT":
            raise ValueError(closed_text(session_id, s["status"], "be submitted"))
        bad = split_problems(c, session_id)
        if bad:
            ex = ", ".join(f"{b['st_cd']}/{b['ref_art']} ({pend_svc.qty_text(b['art_qty'])} of {pend_svc.qty_text(b['alloc_qty'])})" for b in bad[:5])
            raise ValueError(f"{len(bad)} line(s) are not fully split into actual articles — fix them with Articles "
                             f"first: {ex}{' …' if len(bad) > 5 else ''}")
        n = c.execute(text(f"SELECT COUNT(*) FROM {REF} WHERE session_id=:s AND alloc_qty>0"), {"s": int(session_id)}).scalar()
        if not n:
            raise ValueError(f"Session {label(session_id)} allocated nothing — nothing to submit.")
        c.execute(text(f"UPDATE {SESS} SET status='SUBMITTED', submitted_by=:u, submitted_at=SYSDATETIME(), "
                       f"decided_by=NULL, decided_at=NULL, decision_note=NULL WHERE id=:s"), {"u": user, "s": int(session_id)})
        pend_svc._log(c, "SUBMIT", session_id=int(session_id), stream=s["stream"] if s["stream"] in VALID_STREAM else None,
                      user=user, remarks=f"session {label(session_id)} sent for approval")
    return {"session_id": int(session_id), "status": "SUBMITTED"}


OWN_MARK = "holds Approve session"        # in the decision note of a session its own maker approved (bell + list)


def decide_session(session_id: int, decision: str, note: Optional[str], user: Optional[str],
                   is_admin: bool = False, allow_own: bool = False) -> Dict[str, Any]:
    """Approve (the lines move to Pending) or reject a SUBMITTED session; rejecting needs a note.
    Own session: refused unless admin (rule 5) or allow_own — the page passes it for anyone with Allocation › Approve
    session (user 2026-12-01 "same approve allocation if have access as like own mbq", rule 4): the note then says so and
    every Admin / Super Admin is told (bell + mail)."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    d = (decision or "").strip().upper()
    if d not in ("APPROVE", "REJECT"):
        raise ValueError("decision must be APPROVE or REJECT")
    with data_engine.connect() as c:
        s = _session(c, session_id)
        if s["status"] != "SUBMITTED":
            raise ValueError(f"Session {label(session_id)} is {s['status']} — only a submitted session can be decided.")
        maker = c.execute(text(f"SELECT ISNULL(submitted_by, created_by) FROM {SESS} WHERE id=:s"), {"s": int(session_id)}).scalar()
        # (manual-add requests no longer hold an approval: their page was removed 2026-11-30 — manual adds are
        #  Pending Allocation › Manual Entry — so nobody could decide one; the live table held none)
    if d == "REJECT":
        n = (note or "").strip()
        if len(n) < 5:
            raise ValueError("Give a note for the maker (at least 5 characters).")
        with data_engine.begin() as c:
            c.execute(text(f"UPDATE {SESS} SET status='REJECTED', decided_by=:u, decided_at=SYSDATETIME(), "
                           f"decision_note=:n WHERE id=:s"), {"u": user, "n": n[:500], "s": int(session_id)})
            pend_svc._log(c, "REJECT", session_id=int(session_id), user=user, remarks=n[:500])
        return {"session_id": int(session_id), "status": "REJECTED"}
    own = bool(maker and user and str(maker).strip().lower() == str(user).strip().lower())
    if own and not (is_admin or allow_own):
        raise ValueError("You made this session — someone else with the Approve right has to approve it.")
    res = pend_svc.approve_session(int(session_id), user=user)       # lines → Pending (overlap-checked)
    n = (note or "").strip()
    if own and not is_admin:                                          # an approver's own session: said in the note
        n = f"{n} · own session — {user} {OWN_MARK}".strip(" ·")
    with data_engine.begin() as c:
        c.execute(text(f"UPDATE {SESS} SET status='APPROVED', decided_by=:u, decided_at=SYSDATETIME(), "
                       f"approved_at=SYSDATETIME(), decision_note=:n WHERE id=:s"),
                  {"u": user, "n": n[:500] or None, "s": int(session_id)})
    if own and not is_admin:
        _notify_admins_own(int(session_id), user, res)
    return {"session_id": int(session_id), "status": "APPROVED", "own": own, **res}


def _notify_admins_own(session_id: int, user: Optional[str], res: Dict[str, Any]) -> None:
    """Mail every Admin / Super Admin that a maker approved their own session (rule 4; the MBQ helper does the sending)."""
    import threading

    def go():
        try:
            from app.services import facons_mbq_service as mbq
            from app.services import get_data_notify as gdn
            to = mbq._admin_emails()
            if not to:
                return
            what = f"{res.get('lines', 0)} line(s) moved to Pending Allocation" + (f" (Operations log #{res['op_id']})" if res.get("op_id") else "")
            subj = f"ARS FA & CONS: {label(session_id)} approved by its own maker {user}"
            lines = [f"{user} holds Allocation › Approve session and approved their own session {label(session_id)}: {what}.",
                     "See FA & CONS › Allocation, or Pending Allocation › Operations log (revert there if needed)."]
            status, why = gdn.deliver(to, subj, "\n".join(lines), "<p>" + "<br>".join(lines) + "</p>")
            logger.info(f"[facons] {label(session_id)} own-approval mail: {status}{' — ' + why if why else ''}")
        except Exception as e:
            logger.warning(f"[facons] {label(session_id)} own-approval mail failed: {e}")
    threading.Thread(target=go, daemon=True).start()


def own_approval_bell_items(days: int = 3) -> List[Dict[str, Any]]:
    """The header bell for Admin / Super Admin: sessions their own maker approved in the last `days` days (rule 4)."""
    ensure_once()
    with data_engine.connect() as c:
        rows = c.execute(text(
            f"SELECT id, decided_by, decided_at, n_ref, n_units FROM {SESS} WHERE status='APPROVED' AND decision_note LIKE :m "
            f"AND decided_at >= DATEADD(day, -:d, SYSDATETIME()) ORDER BY id DESC"),
            {"m": f"%{OWN_MARK}%", "d": int(days)}).mappings().all()
    return [{"ID": f"facons-alloc-own-{r['id']}", "KIND": "notice",
             "TITLE": f"{label(r['id'])} approved by its own maker {r['decided_by']}",
             "MESSAGE": f"{r['n_ref'] or 0} ref line(s), {round(float(r['n_units'] or 0)):,} units moved to Pending Allocation",
             "AT": str(r["decided_at"])[:16], "LINK": "/fa-cons/allocation",
             "MODULE": "FA_CONS", "MODULE_NAME": "FA & CONS"} for r in rows]


def cancel_session(session_id: int, reason: Optional[str], user: Optional[str]) -> Dict[str, Any]:
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    r = (reason or "").strip()
    if len(r) < 5:
        raise ValueError("Give a reason (at least 5 characters).")
    with data_engine.begin() as c:
        s = _session(c, session_id)
        if s["status"] not in EDITABLE:
            raise ValueError(closed_text(session_id, s["status"], "be cancelled"))
        c.execute(text(f"UPDATE {SESS} SET status='CANCELLED', decided_by=:u, decided_at=SYSDATETIME(), "
                       f"decision_note=:n WHERE id=:s"), {"u": user, "n": r[:500], "s": int(session_id)})
        pend_svc._log(c, "CANCEL", session_id=int(session_id), user=user, remarks=r[:500])
    return {"session_id": int(session_id), "status": "CANCELLED"}


def rdc_summary(session_id: int) -> List[Dict[str, Any]]:
    """Reference → RDC-wise view of a session (meeting point 8, SN 205): per RDC × ref
    article the stores, units allocated and how they split into actual articles."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    with data_engine.connect() as c:
        rows = c.execute(text(
            f"WITH a AS (SELECT r2.rdc, r2.ref_art, COUNT(DISTINCT a.article_number) articles, ISNULL(SUM(a.qty),0) article_qty "
            f"           FROM {ART} a WITH (NOLOCK) JOIN {REF} r2 WITH (NOLOCK) ON r2.id=a.ref_id AND r2.session_id=:s "
            f"           WHERE a.session_id=:s GROUP BY r2.rdc, r2.ref_art) "
            f"SELECT r.stream, r.rdc, r.ref_art, MAX(r.ref_art_desc) ref_art_desc, MAX(r.maj_cat) maj_cat, "
            f"COUNT(DISTINCT r.st_cd) stores, SUM(r.required) required, SUM(r.alloc_qty) alloc_qty, "
            f"SUM(ISNULL(r.open_pending,0)) open_pending, MAX(ISNULL(a.articles,0)) articles, MAX(ISNULL(a.article_qty,0)) article_qty "
            f"FROM {REF} r WITH (NOLOCK) LEFT JOIN a ON a.rdc=r.rdc AND a.ref_art=r.ref_art "
            f"WHERE r.session_id=:s GROUP BY r.stream, r.rdc, r.ref_art "
            f"ORDER BY r.rdc, SUM(r.alloc_qty) DESC"), {"s": int(session_id)}).mappings().all()
    return [dict(r) for r in rows]


def get_ref_rows(session_id: int, limit: int = 5000) -> List[Dict[str, Any]]:
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    with data_engine.connect() as c:
        rows = c.execute(text(
            f"SELECT r.id, r.stream, r.st_cd, r.rdc, r.ref_art, r.ref_art_desc, r.maj_cat, r.priority, "
            f"r.mbq, r.store_stock, ISNULL(r.open_pending,0) open_pending, r.required, r.pack_sz, r.alloc_qty, "
            f"ISNULL(a.article_qty, 0) AS article_qty, ISNULL(a.n_articles, 0) AS n_articles, a.manual AS manual "
            f"FROM {REF} r WITH (NOLOCK) "
            f"LEFT JOIN (SELECT ref_id, SUM(qty) article_qty, COUNT(*) n_articles, MAX(CAST(manual_override AS INT)) manual "
            f"           FROM {ART} WITH (NOLOCK) WHERE session_id=:s GROUP BY ref_id) a ON a.ref_id = r.id "
            f"WHERE r.session_id=:s ORDER BY r.priority, r.st_cd, r.ref_art"),
            {"s": session_id}).mappings().all()
    return [{**dict(r), "manual": bool(r["manual"])} for r in rows]


def article_suggestions(session_id: int, ref_id: int) -> Dict[str, Any]:
    """For the manual-override modal: the ref line + its member articles with warehouse
    stock and the currently-allocated qty (auto split or a prior override)."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    with data_engine.connect() as c:
        ref = c.execute(text(
            f"SELECT id, stream, st_cd, rdc, ref_art, ref_art_desc, alloc_qty FROM {REF} "
            f"WHERE id=:i AND session_id=:s"), {"i": ref_id, "s": session_id}).mappings().first()
        if not ref:
            raise ValueError("ref line not found")
        members = _member_articles(c, [ref["ref_art"]]).get(str(ref["ref_art"]).strip(), [])
        slocs = _active_msa_slocs(c, [ref["stream"]])
        artstk = _article_stock(c, [m["article"] for m in members], [ref["stream"]], slocs)
        cur = {str(a).strip(): float(q or 0) for a, q in c.execute(text(
            f"SELECT article_number, qty FROM {ART} WHERE session_id=:s AND ref_id=:i"),
            {"s": session_id, "i": ref_id}).fetchall()}
    rdc = str(ref["rdc"] or "").strip()
    items = [{"article_number": m["article"], "sz": m["sz"], "clr": m["clr"], "pack": m["pack"],
              "avail_stock": artstk.get((rdc, m["article"]), 0.0), "qty": cur.get(m["article"], 0.0)}
             for m in members]
    items.sort(key=lambda x: -x["avail_stock"])
    return {"ref": {"id": ref["id"], "st_cd": ref["st_cd"], "rdc": rdc, "ref_art": ref["ref_art"],
                    "ref_art_desc": ref["ref_art_desc"], "alloc_qty": float(ref["alloc_qty"] or 0)},
            "items": items}


def save_articles(session_id: int, ref_id: int, items: List[Dict[str, Any]], user: Optional[str] = None) -> Dict[str, Any]:
    """Manual override: replace the article split for one ref line. The articles must be
    the ref's own (VW_MASTER_PRODUCT) and add up to the line's qty (FC-10 / FC-12); only
    a draft or submitted session can change — a submitted one goes back to draft."""
    ensure_once()      # table set-up once per process (2026-11-30 speed review)
    with data_engine.begin() as c:
        ref = c.execute(text(f"SELECT st_cd, ref_art, alloc_qty FROM {REF} WHERE id=:i AND session_id=:s"),
                        {"i": ref_id, "s": session_id}).mappings().first()
        if not ref:
            raise ValueError("ref line not found")
        sess = _session(c, session_id)
        if sess["status"] not in EDITABLE:
            raise ValueError(closed_text(session_id, sess["status"], "change its split"))
        own = {m["article"]: m for m in _member_articles(c, [ref["ref_art"]]).get(str(ref["ref_art"]).strip(), [])}
        want = [(str(it.get("article_number") or "").strip(), float(it.get("qty") or 0)) for it in items]
        want = [(a, q) for a, q in want if q > 0]
        stray = [a for a, _ in want if a not in own]
        if stray:
            raise ValueError(f"Not an article of {ref['ref_art']}: {', '.join(stray[:5])}")
        frac = [f"{a} = {pend_svc.qty_text(q)}" for a, q in want if abs(q - round(q)) > 1e-9]
        if frac:
            raise ValueError(f"Quantities must be whole numbers: {', '.join(frac[:5])}")
        tot = sum(q for _, q in want)
        if abs(tot - float(ref["alloc_qty"] or 0)) > 0.0005:
            raise ValueError(f"The articles add up to {pend_svc.qty_text(tot)}; the line is {pend_svc.qty_text(ref['alloc_qty'])} — "
                             f"they must be equal.")
        c.execute(text(f"DELETE FROM {ART} WHERE session_id=:s AND ref_id=:i"), {"s": session_id, "i": ref_id})
        if sess["status"] == "SUBMITTED":
            c.execute(text(f"UPDATE {SESS} SET status='DRAFT' WHERE id=:s"), {"s": session_id})
            pend_svc._log(c, "SPLIT_EDIT", session_id=int(session_id), user=user,
                          remarks="article split changed while submitted — back to draft, submit again")
        total = 0.0
        for it in items:
            q = float(it.get("qty") or 0)
            if q <= 0:
                continue
            c.execute(text(f"""
                INSERT INTO {ART} (session_id, ref_id, st_cd, ref_art, article_number, sz, clr, qty, split_rule, manual_override)
                VALUES (:sid,:rid,:st,:ra,:art,:sz,:clr,:q,'MANUAL',1)"""),
                {"sid": session_id, "rid": ref_id, "st": ref["st_cd"], "ra": ref["ref_art"],
                 "art": str(it.get("article_number") or "").strip(), "sz": it.get("sz"), "clr": it.get("clr"), "q": q})
            total += q
    return {"ref_id": ref_id, "articles": sum(1 for it in items if float(it.get("qty") or 0) > 0), "total": total}
