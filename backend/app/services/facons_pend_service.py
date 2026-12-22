"""
FA & CONS — Pending Allocation (Phase C).

Since 2026-11-30 (central pending, step 2 — user: "pending allocation can manage this also in central just
like apps and gm"): an approved FA & CONS line lives in the CENTRAL Pending Allocation ledger ARS_PEND_ALC
with ALLOC_TYPE = the stream (FA / CONS), SESSION_ID FACONS-<alloc session> (FACONS-MANUAL-<yyyymmdd> for a manual
add not tied to a session) and the ref article in GEN_ART_NUMBER (the article the plan is made on, as a
clothing line keeps its generic article there). Deliveries (DO upload), closes (Adhoc Close) and the
reports are the central Pending Allocation's; clothing calculations skip these lines (pend_types).
ARS_FACONS_PEND keeps only manual-add REQUESTS (REQUESTED / REJECTED; APPROVED -> central_id) and the old
FA & CONS-only actions (deliver, close, reopen, DO request, BDC file, uploads) answer with where it moved.

Lifecycle (plain terms): an allocation is APPROVED → it becomes pending lines (article
grain) → deliveries (DO) reduce the balance → the line CLOSES when fully delivered (or is
closed by hand). Manual entry adds a line directly. Every action is written to an
operations log stamped with stream + session + user + time.

Since 2026-11-30 every FA & CONS write into central pending is also ONE operation in Pending Allocation ›
Operations log (APPROVE_FACONS for a session, MANUAL_FACONS for approved manual-add requests), revertable
there like APP / GM — see the block before `ensure_tables`.

Persisted: ARS_FACONS_PEND / ARS_FACONS_PEND_OPS. App-owned writes only.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.database.session import data_engine
from app.services.pend_types import FA_CONS_SESSION_PREFIX, require_fa_cons_allowed

PEND = "ARS_FACONS_PEND"
OPS = "ARS_FACONS_PEND_OPS"
ART = "ARS_FACONS_ALLOC_ART"
REF = "ARS_FACONS_ALLOC_REF"
SESS = "ARS_FACONS_ALLOC_SESSION"
VALID_STREAM = ("FA", "CONS")

# -- central pending (step 2) --
CENTRAL = "ARS_PEND_ALC"                  # the central Pending Allocation ledger
FC_PREFIX = FA_CONS_SESSION_PREFIX          # "FACONS-" (was "FC-" until 2026-11-30): every FA & CONS line's SESSION_ID starts with it
SRC_ALLOC, SRC_MANUAL = "FACONS", "FACONS_MANUAL"   # ARS_PEND_ALC.SOURCE
MODE = "FACONS"                           # ARS_PEND_ALC.ALLOC_MODE


def central_code(alloc_session_id) -> str:
    return f"{FC_PREFIX}{int(alloc_session_id)}"


def manual_code() -> str:
    from app.core.ist_time import now_ist
    return f"{FC_PREFIX}MANUAL-{now_ist():%Y%m%d}"


def session_of(code) -> Optional[int]:
    """FACONS-12 -> 12; FACONS-MANUAL-... / anything else -> None."""
    t = str(code or "")
    rest = t[len(FC_PREFIX):]
    return int(rest) if t.startswith(FC_PREFIX) and rest.isdigit() else None


def _types_sql(streams) -> str:
    sp = [x for x in (streams or VALID_STREAM) if x in VALID_STREAM]
    return ", ".join(f"'{x}'" for x in (sp or VALID_STREAM))


def _central_insert(c, *, code: str, stream: str, st_cd: str, rdc: Optional[str], ref_art: str,
                    article: Optional[str], maj_cat: Optional[str], clr: Optional[str], qty: float,
                    source: str, remarks: Optional[str] = None) -> int:
    """One FA & CONS line into the central ledger; returns its ID. Ships from the line's RDC."""
    r = (rdc or "").strip()
    if not r:
        raise ValueError(f"{st_cd} / {ref_art}: no RDC to ship from")
    return int(c.execute(text(f"""
        INSERT INTO {CENTRAL} (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT, GEN_ART_NUMBER, CLR,
                               ALLOC_QTY, ALLOC_MODE, SOURCE, ALLOC_TYPE, REMARKS, APPROVED_AT)
        OUTPUT INSERTED.ID
        VALUES (:code, :rdc, :rdc, :st, :art, :mc, :ref, :clr, :q, :mode, :src, :typ, :rm, SYSDATETIME())"""),
        {"code": code, "rdc": r, "st": st_cd, "art": str(article or ref_art).strip(), "mc": maj_cat,
         "ref": str(ref_art).strip(), "clr": clr, "q": float(qty or 0), "mode": MODE, "src": source,
         "typ": stream, "rm": str(remarks)[:500] if remarks else None}).scalar())


def central_open(conn, streams) -> List[tuple]:
    """Open FA & CONS central lines: (stream, st_cd, ship-from rdc, ref, article, pending) - what is
    promised to a store and not yet delivered. Reads the open-row index only."""
    return [tuple(r) for r in conn.execute(text(f"""
        SELECT UPPER(ALLOC_TYPE), ST_CD, COALESCE(NULLIF(SRC_RDC, ''), RDC), GEN_ART_NUMBER, ARTICLE_NUMBER,
               SUM(PEND_QTY)
        FROM {CENTRAL} WITH (NOLOCK)
        WHERE IS_CLOSED = 0 AND PEND_QTY > 0 AND UPPER(ISNULL(ALLOC_TYPE, '')) IN ({_types_sql(streams)})
        GROUP BY UPPER(ALLOC_TYPE), ST_CD, COALESCE(NULLIF(SRC_RDC, ''), RDC), GEN_ART_NUMBER, ARTICLE_NUMBER""")).fetchall()]


MOVED = {
    "deliver": "record deliveries with Pending Allocation › DO upload",
    "close": "close lines with Pending Allocation › Adhoc Close",
    "reopen": "undo a close in Pending Allocation › Operations log (revert)",
    "do": "make the BDC in Pending Allocation › Generate BDC (type FA or CONS)",
    "edit": "change the line in Pending Allocation",
}


def _moved(what: str):
    raise ValueError("FA & CONS pending is in Pending Allocation now (lines of type FA / CONS, session FACONS-...): "
                     f"{MOVED[what]}.")


def _clean(v: Any) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def qty_text(v: Any) -> str:
    """A quantity for a message: 1000000, 12.5 — never 1e+06."""
    x = float(v or 0)
    return str(int(round(x))) if abs(x - round(x)) < 1e-9 else f"{x:.3f}".rstrip("0").rstrip(".")


# -- Pending Allocation › Operations log (2026-11-30, user: "operation log also manage for each and every thing as
#    like normal process of app and gm") --------------------------------------------------------------------------
# Every FA & CONS write into central pending is one operation there, like APP / GM (APPROVE), 1SZ (APPROVE_1SZ) and
# BIN2BIN (APPROVE_BBA): an approved allocation session (APPROVE_FACONS, key FACONS-<n>) and approved manual-add requests
# (MANUAL_FACONS). BDC, DO upload, Adhoc Close, Manual Entry and BDC close of FA / CONS lines already go through the
# central code and its own operations. Each is written in the same transaction as the lines and can be reverted from
# the Operations log while none of its lines is in a BDC, delivered or closed.
OP_APPROVE = "APPROVE_FACONS"
OP_MANUAL = "MANUAL_FACONS"


def _central_op(c, op_type: str, op_key: str, payload: Dict[str, Any], summary: str, rows: int, qty: float,
                user: Optional[str]) -> int:
    """One row in Pending Allocation › Operations log, inside the caller's transaction (a failure rolls the lines
    back too — nothing goes into Pending without its log row)."""
    from app.services import pend_alc_service as P
    from app.services.sz1_approve_service import NoCommit
    return P.log_operation(NoCommit(c), op_type, op_key, payload, summary=summary, rows_affected=rows,
                           qty_total=qty, created_by=user)


def _type_text(c, where: str, params: Dict[str, Any]) -> tuple:
    """('CONS 33 line(s) / 37470 units', stores, by-type list) of the central lines picked by `where`."""
    by = c.execute(text(f"SELECT UPPER(ALLOC_TYPE), COUNT(*), ISNULL(SUM(ALLOC_QTY), 0) FROM {CENTRAL} "
                        f"WHERE {where} GROUP BY UPPER(ALLOC_TYPE) ORDER BY 1"), params).fetchall()
    stores = c.execute(text(f"SELECT COUNT(DISTINCT ST_CD) FROM {CENTRAL} WHERE {where}"), params).scalar() or 0
    txt = ", ".join(f"{t} {int(n)} line(s) / {qty_text(q)} units" for t, n, q in by)
    return txt, int(stores), [{"type": t, "lines": int(n), "units": float(q)} for t, n, q in by]


def _actioned(c, where: str, params: Dict[str, Any], lock: bool = False) -> List[str]:
    """Why lines picked by `where` cannot be taken out of Pending: in a BDC, delivered, closed."""
    hint = " WITH (UPDLOCK, HOLDLOCK)" if lock else " WITH (NOLOCK)"
    n, bdc, do, closed = c.execute(text(f"""
        SELECT COUNT(*), SUM(CASE WHEN ISNULL(BDC_QTY, 0) > 0 THEN 1 ELSE 0 END),
               SUM(CASE WHEN ISNULL(DO_QTY, 0) > 0 THEN 1 ELSE 0 END), SUM(CASE WHEN IS_CLOSED = 1 THEN 1 ELSE 0 END)
        FROM {CENTRAL}{hint} WHERE {where}"""), params).first()
    out = []
    if bdc:
        out.append(f"{int(bdc)} line(s) are in a BDC — revert that BDC (or close it on the Open BDC Report) first")
    if do:
        out.append(f"{int(do)} line(s) are delivered — revert that DO upload first")
    if closed:
        out.append(f"{int(closed)} line(s) are closed — revert that Adhoc Close first")
    return out


def check_revert_approve(conn, op: Dict[str, Any]) -> List[str]:
    """Operations log › Revert of APPROVE_FACONS: refused while a line is in a BDC, delivered or closed, or when
    the allocation session is no longer APPROVED."""
    p = op.get("payload") or {}
    code, sid = p.get("session_id") or op.get("op_key"), p.get("facons_session_id")
    errs = _actioned(conn, "SESSION_ID = :c AND SOURCE = :src", {"c": code, "src": SRC_ALLOC})
    if sid:
        st = conn.execute(text(f"SELECT status FROM {SESS} WHERE id = :s"), {"s": int(sid)}).scalar()
        if st is not None and st != "APPROVED":
            errs.append(f"FA & CONS session {central_code(sid)} is {st}, not APPROVED")
    return errs


def revert_approve(conn, payload: Dict[str, Any], reverted_by: Optional[str] = None, op_id: Optional[int] = None,
                   note: Optional[str] = None) -> Dict[str, Any]:
    """Undo an FA & CONS session approval in the caller's transaction (revert_operation commits it): the session's
    FACONS-<n> lines leave Pending and the session goes back to SUBMITTED — approve it again, reject or cancel it,
    as if the approval never happened (APP / GM go back to Parked Runs the same way). Raises on any problem so
    nothing is half done. FA / CONS lines never touch the clothing MSA / grids, so no re-sync is needed."""
    code, sid = payload.get("session_id"), payload.get("facons_session_id")
    if not code or not str(code).startswith(FC_PREFIX) or not sid:
        raise ValueError(f"{OP_APPROVE} has no FA & CONS session: {code!r}")
    st = conn.execute(text(f"SELECT status FROM {SESS} WITH (UPDLOCK, HOLDLOCK) WHERE id = :s"), {"s": int(sid)}).scalar()
    if st != "APPROVED":
        raise ValueError(f"FA & CONS session {central_code(sid)} is {st}, not APPROVED — revert refused.")
    where, params = "SESSION_ID = :c AND SOURCE = :src", {"c": code, "src": SRC_ALLOC}
    bad = _actioned(conn, where, params, lock=True)
    if bad:
        raise ValueError("; ".join(bad) + " — revert refused.")
    n, total = conn.execute(text(f"SELECT COUNT(*), ISNULL(SUM(ALLOC_QTY), 0) FROM {CENTRAL} WHERE {where}"), params).first()
    deleted = int(conn.execute(text(f"DELETE FROM {CENTRAL} WHERE {where}"), params).rowcount or 0)
    why = f"approval reverted by {reverted_by or '?'} (Operations log #{op_id})" + (f": {note.strip()}" if (note or "").strip() else "")
    conn.execute(text(f"UPDATE {SESS} SET status = 'SUBMITTED', decided_by = NULL, decided_at = NULL, approved_at = NULL, "
                      f"decision_note = :n WHERE id = :s"), {"n": why[:500], "s": int(sid)})
    _log(conn, "REVERT_APPROVE", session_id=int(sid), qty=float(total or 0), user=reverted_by,
         remarks=f"{deleted} line(s) of {code} taken out of Pending Allocation (Operations log #{op_id}); session back to SUBMITTED")
    sib = conn.execute(text(f"""
        UPDATE {_ops_table()} SET REVERTED_AT = GETDATE(), REVERTED_BY = ISNULL(REVERTED_BY, 'system'),
               REVERT_NOTE = ISNULL(REVERT_NOTE, 'auto-cleared: sibling {OP_APPROVE} reverted')
         WHERE OP_TYPE = '{OP_APPROVE}' AND OP_KEY = :c AND REVERTED_AT IS NULL AND OP_ID <> ISNULL(:op, -1)"""),
        {"c": code, "op": op_id})
    return {"_skip_post_bootstrap": True, "pend_alc_rows_deleted": deleted, "lines_in_session": int(n or 0),
            "facons_session_id": int(sid), "facons_session_status": "SUBMITTED",
            "sibling_ops_cleared": int(sib.rowcount or 0)}


def check_revert_manual(conn, op: Dict[str, Any]) -> List[str]:
    """Operations log › Revert of MANUAL_FACONS: refused while a line is in a BDC, delivered or closed."""
    ids = [int(i) for i in (op.get("payload") or {}).get("inserted_ids") or []]
    if not ids:
        return ["this operation lists no lines"]
    return _actioned(conn, f"ID IN ({','.join(map(str, ids))})", {})


def revert_manual(conn, payload: Dict[str, Any], reverted_by: Optional[str] = None, op_id: Optional[int] = None,
                  note: Optional[str] = None) -> Dict[str, Any]:
    """Undo approved manual-add requests: their lines leave Pending and the requests wait again (REQUESTED) for
    someone to approve or reject, as if the approval never happened. Same transaction rules as revert_approve."""
    ids = [int(i) for i in payload.get("inserted_ids") or []]
    reqs = [int(i) for i in payload.get("request_ids") or []]
    if not ids:
        raise ValueError(f"{OP_MANUAL} lists no lines — nothing to revert.")
    where = f"ID IN ({','.join(map(str, ids))})"
    bad = _actioned(conn, where, {}, lock=True)
    if bad:
        raise ValueError("; ".join(bad) + " — revert refused.")
    total = conn.execute(text(f"SELECT ISNULL(SUM(ALLOC_QTY), 0) FROM {CENTRAL} WHERE {where}")).scalar()
    deleted = int(conn.execute(text(f"DELETE FROM {CENTRAL} WHERE {where}")).rowcount or 0)
    back = 0
    if reqs:
        why = f"approval reverted by {reverted_by or '?'} (Operations log #{op_id})" + (f": {note.strip()}" if (note or "").strip() else "")
        back = int(conn.execute(text(
            f"UPDATE {PEND} SET status = 'REQUESTED', decided_by = NULL, decided_at = NULL, central_id = NULL, "
            f"decision_note = :n, updated_at = SYSDATETIME() WHERE id IN ({','.join(map(str, reqs))}) AND status = 'APPROVED'"),
            {"n": why[:500]}).rowcount or 0)
        for r in reqs:
            _log(conn, "REVERT_REQ", pend_id=r, user=reverted_by,
                 remarks=f"request #{r} back to waiting — its line left Pending Allocation (Operations log #{op_id})")
    return {"_skip_post_bootstrap": True, "pend_alc_rows_deleted": deleted, "units": float(total or 0),
            "requests_waiting_again": back}


def _ops_table() -> str:
    from app.services import pend_alc_service as P
    return P.OPERATIONS_TABLE


def ensure_tables() -> None:
    ddl = [
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{PEND}')
        CREATE TABLE {PEND} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            source NVARCHAR(10) NOT NULL DEFAULT 'alloc',   -- alloc | manual
            alloc_session_id INT NULL,
            stream NVARCHAR(10) NOT NULL,
            st_cd NVARCHAR(20) NOT NULL,
            rdc NVARCHAR(20) NULL,
            ref_art NVARCHAR(30) NOT NULL,
            article_number NVARCHAR(30) NULL,
            sz NVARCHAR(20) NULL,
            clr NVARCHAR(20) NULL,
            qty FLOAT NOT NULL DEFAULT 0,
            delivered FLOAT NOT NULL DEFAULT 0,
            status NVARCHAR(12) NOT NULL DEFAULT 'OPEN',     -- OPEN | CLOSED
            reason NVARCHAR(500) NULL,
            created_by NVARCHAR(100) NULL,
            created_at DATETIME NOT NULL DEFAULT GETDATE(),
            updated_at DATETIME NOT NULL DEFAULT GETDATE(),
            CONSTRAINT CK_FACONS_PEND_stream CHECK (stream IN ('FA','CONS'))
        );""",
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{OPS}')
        CREATE TABLE {OPS} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            pend_id INT NULL,
            alloc_session_id INT NULL,
            stream NVARCHAR(10) NULL,
            st_cd NVARCHAR(20) NULL,
            ref_art NVARCHAR(30) NULL,
            article_number NVARCHAR(30) NULL,
            action NVARCHAR(16) NOT NULL,    -- APPROVE | MANUAL_ADD | DELIVER | CLOSE | REOPEN
            qty FLOAT NULL,
            remarks NVARCHAR(500) NULL,
            changed_by NVARCHAR(100) NULL,
            changed_at DATETIME NOT NULL DEFAULT GETDATE()
        );""",
    ]
    idx = [
        f"IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_FACONS_PEND_key') CREATE INDEX IX_FACONS_PEND_key ON {PEND}(stream, status, st_cd);",
        f"IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_FACONS_PEND_OPS_key') CREATE INDEX IX_FACONS_PEND_OPS_key ON {OPS}(changed_at DESC);",
    ]
    with data_engine.begin() as c:
        for s in ddl:
            c.execute(text(s))
        for s in idx:
            c.execute(text(s))
        # DO (Delivery Order) lifecycle — mirrors core pend-alc's DO_NUMBER + DO entry.
        for col, typ in (("do_number", "NVARCHAR(100) NULL"), ("do_generated", "BIT NOT NULL DEFAULT 0"),
                         ("do_generated_at", "DATETIME NULL"), ("do_generated_by", "NVARCHAR(100) NULL"),
                         # 2026-11-20: manual-add requests + DO requests need an approval (SN 207 / 213)
                         ("decided_by", "NVARCHAR(100) NULL"), ("decided_at", "DATETIME NULL"),
                         ("decision_note", "NVARCHAR(500) NULL"),
                         ("do_status", "NVARCHAR(12) NULL"),          # NULL | REQUESTED | APPROVED
                         ("do_qty", "FLOAT NULL"), ("do_requested_by", "NVARCHAR(100) NULL"),
                         ("do_requested_at", "DATETIME NULL"), ("bdc_at", "DATETIME NULL"),
                         ("bdc_by", "NVARCHAR(100) NULL"),
                         # 2026-11-30 step 2: an approved request = a central ARS_PEND_ALC line (its ID)
                         ("central_id", "BIGINT NULL")):
            c.execute(text(f"IF COL_LENGTH('{PEND}','{col}') IS NULL ALTER TABLE {PEND} ADD {col} {typ};"))
        c.execute(text(f"UPDATE {PEND} SET do_status='APPROVED' WHERE do_generated=1 AND do_status IS NULL"))


def _norm_stream(s: str) -> str:
    v = (s or "").strip().upper()
    if v not in VALID_STREAM:
        raise ValueError(f"stream must be FA / CONS, got {s!r}")
    return v


def _log(conn, action, *, pend_id=None, session_id=None, stream=None, st_cd=None,
         ref_art=None, article=None, qty=None, remarks=None, user=None) -> None:
    conn.execute(text(f"""
        INSERT INTO {OPS} (pend_id, alloc_session_id, stream, st_cd, ref_art, article_number, action, qty, remarks, changed_by)
        VALUES (:p,:s,:st,:sc,:ra,:art,:ac,:q,:r,:u)"""),
        {"p": pend_id, "s": session_id, "st": stream, "sc": st_cd, "ra": ref_art,
         "art": article, "ac": action, "q": qty, "r": remarks, "u": user})


def approve_session(alloc_session_id: int, user: Optional[str] = None) -> Dict[str, Any]:
    """Turn an allocation session's ARTICLE lines into CENTRAL pending lines (ARS_PEND_ALC, SESSION_ID
    FACONS-<n>, ALLOC_TYPE = stream, GEN_ART_NUMBER = ref; idempotent per session). Logs one APPROVE op."""
    ensure_tables()
    code = central_code(alloc_session_id)
    with data_engine.begin() as c:
        require_fa_cons_allowed(c)      # the live ALLOC_TYPE rule must take FA / CONS (migration 044)
        done = c.execute(text(f"SELECT COUNT(*) FROM {CENTRAL} WITH (NOLOCK) WHERE SESSION_ID=:c AND SOURCE=:src"),
                         {"c": code, "src": SRC_ALLOC}).scalar()
        if done and int(done) > 0:
            raise ValueError(f"Allocation session {alloc_session_id} is already approved into pending.")
        # FC-01: the run deducted the pending that was OPEN when it ran; a line that went into
        # Pending AFTER the run (another session approved, a manual add) for the same store x ref
        # would be sent twice - refuse, re-run the allocation instead.
        clash = c.execute(text(f"""
            SELECT DISTINCT TOP 6 p.ST_CD, p.GEN_ART_NUMBER, p.SESSION_ID
            FROM {CENTRAL} p WITH (NOLOCK)
            JOIN {REF} r ON r.session_id=:s AND r.st_cd=p.ST_CD AND r.ref_art=p.GEN_ART_NUMBER AND r.alloc_qty>0
                        AND UPPER(r.stream)=UPPER(p.ALLOC_TYPE)
            JOIN {SESS} s ON s.id=:s
            WHERE p.IS_CLOSED=0 AND p.PEND_QTY>0 AND UPPER(ISNULL(p.ALLOC_TYPE,'')) IN ('FA','CONS')
              AND p.APPROVED_AT > s.created_at AND p.SESSION_ID <> :c"""), {"s": alloc_session_id, "c": code}).fetchall()
        if clash:
            ex = ", ".join(f"{a}/{b} ({'session ' + c_ if session_of(c_) else 'manual'})"
                           for a, b, c_ in clash[:5])
            raise ValueError(f"Session {code} would send again what went into Pending after it ran: "
                             f"{ex}{' ...' if len(clash) > 5 else ''}. Cancel it and run the allocation again.")
        n, total, no_rdc = c.execute(text(f"""
            SELECT COUNT(*), ISNULL(SUM(a.qty), 0),
                   MAX(CASE WHEN LTRIM(RTRIM(ISNULL(r.rdc, ''))) = '' THEN a.st_cd + ' / ' + a.ref_art END)
            FROM {ART} a JOIN {REF} r ON r.id = a.ref_id
            WHERE a.session_id = :s AND a.qty > 0"""), {"s": alloc_session_id}).first()
        if not n:
            raise ValueError(f"Allocation session {alloc_session_id} has no article lines to approve.")
        if no_rdc:
            raise ValueError(f"{no_rdc}: no RDC to ship from")
        # every line in ONE statement (2026-11-30: 602 lines one INSERT each took ~30 s on the live database) —
        # the same values _central_insert writes: ships from the ref line's RDC, article (or the ref), ref as GEN_ART
        c.execute(text(f"""
            INSERT INTO {CENTRAL} (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT, GEN_ART_NUMBER, CLR,
                                   ALLOC_QTY, ALLOC_MODE, SOURCE, ALLOC_TYPE, REMARKS, APPROVED_AT)
            SELECT :code, LTRIM(RTRIM(r.rdc)), LTRIM(RTRIM(r.rdc)), a.st_cd,
                   LTRIM(RTRIM(COALESCE(NULLIF(LTRIM(RTRIM(a.article_number)), ''), a.ref_art))), r.maj_cat,
                   LTRIM(RTRIM(a.ref_art)), a.clr, CAST(a.qty AS FLOAT), :mode, :src, UPPER(r.stream), NULL, SYSDATETIME()
            FROM {ART} a JOIN {REF} r ON r.id = a.ref_id
            WHERE a.session_id = :s AND a.qty > 0"""),
            {"code": code, "mode": MODE, "src": SRC_ALLOC, "s": alloc_session_id})
        n, total = int(n), float(total or 0)
        _log(c, "APPROVE", session_id=alloc_session_id, qty=total, user=user,
             remarks=f"approved {n} line(s) from alloc session {alloc_session_id} into Pending Allocation as {code}")
        # Pending Allocation › Operations log, like an APP / GM approve (revertable there)
        txt, stores, by = _type_text(c, "SESSION_ID = :c AND SOURCE = :src", {"c": code, "src": SRC_ALLOC})
        op_id = _central_op(c, OP_APPROVE, code,
                            {"session_id": code, "facons_session_id": int(alloc_session_id), "lines": n, "units": total,
                             "stores": stores, "by_type": by},
                            f"FA & CONS session {code} approved: {txt}, {stores} store(s)",
                            n, total, user)
    return {"alloc_session_id": alloc_session_id, "session": code, "lines": n, "units": total, "op_id": op_id}


REASON_MIN = 5
MBQ_TBL = "ARS_FACONS_MBQ"
STORE_LIST = "ARS_FACONS_STORE_LIST"
ST_MASTER = "Master_ALC_INPUT_ST_MASTER"
MPROD = "VW_MASTER_PRODUCT"


def _need_reason(reason: Optional[str], what: str = "Reason") -> str:
    r = (reason or "").strip()
    if len(r) < REASON_MIN:
        raise ValueError(f"{what} is required (at least {REASON_MIN} characters).")
    return r[:500]


def _ref_articles(conn, ref_art: str) -> Dict[str, Dict[str, Any]]:
    """The actual articles of a reference article (VW_MASTER_PRODUCT)."""
    rows = conn.execute(text(
        f"SELECT CAST(ARTICLE_NUMBER AS NVARCHAR(30)) art, MAX(SZ) sz, MAX(CLR) clr FROM {MPROD} "
        f"WHERE LTRIM(RTRIM(CAST(REF_ART AS NVARCHAR(50))))=:r AND ARTICLE_NUMBER IS NOT NULL "
        f"GROUP BY CAST(ARTICLE_NUMBER AS NVARCHAR(30))"), {"r": str(ref_art).strip()}).fetchall()
    return {str(a).strip(): {"sz": sz, "clr": clr} for a, sz, clr in rows}


def _check_manual(conn, stream: str, st_cd: str, ref_art: str, article_number: Optional[str], qty: Any,
                  session_id: Optional[int] = None) -> Dict[str, Any]:
    """One manual-add line checked (SN 207): the store is on the UPC Store List and in the
    store master, the ref is PLANNED in MBQ for that store and stream, the article is one of
    the ref's own, qty > 0, and a session given is still open (draft / submitted / rejected)."""
    errs: List[str] = []
    strm = (stream or "").strip().upper()
    if strm not in VALID_STREAM:
        errs.append("stream must be FA or CONS")
    st = (st_cd or "").strip().upper()
    ra = (ref_art or "").strip()
    art = (article_number or "").strip()
    try:
        q = float(qty)
    except Exception:
        q = 0.0
        errs.append("qty must be a number")
    if q <= 0 and "qty must be a number" not in errs:
        errs.append("qty must be more than 0")
    rdc = None
    if st:
        from app.services import facons_store_list_service as store_svc
        if STORE_LIST == store_svc.LIST:          # the real Store Master: make sure its ACT / IN columns exist
            store_svc.ensure_tables()
        m = conn.execute(text(f"SELECT RDC FROM {ST_MASTER} WHERE ST_CD=:s"), {"s": st}).first()
        listed = conn.execute(text(f"SELECT CAST(is_active AS INT) FROM {STORE_LIST} WHERE st_cd=:s"), {"s": st}).first()
        if not m:
            errs.append(f"store {st} is not in the store master")
        else:
            rdc = str(m[0] or "").strip() or None
        if not listed:
            errs.append(f"store {st} is not on the FA & CONS Store Master")
        elif not listed[0]:
            # a manual add is the approved exception to the CONS days window, never to an inactive store (2026-11-30)
            errs.append(f"store {st} is set 0 (inactive) on the FA & CONS Store Master")
    else:
        errs.append("store is required")
    sz = clr = None
    if ra and strm in VALID_STREAM and st:
        from app.services import facons_mbq_service as mbq_svc
        if MBQ_TBL == mbq_svc.MBQ:                # inactive MBQ rows do not count (2026-11-30)
            mbq_svc.ensure_once()
        if not conn.execute(text(f"SELECT 1 FROM {MBQ_TBL} WHERE stream=:t AND st_cd=:s AND ref_art=:r "
                                 f"AND ISNULL(is_active,1)=1"),
                            {"t": strm, "s": st, "r": ra}).first():
            errs.append(f"{ra} has no MBQ for {st} in {strm} — only MBQ-planned ref articles can be added")
        arts = _ref_articles(conn, ra)
        if not art:
            errs.append("actual article is required")
        elif art not in arts:
            errs.append(f"{art} is not an article of {ra}")
        else:
            sz, clr = arts[art]["sz"], arts[art]["clr"]
    elif not ra:
        errs.append("ref article is required")
    if session_id:
        s = conn.execute(text(f"SELECT status FROM {SESS} WHERE id=:i"), {"i": int(session_id)}).first()
        if not s:
            errs.append(f"session {central_code(session_id)} not found")
        elif s[0] not in ("DRAFT", "SUBMITTED"):          # REJECTED is closed too (2026-11-30)
            errs.append(f"session {central_code(session_id)} is {s[0]} — requests go only on an open (draft / submitted) session")
    return {"stream": strm, "st_cd": st, "rdc": rdc, "ref_art": ra, "article_number": art, "sz": sz, "clr": clr,
            "qty": q, "session_id": int(session_id) if session_id else None, "errors": errs}


def add_manual(stream: str, st_cd: str, ref_art: str, qty: Any, article_number: Optional[str] = None,
               sz: Optional[str] = None, clr: Optional[str] = None, rdc: Optional[str] = None,
               reason: Optional[str] = None, user: Optional[str] = None,
               session_id: Optional[int] = None) -> Dict[str, Any]:
    """Manual addition = a REQUEST (SN 207): checked, then waits for someone with the Approve
    right on Pending Alloc; approved → an OPEN pending line. Tied to an open allocation session
    it holds that session's approval until decided (SN 214). Reason mandatory."""
    ensure_tables()
    rsn = _need_reason(reason)
    with data_engine.begin() as c:
        ln = _check_manual(c, stream, st_cd, ref_art, article_number, qty, session_id)
        if ln["errors"]:
            raise ValueError("; ".join(ln["errors"]))
        pid = c.execute(text(f"""
            INSERT INTO {PEND} (source, alloc_session_id, stream, st_cd, rdc, ref_art, article_number, sz, clr, qty,
                                status, reason, created_by)
            OUTPUT INSERTED.id
            VALUES ('manual',:sid,:st,:sc,:rdc,:ra,:art,:sz,:clr,:q,'REQUESTED',:rsn,:u)"""),
            {"sid": ln["session_id"], "st": ln["stream"], "sc": ln["st_cd"], "rdc": ln["rdc"], "ra": ln["ref_art"],
             "art": ln["article_number"], "sz": ln["sz"], "clr": ln["clr"], "q": ln["qty"], "rsn": rsn, "u": user}).scalar()
        _log(c, "MANUAL_REQ", pend_id=pid, session_id=ln["session_id"], stream=ln["stream"], st_cd=ln["st_cd"],
             ref_art=ln["ref_art"], article=ln["article_number"], qty=ln["qty"], remarks=rsn, user=user)
    return {"id": int(pid), "st_cd": ln["st_cd"], "ref_art": ln["ref_art"], "qty": ln["qty"], "status": "REQUESTED"}


def upload_manual(rows: List[Dict[str, Any]], commit: bool, user: Optional[str] = None,
                  session_id: Optional[int] = None) -> Dict[str, Any]:
    """Uploader for manual additions (SN 207): columns STREAM, ST_CD, REF_ART, ARTICLE_NUMBER,
    QTY, REASON (+ SESSION). Preview checks every row; commit writes them all as requests only
    when no row has an error."""
    ensure_tables()
    out = []
    with data_engine.connect() as c:
        for i, r in enumerate(rows, start=2):
            g = {str(k).strip().upper().replace(" ", "_"): v for k, v in r.items()}
            sid = g.get("SESSION") or g.get("SESSION_ID") or session_id
            try:
                sid = int(float(sid)) if sid not in (None, "") else None
            except Exception:
                sid = None
            ln = _check_manual(c, g.get("STREAM"), g.get("ST_CD"), str(g.get("REF_ART") or ""),
                               str(g.get("ARTICLE_NUMBER") or g.get("ARTICLE") or ""), g.get("QTY"), sid)
            rsn = str(g.get("REASON") or "").strip()
            if len(rsn) < REASON_MIN:
                ln["errors"].append(f"REASON needs at least {REASON_MIN} characters")
            ln.update(row=i, reason=rsn)
            out.append(ln)
    bad = [x for x in out if x["errors"]]
    if commit and not bad and out:
        with data_engine.begin() as c:
            for ln in out:
                pid = c.execute(text(f"""
                    INSERT INTO {PEND} (source, alloc_session_id, stream, st_cd, rdc, ref_art, article_number, sz, clr,
                                        qty, status, reason, created_by)
                    OUTPUT INSERTED.id
                    VALUES ('manual',:sid,:st,:sc,:rdc,:ra,:art,:sz,:clr,:q,'REQUESTED',:rsn,:u)"""),
                    {"sid": ln["session_id"], "st": ln["stream"], "sc": ln["st_cd"], "rdc": ln["rdc"],
                     "ra": ln["ref_art"], "art": ln["article_number"], "sz": ln["sz"], "clr": ln["clr"],
                     "q": ln["qty"], "rsn": ln["reason"][:500], "u": user}).scalar()
                _log(c, "MANUAL_REQ", pend_id=pid, session_id=ln["session_id"], stream=ln["stream"],
                     st_cd=ln["st_cd"], ref_art=ln["ref_art"], article=ln["article_number"], qty=ln["qty"],
                     remarks=f"upload: {ln['reason'][:400]}", user=user)
    return {"rows": out, "errors": len(bad), "committed": bool(commit and not bad and out)}


def decide_requests(ids: List[int], decision: str, note: Optional[str], user: Optional[str],
                    is_admin: bool = False) -> Dict[str, Any]:
    """Approve (→ OPEN pending line) or reject manual-add requests. Not your own request
    unless you are an admin; a rejection needs a note."""
    ensure_tables()
    d = (decision or "").strip().upper()
    if d not in ("APPROVE", "REJECT"):
        raise ValueError("decision must be APPROVE or REJECT")
    n = _need_reason(note, "A note") if d == "REJECT" else ((note or "").strip()[:500] or None)
    id_list = ",".join(str(int(i)) for i in ids or [])
    if not id_list:
        raise ValueError("Pick at least one request")
    op_id, cids = None, []
    with data_engine.begin() as c:
        rows = c.execute(text(f"SELECT id, alloc_session_id, stream, st_cd, rdc, ref_art, article_number, clr, qty, "
                              f"reason, created_by FROM {PEND} WHERE id IN ({id_list}) AND status='REQUESTED'")).mappings().all()
        if not rows:
            raise ValueError("None of these lines is a request waiting for a decision.")
        own = [r["id"] for r in rows if not is_admin and user and str(r["created_by"] or "").lower() == user.lower()]
        if own:
            raise ValueError(f"You made request(s) {', '.join(map(str, own[:5]))} — someone else approves them.")
        for r in rows:
            cid = None
            if d == "APPROVE":      # the approved request becomes a central pending line (step 2)
                require_fa_cons_allowed(c)
                mc = c.execute(text(f"SELECT TOP 1 maj_cat FROM {MBQ_TBL} WHERE stream=:t AND st_cd=:s AND ref_art=:r"),
                               {"t": r["stream"], "s": r["st_cd"], "r": r["ref_art"]}).scalar()
                cid = _central_insert(
                    c, code=central_code(r["alloc_session_id"]) if r["alloc_session_id"] else manual_code(),
                    stream=r["stream"], st_cd=r["st_cd"], rdc=r["rdc"], ref_art=r["ref_art"], article=r["article_number"],
                    maj_cat=mc, clr=r["clr"], qty=float(r["qty"] or 0), source=SRC_MANUAL,
                    remarks=f"MANUAL #{r['id']}: {r['reason'] or ''}")
                cids.append(cid)
            c.execute(text(f"UPDATE {PEND} SET status=:s, decided_by=:u, decided_at=SYSDATETIME(), decision_note=:n, "
                           f"central_id=:cid, updated_at=SYSDATETIME() WHERE id=:i"),
                      {"s": "APPROVED" if d == "APPROVE" else "REJECTED", "u": user, "n": n, "i": r["id"], "cid": cid})
            _log(c, "REQ_APPROVE" if d == "APPROVE" else "REQ_REJECT", pend_id=r["id"], session_id=r["alloc_session_id"],
                 stream=r["stream"], st_cd=r["st_cd"], ref_art=r["ref_art"], article=r["article_number"],
                 qty=r["qty"], remarks=n, user=user)
        if cids:        # Pending Allocation › Operations log, like an APP / GM manual upload (revertable there)
            req_ids = [int(r["id"]) for r in rows]
            where = f"ID IN ({','.join(map(str, cids))})"
            txt, stores, by = _type_text(c, where, {})
            total = sum(float(r["qty"] or 0) for r in rows)
            key = f"{FC_PREFIX}REQ-" + ",".join(map(str, req_ids))
            op_id = _central_op(c, OP_MANUAL, key[:100] if len(key) <= 100 else key[:96] + " ...",
                                {"inserted_ids": cids, "request_ids": req_ids,
                                 "sessions": sorted({central_code(r["alloc_session_id"]) if r["alloc_session_id"] else manual_code()
                                                     for r in rows}),
                                 "by_type": by},
                                f"FA & CONS manual add approved: request(s) #{', #'.join(map(str, req_ids[:8]))}"
                                f"{' …' if len(req_ids) > 8 else ''} → {txt}, {stores} store(s)",
                                len(cids), total, user)
    return {"decided": len(rows), "status": "APPROVED" if d == "APPROVE" else "REJECTED", "op_id": op_id}


def deliver(pend_id: int, qty: Any, remarks: Optional[str] = None, user: Optional[str] = None) -> Dict[str, Any]:
    """Record a delivery (DO) against a pending line; auto-CLOSE when fully delivered."""
    _moved("deliver")
    ensure_tables()
    try:
        q = float(qty)
    except Exception:
        raise ValueError("qty must be numeric")
    if q <= 0:
        raise ValueError("delivery qty must be greater than 0")
    with data_engine.begin() as c:
        row = c.execute(text(f"SELECT stream, st_cd, ref_art, article_number, qty, delivered, status FROM {PEND} WHERE id=:i"),
                        {"i": pend_id}).mappings().first()
        if not row:
            raise ValueError("pending line not found")
        if row["status"] != "OPEN":
            raise ValueError(f"line is {row['status']} — only an open line takes a delivery")
        bal = float(row["qty"] or 0) - float(row["delivered"] or 0)
        if q > bal + 1e-9:
            raise ValueError(f"Delivery {qty_text(q)} is more than the line's balance of {qty_text(bal)}.")
        new_del = float(row["delivered"] or 0) + q
        status = "CLOSED" if new_del >= float(row["qty"] or 0) - 1e-9 else "OPEN"
        c.execute(text(f"UPDATE {PEND} SET delivered=:d, status=:s, updated_at=SYSDATETIME() WHERE id=:i"),
                  {"d": new_del, "s": status, "i": pend_id})
        _log(c, "DELIVER", pend_id=pend_id, stream=row["stream"], st_cd=row["st_cd"], ref_art=row["ref_art"],
             article=row["article_number"], qty=q, remarks=_clean(remarks), user=user)
        if status == "CLOSED":
            _log(c, "CLOSE", pend_id=pend_id, stream=row["stream"], st_cd=row["st_cd"], ref_art=row["ref_art"],
                 article=row["article_number"], remarks="fully delivered", user=user)
    return {"id": pend_id, "delivered": new_del, "status": status}


def close(pend_id: int, reason: Optional[str] = None, user: Optional[str] = None) -> Dict[str, Any]:
    """Adhoc-close an OPEN pending line (balance won't be fulfilled). Reason mandatory (FC-08)."""
    _moved("close")
    ensure_tables()
    rsn = _need_reason(reason)
    with data_engine.begin() as c:
        row = c.execute(text(f"SELECT stream, st_cd, ref_art, article_number, status FROM {PEND} WHERE id=:i"),
                        {"i": pend_id}).mappings().first()
        if not row:
            raise ValueError("pending line not found")
        if row["status"] != "OPEN":
            raise ValueError(f"line is {row['status']} — only an open line can be closed")
        c.execute(text(f"UPDATE {PEND} SET status='CLOSED', reason=:r, updated_at=SYSDATETIME() WHERE id=:i"),
                  {"r": rsn, "i": pend_id})
        _log(c, "CLOSE", pend_id=pend_id, stream=row["stream"], st_cd=row["st_cd"], ref_art=row["ref_art"],
             article=row["article_number"], remarks=rsn, user=user)
    return {"id": pend_id, "status": "CLOSED"}


def close_bulk(reason: Optional[str], user: Optional[str] = None, session_id: Optional[int] = None,
               ids: Optional[List[int]] = None, stream: Optional[str] = None,
               before: Optional[str] = None) -> Dict[str, Any]:
    """Close many OPEN lines at once (FC-02) — a session's lines, picked lines, or a stream's
    lines approved before a date. Reason mandatory; each line logged."""
    _moved("close")
    ensure_tables()
    rsn = _need_reason(reason)
    where, p = ["status='OPEN'"], {}
    if session_id:
        where.append("alloc_session_id=:s"); p["s"] = int(session_id)
    if ids:
        where.append(f"id IN ({','.join(str(int(i)) for i in ids)})")
    if stream:
        where.append("stream=:st"); p["st"] = _norm_stream(stream)
    if before:
        where.append("created_at < :b"); p["b"] = before
    if len(where) == 1:
        raise ValueError("Say which lines: a session, picked lines, or a stream with a date.")
    with data_engine.begin() as c:
        rows = c.execute(text(f"SELECT id, alloc_session_id, stream, st_cd, ref_art, article_number, qty - delivered bal "
                              f"FROM {PEND} WHERE {' AND '.join(where)}"), p).mappings().all()
        for r in rows:
            c.execute(text(f"UPDATE {PEND} SET status='CLOSED', reason=:r, updated_at=SYSDATETIME() WHERE id=:i"),
                      {"r": rsn, "i": r["id"]})
            _log(c, "CLOSE", pend_id=r["id"], session_id=r["alloc_session_id"], stream=r["stream"], st_cd=r["st_cd"],
                 ref_art=r["ref_art"], article=r["article_number"], qty=r["bal"], remarks=f"bulk: {rsn}", user=user)
    return {"closed": len(rows), "units": sum(float(r["bal"] or 0) for r in rows)}


def reopen(pend_id: int, user: Optional[str] = None, reason: Optional[str] = None) -> Dict[str, Any]:
    """Reopen a line closed by hand (SN 209 / FC-07): reason required; not a fully delivered
    line; not when the same store × ref already has an OPEN line from a later session or a
    manual add (that would send it twice)."""
    _moved("reopen")
    ensure_tables()
    rsn = _need_reason(reason)
    with data_engine.begin() as c:
        row = c.execute(text(f"SELECT stream, st_cd, ref_art, article_number, qty, delivered, status, created_at, "
                             f"alloc_session_id FROM {PEND} WHERE id=:i"), {"i": pend_id}).mappings().first()
        if not row:
            raise ValueError("pending line not found")
        if row["status"] != "CLOSED":
            raise ValueError(f"line is {row['status']} — only a closed line can be reopened")
        if float(row["delivered"] or 0) >= float(row["qty"] or 0) - 1e-9:
            raise ValueError("this line was fully delivered — there is nothing to reopen")
        later = c.execute(text(
            f"SELECT TOP 1 id, alloc_session_id FROM {PEND} WHERE status='OPEN' AND id<>:i AND st_cd=:s AND ref_art=:r "
            f"AND created_at > :t"), {"i": pend_id, "s": row["st_cd"], "r": row["ref_art"], "t": row["created_at"]}).first()
        if later:
            raise ValueError(f"{row['st_cd']} / {row['ref_art']} already has an open line from a later "
                             f"{'session #' + str(later[1]) if later[1] else 'manual add'} (line {later[0]}) — "
                             f"reopening would send it twice.")
        c.execute(text(f"UPDATE {PEND} SET status='OPEN', updated_at=SYSDATETIME() WHERE id=:i"), {"i": pend_id})
        _log(c, "REOPEN", pend_id=pend_id, session_id=row["alloc_session_id"], stream=row["stream"],
             st_cd=row["st_cd"], ref_art=row["ref_art"], article=row["article_number"], remarks=rsn, user=user)
    return {"id": pend_id, "status": "OPEN"}


def request_do(pend_ids: List[int], user: Optional[str] = None, note: Optional[str] = None) -> Dict[str, Any]:
    """DO request (SN 213 — approval before DO): OPEN lines with a balance, after edit / review,
    go for approval with their balance as the DO qty. Lines already requested or approved are
    left alone."""
    _moved("do")
    ensure_tables()
    ids = [int(i) for i in (pend_ids or []) if str(i).strip()]
    if not ids:
        raise ValueError("Select at least one pending line for the DO")
    id_list = ",".join(str(i) for i in ids)            # ints only → injection-safe
    with data_engine.begin() as c:
        rows = c.execute(text(
            f"SELECT id, alloc_session_id, stream, st_cd, ref_art, article_number, qty - delivered bal, do_status "
            f"FROM {PEND} WHERE id IN ({id_list}) AND status='OPEN'")).mappings().all()
        todo = [r for r in rows if (r["do_status"] or "") == "" and float(r["bal"] or 0) > 0]
        if not todo:
            raise ValueError("None of the selected lines is open with a balance and without a DO request.")
        for r in todo:
            c.execute(text(f"UPDATE {PEND} SET do_status='REQUESTED', do_qty=:q, do_requested_by=:u, "
                           f"do_requested_at=SYSDATETIME(), updated_at=SYSDATETIME() WHERE id=:i"),
                      {"q": float(r["bal"]), "u": user, "i": r["id"]})
            _log(c, "DO_REQ", pend_id=r["id"], session_id=r["alloc_session_id"], stream=r["stream"],
                 st_cd=r["st_cd"], ref_art=r["ref_art"], article=r["article_number"], qty=r["bal"],
                 remarks=_clean(note), user=user)
    return {"requested": len(todo), "units": sum(float(r["bal"]) for r in todo)}


def generate_do(pend_ids: List[int], do_number: Optional[str] = None,
                user: Optional[str] = None) -> Dict[str, Any]:
    """Kept for old screens: a DO now starts as a request (SN 213) — see request_do."""
    _moved("do")
    return request_do(pend_ids, user=user, note=f"DO {do_number}" if _clean(do_number) else None)


def _next_do(conn) -> int:
    mx = conn.execute(text(
        f"SELECT MAX(TRY_CAST(REPLACE(do_number,'FACONS-DO-','') AS INT)) "
        f"FROM {PEND} WITH (UPDLOCK, HOLDLOCK) WHERE do_number LIKE 'FACONS-DO-%'")).scalar()
    return int(mx or 0) + 1


def decide_do(pend_ids: List[int], decision: str, note: Optional[str], user: Optional[str],
              is_admin: bool = False, do_number: Optional[str] = None) -> Dict[str, Any]:
    """Approve or reject DO requests. Approval numbers the DOs automatically (SN 212): one
    FACONS-DO-000n per RDC × store (or the number typed, for all of them). Not your own
    request unless admin; a rejection needs a note and takes the request back off."""
    _moved("do")
    ensure_tables()
    d = (decision or "").strip().upper()
    if d not in ("APPROVE", "REJECT"):
        raise ValueError("decision must be APPROVE or REJECT")
    n = _need_reason(note, "A note") if d == "REJECT" else ((note or "").strip()[:500] or None)
    ids = ",".join(str(int(i)) for i in pend_ids or [])
    if not ids:
        raise ValueError("Pick at least one DO request")
    with data_engine.begin() as c:
        rows = c.execute(text(
            f"SELECT id, alloc_session_id, stream, st_cd, rdc, ref_art, article_number, do_qty, do_requested_by "
            f"FROM {PEND} WHERE id IN ({ids}) AND status='OPEN' AND do_status='REQUESTED'")).mappings().all()
        if not rows:
            raise ValueError("None of these lines has a DO request waiting.")
        own = [r["id"] for r in rows if not is_admin and user and str(r["do_requested_by"] or "").lower() == user.lower()]
        if own:
            raise ValueError(f"You requested the DO for line(s) {', '.join(map(str, own[:5]))} — someone else approves it.")
        numbers: Dict[tuple, str] = {}
        given = _clean(do_number)
        nxt = None if given else _next_do(c)
        for r in sorted(rows, key=lambda x: (str(x["rdc"] or ""), str(x["st_cd"]))):
            if d == "REJECT":
                c.execute(text(f"UPDATE {PEND} SET do_status=NULL, do_qty=NULL, updated_at=SYSDATETIME() WHERE id=:i"),
                          {"i": r["id"]})
                _log(c, "DO_REJECT", pend_id=r["id"], session_id=r["alloc_session_id"], stream=r["stream"],
                     st_cd=r["st_cd"], ref_art=r["ref_art"], article=r["article_number"], remarks=n, user=user)
                continue
            key = (str(r["rdc"] or ""), str(r["st_cd"]))
            if key not in numbers:
                numbers[key] = given or f"FACONS-DO-{nxt:04d}"
                nxt = nxt + 1 if nxt else nxt
            dn = numbers[key]
            c.execute(text(f"UPDATE {PEND} SET do_status='APPROVED', do_number=:dn, do_generated=1, "
                           f"do_generated_at=SYSDATETIME(), do_generated_by=:u, updated_at=SYSDATETIME() WHERE id=:i"),
                      {"dn": dn, "u": user, "i": r["id"]})
            _log(c, "DO_APPROVE", pend_id=r["id"], session_id=r["alloc_session_id"], stream=r["stream"],
                 st_cd=r["st_cd"], ref_art=r["ref_art"], article=r["article_number"], qty=r["do_qty"],
                 remarks=f"DO {dn}" + (f" — {n}" if n else ""), user=user)
    return {"decided": len(rows), "status": "APPROVED" if d == "APPROVE" else "REJECTED",
            "do_numbers": sorted(set(numbers.values()))}


BDC_HEADERS = ["Serial No", "Allocation Date", "Allocation Number", "VENDOR", "MATERIAL NO",
               "BDC-QTY", "RECEIVING STORE", "Picking Date", "Remark"]


def bdc_rows(do_numbers: Optional[List[str]] = None, user: Optional[str] = None, mark: bool = True) -> Dict[str, Any]:
    """BDC file (SN 211) for APPROVED DOs, in the core BDC layout (Serial No, Allocation Date,
    Allocation Number = the DO number, VENDOR = RDC, MATERIAL NO, BDC-QTY = DO qty, RECEIVING
    STORE, Picking Date, Remark). Without DO numbers: every approved DO not yet in a BDC file.
    mark=True stamps bdc_at so a line is in one file only (a DO number given re-downloads)."""
    _moved("do")
    ensure_tables()
    where, p = ["status='OPEN'", "do_status='APPROVED'"], {}
    if do_numbers:
        keys = [str(x).strip() for x in do_numbers if str(x).strip()]
        where.append("do_number IN (" + ", ".join(f":d{i}" for i in range(len(keys))) + ")")
        p.update({f"d{i}": k for i, k in enumerate(keys)})
    else:
        where.append("bdc_at IS NULL")
    with data_engine.begin() as c:
        today = str(c.execute(text("SELECT CAST(SYSDATETIME() AS DATE)")).scalar())
        rows = c.execute(text(
            f"SELECT id, do_number, rdc, article_number, ISNULL(do_qty, qty - delivered) q, st_cd, stream "
            f"FROM {PEND} WHERE {' AND '.join(where)} ORDER BY do_number, rdc, st_cd, article_number"), p).mappings().all()
        out = [{"Serial No": i + 1, "Allocation Date": today, "Allocation Number": r["do_number"],
                "VENDOR": str(r["rdc"] or "").strip(), "MATERIAL NO": str(r["article_number"] or "").strip().lstrip("0"),
                "BDC-QTY": int(round(float(r["q"] or 0))), "RECEIVING STORE": str(r["st_cd"] or "").strip(),
                "Picking Date": today, "Remark": f"FA & CONS {r['stream']}"} for i, r in enumerate(rows)]
        if mark and rows:
            ids = ",".join(str(int(r["id"])) for r in rows)
            c.execute(text(f"UPDATE {PEND} SET bdc_at=SYSDATETIME(), bdc_by=:u WHERE id IN ({ids}) AND bdc_at IS NULL"),
                      {"u": user})
            _log(c, "BDC", remarks=f"BDC file: {len(rows)} line(s), DO {', '.join(sorted({str(r['do_number']) for r in rows}))[:450]}",
                 user=user)
    return {"rows": out, "headers": BDC_HEADERS, "lines": len(out)}


def _pick_open(conn, st_cd: str, article: str, session_id: Optional[int] = None):
    p = {"s": st_cd, "a": article}
    extra = ""
    if session_id:
        extra = " AND alloc_session_id=:sid"
        p["sid"] = int(session_id)
    return conn.execute(text(
        f"SELECT id, alloc_session_id, stream, st_cd, ref_art, article_number, qty, delivered, do_number "
        f"FROM {PEND} WHERE status='OPEN' AND st_cd=:s AND article_number=:a{extra} ORDER BY created_at, id"),
        p).mappings().all()


def adhoc_close_upload(rows: List[Dict[str, Any]], commit: bool, user: Optional[str] = None) -> Dict[str, Any]:
    """Adhoc close by file, same as core Pending (SN 210): ST_CD, ARTICLE_NUMBER, QTY (blank =
    close the whole balance), SESSION (optional), REASON. QTY cuts the oldest open lines first;
    a line cut to nothing closes. Preview, then commit when no row has an error."""
    _moved("close")
    ensure_tables()
    plan, errs_n = [], 0
    with data_engine.connect() as c:
        for i, r in enumerate(rows, start=2):
            g = {str(k).strip().upper().replace(" ", "_"): v for k, v in r.items()}
            st = str(g.get("ST_CD") or "").strip().upper()
            art = str(g.get("ARTICLE_NUMBER") or g.get("ARTICLE") or "").strip()
            rsn = str(g.get("REASON") or "").strip()
            sid = g.get("SESSION") or g.get("SESSION_ID")
            q = g.get("QTY")
            errs: List[str] = []
            try:
                sid = int(float(sid)) if sid not in (None, "") else None
            except Exception:
                errs.append("SESSION must be a number"); sid = None
            try:
                q = float(q) if q not in (None, "") else None
            except Exception:
                errs.append("QTY must be a number"); q = None
            if q is not None and q <= 0:
                errs.append("QTY must be more than 0")
            if len(rsn) < REASON_MIN:
                errs.append(f"REASON needs at least {REASON_MIN} characters")
            lines = _pick_open(c, st, art, sid) if st and art else []
            bal = sum(float(x["qty"]) - float(x["delivered"]) for x in lines)
            if not lines:
                errs.append("no open line for this store × article" + (f" in session #{sid}" if sid else ""))
            elif q is not None and q > bal + 1e-9:
                errs.append(f"QTY {qty_text(q)} is more than the open balance {qty_text(bal)}")
            errs_n += bool(errs)
            plan.append({"row": i, "st_cd": st, "article_number": art, "session_id": sid, "qty": q, "reason": rsn,
                         "open_lines": len(lines), "balance": bal, "cut": q if q is not None else bal,
                         "errors": errs, "_lines": lines})
    if commit and not errs_n and plan:
        with data_engine.begin() as c:
            for pl in plan:
                left = pl["cut"]
                for ln in pl["_lines"]:
                    if left <= 1e-9:
                        break
                    b = float(ln["qty"]) - float(ln["delivered"])
                    take = min(b, left)
                    left -= take
                    if take >= b - 1e-9:
                        c.execute(text(f"UPDATE {PEND} SET status='CLOSED', reason=:r, updated_at=SYSDATETIME() WHERE id=:i"),
                                  {"r": pl["reason"][:500], "i": ln["id"]})
                        act = "CLOSE"
                    else:
                        c.execute(text(f"UPDATE {PEND} SET qty=qty-:t, updated_at=SYSDATETIME() WHERE id=:i"),
                                  {"t": take, "i": ln["id"]})
                        act = "CUT"
                    _log(c, act, pend_id=ln["id"], session_id=ln["alloc_session_id"], stream=ln["stream"],
                         st_cd=ln["st_cd"], ref_art=ln["ref_art"], article=ln["article_number"], qty=take,
                         remarks=f"adhoc upload: {pl['reason'][:400]}", user=user)
    for pl in plan:
        pl.pop("_lines", None)
    return {"rows": plan, "errors": errs_n, "committed": bool(commit and not errs_n and plan)}


def do_entry_upload(rows: List[Dict[str, Any]], commit: bool, user: Optional[str] = None) -> Dict[str, Any]:
    """DO entry by file, same as core Pending (SN 210): DO_NUMBER, ST_CD, ARTICLE_NUMBER, QTY —
    the delivery goes on the store × article's open lines (that DO's lines first, then the
    oldest), never more than their balance; a line delivered in full closes."""
    _moved("deliver")
    ensure_tables()
    plan, errs_n = [], 0
    with data_engine.connect() as c:
        for i, r in enumerate(rows, start=2):
            g = {str(k).strip().upper().replace(" ", "_"): v for k, v in r.items()}
            dn = str(g.get("DO_NUMBER") or g.get("DO") or "").strip()
            st = str(g.get("ST_CD") or "").strip().upper()
            art = str(g.get("ARTICLE_NUMBER") or g.get("ARTICLE") or "").strip()
            errs: List[str] = []
            try:
                q = float(g.get("QTY"))
            except Exception:
                q = 0.0
                errs.append("QTY must be a number")
            if q <= 0 and not errs:
                errs.append("QTY must be more than 0")
            if not dn:
                errs.append("DO_NUMBER is required")
            lines = sorted(_pick_open(c, st, art) if st and art else [],
                           key=lambda x: (0 if (x["do_number"] or "") == dn else 1))
            bal = sum(float(x["qty"]) - float(x["delivered"]) for x in lines)
            if not lines:
                errs.append("no open line for this store × article")
            elif q > bal + 1e-9:
                errs.append(f"QTY {qty_text(q)} is more than the open balance {qty_text(bal)}")
            errs_n += bool(errs)
            plan.append({"row": i, "do_number": dn, "st_cd": st, "article_number": art, "qty": q,
                         "open_lines": len(lines), "balance": bal, "errors": errs, "_lines": lines})
    if commit and not errs_n and plan:
        with data_engine.begin() as c:
            for pl in plan:
                left = pl["qty"]
                for ln in pl["_lines"]:
                    if left <= 1e-9:
                        break
                    b = float(ln["qty"]) - float(ln["delivered"])
                    take = min(b, left)
                    left -= take
                    full = take >= b - 1e-9
                    c.execute(text(f"UPDATE {PEND} SET delivered=delivered+:t, status=:s, do_number=ISNULL(do_number,:dn), "
                                   f"updated_at=SYSDATETIME() WHERE id=:i"),
                              {"t": take, "s": "CLOSED" if full else "OPEN", "dn": pl["do_number"], "i": ln["id"]})
                    _log(c, "DELIVER", pend_id=ln["id"], session_id=ln["alloc_session_id"], stream=ln["stream"],
                         st_cd=ln["st_cd"], ref_art=ln["ref_art"], article=ln["article_number"], qty=take,
                         remarks=f"DO {pl['do_number']} (upload)", user=user)
                    if full:
                        _log(c, "CLOSE", pend_id=ln["id"], session_id=ln["alloc_session_id"], stream=ln["stream"],
                             st_cd=ln["st_cd"], ref_art=ln["ref_art"], article=ln["article_number"],
                             remarks="fully delivered", user=user)
    for pl in plan:
        pl.pop("_lines", None)
    return {"rows": plan, "errors": errs_n, "committed": bool(commit and not errs_n and plan)}


def update_line(pend_id: int, article_number: Optional[str] = None, sz: Optional[str] = None,
                clr: Optional[str] = None, qty: Any = None, reason: Optional[str] = None,
                user: Optional[str] = None) -> Dict[str, Any]:
    """Edit an OPEN pending line at the ACTUAL-article grain — set/correct the actual
    article, size, colour, or promised qty. qty may not drop below what's already
    delivered. Reason mandatory; logged as UPDATE."""
    _moved("edit")
    ensure_tables()
    rsn = _clean(reason)
    if not rsn:
        raise ValueError("Reason is mandatory to update a pending line")
    with data_engine.begin() as c:
        row = c.execute(text(
            f"SELECT stream, st_cd, ref_art, article_number, sz, clr, qty, delivered, status "
            f"FROM {PEND} WHERE id=:i"), {"i": pend_id}).mappings().first()
        if not row:
            raise ValueError("pending line not found")
        if row["status"] != "OPEN":
            raise ValueError(f"cannot edit a {row['status'].lower()} line" + (" — reopen it first" if row["status"] == "CLOSED" else ""))
        art_in = _clean(article_number)
        if art_in and art_in != row["article_number"] and art_in not in _ref_articles(c, row["ref_art"]):
            raise ValueError(f"{art_in} is not an article of {row['ref_art']} (FC-12)")
        dos = c.execute(text(f"SELECT do_status FROM {PEND} WHERE id=:i"), {"i": pend_id}).scalar()
        if dos == "APPROVED":
            raise ValueError("this line has an approved DO — it can no longer be edited")
        if qty is None or str(qty).strip() == "":
            new_q = float(row["qty"] or 0)
        else:
            try:
                new_q = float(qty)
            except Exception:
                raise ValueError("qty must be numeric")
        if new_q < float(row["delivered"] or 0) - 1e-9:
            raise ValueError(f"qty ({qty_text(new_q)}) cannot be less than already delivered ({qty_text(row['delivered'])})")
        if new_q <= 0:
            raise ValueError("qty must be greater than 0")
        art = _clean(article_number) or row["article_number"]
        new_sz = _clean(sz) if sz is not None else row["sz"]
        new_clr = _clean(clr) if clr is not None else row["clr"]
        c.execute(text(
            f"UPDATE {PEND} SET article_number=:art, sz=:sz, clr=:clr, qty=:q, updated_at=SYSDATETIME(), "
            f"do_status=CASE WHEN do_status='REQUESTED' THEN NULL ELSE do_status END, "
            f"do_qty=CASE WHEN do_status='REQUESTED' THEN NULL ELSE do_qty END WHERE id=:i"),   # an edit takes back a DO request
            {"art": art, "sz": new_sz, "clr": new_clr, "q": new_q, "i": pend_id})
        _log(c, "UPDATE", pend_id=pend_id, stream=row["stream"], st_cd=row["st_cd"], ref_art=row["ref_art"],
             article=art, qty=new_q, remarks=rsn, user=user)
    return {"id": pend_id, "article_number": art, "qty": new_q}


def list_pend(stream: Optional[str] = None, status: Optional[str] = None,
              alloc_session_id: Optional[int] = None, limit: int = 5000) -> List[Dict[str, Any]]:
    """The FA & CONS lines of the central Pending Allocation (SESSION_ID FACONS-...) + the manual-add
    requests still waiting (REQUESTED) or turned down (REJECTED). status OPEN / CLOSED / REQUESTED /
    REJECTED narrows it. Same row shape as before the move, plus session (FACONS-...) and central."""
    ensure_tables()
    st = (status or "").strip().upper()
    streams = [_norm_stream(stream)] if stream else list(VALID_STREAM)
    out: List[Dict[str, Any]] = []
    with data_engine.connect() as c:
        if st in ("", "OPEN", "CLOSED"):
            w = [f"SESSION_ID LIKE '{FC_PREFIX}%'", f"UPPER(ISNULL(ALLOC_TYPE, '')) IN ({_types_sql(streams)})"]
            p_: Dict[str, Any] = {}
            if st:
                w.append("IS_CLOSED = :cl"); p_["cl"] = 1 if st == "CLOSED" else 0
            if alloc_session_id:
                w.append("SESSION_ID = :sc"); p_["sc"] = central_code(alloc_session_id)
            for r in c.execute(text(
                    f"SELECT TOP {int(limit)} ID, SOURCE, SESSION_ID, UPPER(ALLOC_TYPE) AS stream, ST_CD, "
                    f"COALESCE(NULLIF(SRC_RDC, ''), RDC) AS rdc, GEN_ART_NUMBER, ARTICLE_NUMBER, CLR, ALLOC_QTY, DO_QTY, "
                    f"PEND_QTY, BDC_QTY, IS_CLOSED, DO_NUMBER, LAST_DO_AT, LAST_BDC_AT, APPROVED_AT, REMARKS "
                    f"FROM {CENTRAL} WITH (NOLOCK) WHERE {' AND '.join(w)} "
                    f"ORDER BY IS_CLOSED, APPROVED_AT DESC, ID DESC"), p_).mappings().all():
                out.append({
                    "id": int(r["ID"]), "central": True, "session": r["SESSION_ID"],
                    # FA & CONS manual add (FACONS_MANUAL) or Pending Allocation › Manual Entry (MANUAL, step 3)
                    "source": "manual" if r["SOURCE"] in (SRC_MANUAL, "MANUAL") else "alloc",
                    "alloc_session_id": session_of(r["SESSION_ID"]), "stream": r["stream"], "st_cd": r["ST_CD"],
                    "rdc": r["rdc"], "ref_art": r["GEN_ART_NUMBER"], "article_number": r["ARTICLE_NUMBER"], "sz": None,
                    "clr": r["CLR"], "qty": float(r["ALLOC_QTY"] or 0), "delivered": float(r["DO_QTY"] or 0),
                    "balance": max(float(r["PEND_QTY"] or 0), 0.0) if not r["IS_CLOSED"] else 0.0,
                    "bdc_qty": float(r["BDC_QTY"] or 0), "status": "CLOSED" if r["IS_CLOSED"] else "OPEN",
                    "do_number": r["DO_NUMBER"],
                    "last_do_at": r["LAST_DO_AT"].isoformat() if r["LAST_DO_AT"] else None,
                    "bdc_at": r["LAST_BDC_AT"].isoformat() if r["LAST_BDC_AT"] else None,
                    "created_at": r["APPROVED_AT"].isoformat() if r["APPROVED_AT"] else None,
                    "reason": r["REMARKS"], "created_by": None,
                })
        if st in ("", "REQUESTED", "REJECTED"):
            w = [f"stream IN ({_types_sql(streams)})",
                 f"status IN ({', '.join(repr(x) for x in ([st] if st else ['REQUESTED', 'REJECTED']))})"]
            p_ = {}
            if alloc_session_id:
                w.append("alloc_session_id = :a"); p_["a"] = alloc_session_id
            for r in c.execute(text(
                    f"SELECT TOP {int(limit)} id, source, alloc_session_id, stream, st_cd, rdc, ref_art, article_number, "
                    f"sz, clr, qty, status, decided_by, decided_at, decision_note, reason, created_by, created_at "
                    f"FROM {PEND} WHERE {' AND '.join(w)} ORDER BY CASE status WHEN 'REQUESTED' THEN 0 ELSE 1 END, "
                    f"created_at DESC, id DESC"), p_).mappings().all():
                d = dict(r)
                d.update(central=False, session=None, delivered=0.0, balance=0.0, qty=float(r["qty"] or 0))
                for k in ("created_at", "decided_at"):
                    d[k] = r[k].isoformat() if r[k] else None
                out.append(d)
    order = {"REQUESTED": 0, "OPEN": 1, "CLOSED": 2, "REJECTED": 3}
    out.sort(key=lambda x: order.get(x["status"], 9))
    return out[:int(limit)]


def summary(stream: Optional[str] = None) -> Dict[str, Any]:
    """Tiles: the central FA & CONS lines (SESSION_ID FACONS-...) + the requests waiting."""
    ensure_tables()
    streams = [_norm_stream(stream)] if stream else list(VALID_STREAM)
    with data_engine.connect() as c:
        r = c.execute(text(f"""
            SELECT COUNT(*) lines,
                   SUM(CASE WHEN IS_CLOSED = 0 THEN 1 ELSE 0 END) open_lines,
                   SUM(CASE WHEN IS_CLOSED = 1 THEN 1 ELSE 0 END) closed_lines,
                   ISNULL(SUM(ALLOC_QTY), 0) promised, ISNULL(SUM(DO_QTY), 0) delivered,
                   ISNULL(SUM(CASE WHEN IS_CLOSED = 0 AND PEND_QTY > 0 THEN PEND_QTY ELSE 0 END), 0) balance
            FROM {CENTRAL} WITH (NOLOCK)
            WHERE SESSION_ID LIKE '{FC_PREFIX}%' AND UPPER(ISNULL(ALLOC_TYPE, '')) IN ({_types_sql(streams)})""")).mappings().first()
        req = c.execute(text(f"SELECT COUNT(*) FROM {PEND} WHERE status='REQUESTED' AND stream IN ({_types_sql(streams)})")).scalar()
    return {"lines": r["lines"] or 0, "open": r["open_lines"] or 0, "closed": r["closed_lines"] or 0,
            "requested": int(req or 0), "do_requested": 0, "do_to_bdc": 0,
            "promised": float(r["promised"] or 0), "delivered": float(r["delivered"] or 0),
            "balance": float(r["balance"] or 0), "central": True}


def list_ops(stream: Optional[str] = None, action: Optional[str] = None,
             st_cd: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
    ensure_tables()
    where, params = [], {}
    if stream:
        where.append("stream=:st"); params["st"] = _norm_stream(stream)
    if action:
        where.append("action=:a"); params["a"] = action.strip().upper()
    if st_cd:
        where.append("st_cd=:sc"); params["sc"] = st_cd.strip().upper()
    wc = ("WHERE " + " AND ".join(where)) if where else ""
    with data_engine.connect() as c:
        rows = c.execute(text(
            f"SELECT TOP {int(limit)} id, pend_id, alloc_session_id, stream, st_cd, ref_art, article_number, "
            f"action, qty, remarks, changed_by, changed_at FROM {OPS} {wc} "
            f"ORDER BY changed_at DESC, id DESC"), params).mappings().all()
    return [{**dict(r), "changed_at": r["changed_at"].isoformat() if r["changed_at"] else None} for r in rows]
