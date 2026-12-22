"""
FA & CONS — Store Master (the page was "UPC Store List").

User 2026-11-30: "I need a separate store master as like BDC schedule and validate from master
store as is. Add ACT/IN store for alloc FA and CONS. CONS only alloc if X days balance from OP
date. X days variable and configurable." Later the same day: "instead of act/in update 0/1 and not
required separate for FA and CONS"; "store code not accept len < or > 4".

Built like the BDC Schedule (ARS_STORE_BDC_SCHEDULE):
  • its own table ARS_FACONS_STORE_LIST holds only what FA & CONS decides per store — ACTIVE 1 / 0
    (one flag for FA and CONS) and the store's own CONS days (blank = the setting);
  • the store itself — name, RDC, HUB, status, LISTING, opening date — is read AS IS from the
    store master (Master_ALC_INPUT_ST_MASTER) every time, never copied;
  • FULL OUTER JOIN on ST_CD → CHECK: OK (in both) · EXTRA (here, not in the store master) ·
    MISSING (in the store master, not added here);
  • every add / remove / change is logged field by field (ARS_FACONS_STORE_LIST_HIST);
  • a store code is exactly 4 characters.

A store gets a stream (store_ok — Allocation and the Gap Report) only when it is ACTIVE 1, in the
store master with an RDC, and for CONS the store is opened (OLD) or its opening date is at most X
days away — X = the store's own CONS days, else the setting `cons_days_before_open` (Allocation ›
Rules, default 10). Priority = opening date, older first.
"""
from __future__ import annotations

import io
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

import pandas as pd
from loguru import logger
from sqlalchemy import text

from app.database.session import data_engine

LIST = "ARS_FACONS_STORE_LIST"
HIST = "ARS_FACONS_STORE_LIST_HIST"
MASTER = "Master_ALC_INPUT_ST_MASTER"
MBQ = "ARS_FACONS_MBQ"
CODE_LEN = 4                    # a store code is exactly 4 characters (user 2026-11-30)
CONS_DAYS_MAX = 365
EDIT_FIELDS = ("is_active", "cons_days", "remarks")
_TRUE = {"1", "1.0", "Y", "YES", "TRUE", "ACT", "ACTIVE", "T"}
_FALSE = {"0", "0.0", "N", "NO", "FALSE", "IN", "INACTIVE", "F"}
_ENSURED = False


def _clean(v: Any) -> Optional[str]:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    s = str(v).strip()
    return None if s == "" or s.lower() in ("nan", "none", "nat") else s


def check_code(st_cd: Any) -> str:
    """The store code, upper case — refused unless exactly 4 characters."""
    sc = str(st_cd or "").strip().upper()
    if not sc:
        raise ValueError("store code is required")
    if len(sc) != CODE_LEN:
        raise ValueError(f"store code {sc!r} must be exactly {CODE_LEN} characters (it has {len(sc)})")
    return sc


def ensure_tables() -> None:
    global _ENSURED
    if _ENSURED:
        return
    ddl = [
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{LIST}')
        CREATE TABLE {LIST} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            st_cd NVARCHAR(20) NOT NULL,
            remarks NVARCHAR(500) NULL,
            created_by NVARCHAR(100) NULL,
            created_at DATETIME NOT NULL DEFAULT GETDATE(),
            updated_at DATETIME NOT NULL DEFAULT GETDATE(),
            CONSTRAINT UQ_FACONS_STORE_LIST UNIQUE (st_cd)
        );""",
        f"""IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{HIST}')
        CREATE TABLE {HIST} (
            id INT IDENTITY(1,1) PRIMARY KEY,
            st_cd NVARCHAR(20) NOT NULL,
            action NVARCHAR(12) NOT NULL,       -- ADD | REMOVE | CHANGE
            status_at NVARCHAR(10) NULL,        -- master status at the time
            in_master BIT NULL,
            remarks NVARCHAR(500) NULL,
            changed_by NVARCHAR(100) NULL,
            changed_at DATETIME NOT NULL DEFAULT GETDATE()
        );""",
        # 2026-11-30 store master: ACTIVE 1 / 0 for FA and CONS (stores already listed start 1) + own CONS days;
        # unnamed defaults: a copy of the table elsewhere in the same database never clashes on the name
        f"IF COL_LENGTH('{LIST}','is_active') IS NULL ALTER TABLE {LIST} ADD is_active BIT NOT NULL DEFAULT 1;",
        f"IF COL_LENGTH('{LIST}','cons_days') IS NULL ALTER TABLE {LIST} ADD cons_days INT NULL;",
        f"IF COL_LENGTH('{LIST}','updated_by') IS NULL ALTER TABLE {LIST} ADD updated_by NVARCHAR(100) NULL;",
        f"IF COL_LENGTH('{HIST}','field') IS NULL ALTER TABLE {HIST} ADD field NVARCHAR(30) NULL, "
        f"old_value NVARCHAR(200) NULL, new_value NVARCHAR(200) NULL, source NVARCHAR(20) NULL;",
    ]
    idx = (f"IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_FACONS_STORE_LIST_HIST') "
           f"CREATE INDEX IX_FACONS_STORE_LIST_HIST ON {HIST}(st_cd, changed_at DESC);")
    with data_engine.begin() as c:
        for s in ddl:
            c.execute(text(s))
        c.execute(text(idx))
    _ENSURED = True


def _norm_status(v: Any) -> str:
    return "OLD" if str(v or "").strip().upper() == "OLD" else "UPC"


def _log(conn, st_cd, action, status_at=None, in_master=None, remarks=None, user=None,
         field=None, old=None, new=None, source=None) -> None:
    conn.execute(text(f"""
        INSERT INTO {HIST} (st_cd, action, status_at, in_master, remarks, changed_by, field, old_value, new_value, source)
        VALUES (:s,:a,:st,:im,:r,:u,:f,:o,:n,:src)"""),
        {"s": st_cd, "a": action, "st": status_at, "im": (1 if in_master else 0) if in_master is not None else None,
         "r": remarks, "u": user, "f": field, "o": None if old is None else str(old)[:200],
         "n": None if new is None else str(new)[:200], "src": source})


def _date(v) -> Optional[date]:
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


def _day(v) -> str:
    d = _date(v)
    return d.strftime("%d-%b-%Y") if d else "—"


def cons_days_default(conn=None) -> int:
    from app.services import facons_stock_service as stock_svc
    return int(stock_svc.get_settings(conn)["cons_days_before_open"])


def store_ok(r: Dict[str, Any], stream: str, today: date, default_days: int):
    """(True, None) when FA & CONS may send `stream` to this store today, else (False, why).
    ACTIVE 1, in the store master with an RDC; CONS: opened (OLD) or opening at most X days away
    (X = the store's own CONS days, else the setting)."""
    if r.get("check") == "MISSING":
        return False, "not added to the FA & CONS store master"
    if r.get("check") == "EXTRA":
        return False, "not in the store master"
    if not r.get("is_active"):
        return False, "store is set 0 (inactive)"
    if not r.get("rdc"):
        return False, "no RDC in the store master"
    if stream == "CONS" and r.get("status") != "OLD":
        op = _date(r.get("op_dt"))
        if not op:
            return False, "no opening date in the store master"
        x = r["cons_days"] if r.get("cons_days") is not None else default_days
        left = (op - today).days
        if left > x:
            return False, (f"opens {_day(op)} ({left} days away) — CONS from {_day(op - timedelta(days=x))} "
                           f"({x} days before opening)")
    return True, None


def _mbq_counts(c) -> Dict[tuple, int]:
    if not c.execute(text(f"SELECT OBJECT_ID('{MBQ}')")).scalar():
        return {}
    from app.services import facons_mbq_service as mbq_svc
    if MBQ == mbq_svc.MBQ:              # inactive MBQ rows (is_active, 2026-11-30) are not counted
        mbq_svc.ensure_once()
    return {(str(st).strip().upper(), str(s)): int(n) for st, s, n in c.execute(text(
        f"SELECT st_cd, stream, COUNT(*) FROM {MBQ} WHERE ISNULL(is_active,1)=1 GROUP BY st_cd, stream")).fetchall()}


def list_master(conn=None) -> Dict[str, Any]:
    """Every store of the FA & CONS store master and of the store master (FULL OUTER JOIN, like
    the BDC Schedule): the store master's fields as they are, ACTIVE / CONS days, CHECK, and
    whether FA / CONS may go to the store today (and why not)."""
    ensure_tables()

    def read(c):
        mcols = {str(r[0]).upper() for r in c.execute(text(
            f"SELECT name FROM sys.columns WHERE object_id=OBJECT_ID('{MASTER}')")).fetchall()}
        m = (lambda col: f"m.[{col}]" if col in mcols else "NULL")
        has_master = "ST_CD" in mcols
        src = (f"FROM {LIST} l FULL OUTER JOIN {MASTER} m ON m.ST_CD = l.st_cd" if has_master
               else f"FROM {LIST} l")
        rows = c.execute(text(f"""
            SELECT {"ISNULL(l.st_cd, m.ST_CD)" if has_master else "l.st_cd"} AS st_cd, l.id, l.is_active,
                   l.cons_days, l.remarks, l.created_by, l.created_at, l.updated_by, l.updated_at,
                   {m('ST_CD') if has_master else 'NULL'} AS m_st, {m('ST_NM')} AS st_nm, {m('RDC')} AS rdc,
                   {m('HUB')} AS hub, {m('ST_STATUS')} AS st_status, {m('LISTING')} AS listing,
                   {m('OP_DT')} AS op_dt, {m('MANUAL_ST_PRIORITY')} AS manual_priority
            {src}""")).mappings().all()
        today = c.execute(text("SELECT CAST(SYSDATETIME() AS DATE)")).scalar()
        dflt = cons_days_default(c)
        mbq = _mbq_counts(c)
        return rows, today, dflt, mbq

    if conn is not None:
        rows, today, dflt, mbq = read(conn)
    else:
        with data_engine.connect() as c:
            rows, today, dflt, mbq = read(c)
    today = _date(today)
    out = []
    for r in rows:
        in_list, in_master = r["id"] is not None, r["m_st"] is not None
        op = _date(r["op_dt"])
        st = str(r["st_cd"] or "").strip().upper()
        try:
            listing = int(float(r["listing"])) if r["listing"] not in (None, "") else None
        except (TypeError, ValueError):
            listing = None
        x = {
            "id": r["id"], "st_cd": st,
            "check": "OK" if in_list and in_master else ("EXTRA" if in_list else "MISSING"),
            "in_list": in_list, "in_master": in_master,
            # the store master's fields, as they are
            "st_nm": r["st_nm"], "rdc": (str(r["rdc"]).strip() or None) if r["rdc"] is not None else None,
            "hub": r["hub"], "st_status": r["st_status"], "listing": listing,
            "op_dt": op.isoformat() if op else None, "manual_priority": r["manual_priority"],
            "master_status": r["st_status"],
            "status": _norm_status(r["st_status"]) if in_master else "NOT IN MASTER",
            "days_to_open": (op - today).days if op else None,
            # FA & CONS's own fields (None while the store is not added)
            "is_active": (1 if r["is_active"] else 0) if in_list and r["is_active"] is not None else (1 if in_list else None),
            "cons_days": int(r["cons_days"]) if in_list and r["cons_days"] is not None else None,
            "remarks": r["remarks"], "created_by": r["created_by"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "updated_by": r["updated_by"],
            "updated_at": r["updated_at"].isoformat() if r["updated_at"] and in_list else None,
            "mbq_fa": mbq.get((st, "FA"), 0), "mbq_cons": mbq.get((st, "CONS"), 0),
        }
        days = x["cons_days"] if x["cons_days"] is not None else dflt
        x["cons_days_used"] = days
        x["cons_from"] = (op - timedelta(days=days)).isoformat() if op and x["status"] == "UPC" else None
        for s in ("FA", "CONS"):
            ok, why = store_ok(x, s, today, dflt)
            x[f"{s.lower()}_ok"], x[f"{s.lower()}_why"] = ok, why
        out.append(x)
    # priority among the stores added here: opening date, older first (no date last), then code
    listed = sorted((x for x in out if x["in_list"]), key=lambda x: (x["op_dt"] is None, x["op_dt"] or "", x["st_cd"]))
    for i, x in enumerate(listed):
        x["priority"] = i + 1
    for x in out:
        x.setdefault("priority", None)
    order = {"EXTRA": 0, "MISSING": 1, "OK": 2}
    out.sort(key=lambda x: (x["priority"] is None, x["priority"] or 0, order[x["check"]], x["st_cd"]))
    return {"items": out, "cons_days_before_open": dflt, "today": today.isoformat() if today else None}


def list_stores() -> List[Dict[str, Any]]:
    """The stores added to the FA & CONS store master (OK + EXTRA), with the store master's
    fields, status, priority and fa_ok / cons_ok (+ why) — what Allocation and the Gap Report read."""
    return [x for x in list_master()["items"] if x["in_list"]]


def summary() -> Dict[str, Any]:
    items = list_stores()
    return {"total": len(items), "upc": sum(1 for r in items if r["status"] == "UPC"),
            "old": sum(1 for r in items if r["status"] == "OLD"),
            "not_in_master": sum(1 for r in items if not r["in_master"])}


def validation() -> Dict[str, Any]:
    """Older three-list check (kept for callers): listed not in master, MBQ stores not listed,
    UPC master stores not listed. The page shows the same through CHECK and its tiles."""
    items = list_master()["items"]
    return {
        "missing_in_master": [{"st_cd": r["st_cd"], "created_by": r["created_by"], "created_at": r["created_at"]}
                              for r in items if r["check"] == "EXTRA"],
        "missing_in_list": [{"st_cd": r["st_cd"], "st_nm": r["st_nm"], "master_status": r["st_status"],
                             "in_master": r["in_master"], "mbq_rows": r["mbq_fa"] + r["mbq_cons"]}
                            for r in items if not r["in_list"] and (r["mbq_fa"] or r["mbq_cons"])],
        "master_upc_not_listed": [{"st_cd": r["st_cd"], "st_nm": r["st_nm"], "op_dt": r["op_dt"]}
                                  for r in items if r["check"] == "MISSING" and r["status"] == "UPC"],
    }


def _master_status_map(conn, st_cds: List[str]) -> Dict[str, Optional[str]]:
    keys = sorted({s for s in st_cds if s})
    if not keys:
        return {}
    out: Dict[str, Optional[str]] = {}
    for i in range(0, len(keys), 900):
        part = keys[i:i + 900]
        inlist = ", ".join(f":k{j}" for j in range(len(part)))
        params = {f"k{j}": k for j, k in enumerate(part)}
        for a, b in conn.execute(text(f"SELECT ST_CD, ST_STATUS FROM {MASTER} WHERE ST_CD IN ({inlist})"), params).fetchall():
            out[str(a)] = b
    return out


def _flag(v: Any, st: str) -> int:
    s = str(v).strip().upper()
    if s in _TRUE:
        return 1
    if s in _FALSE:
        return 0
    raise ValueError(f"{st}: ACTIVE must be 1 or 0, got {v!r}")


def _norm_row(r: Dict[str, Any]) -> Dict[str, Any]:
    """One row from the page / an upload, checked: 4-character code, ACTIVE 1 / 0, CONS days 0–365 or blank."""
    st = check_code(r.get("st_cd"))
    out: Dict[str, Any] = {"st_cd": st}
    if "is_active" in r and r["is_active"] not in (None, "") and not (isinstance(r["is_active"], float) and pd.isna(r["is_active"])):
        out["is_active"] = _flag(r["is_active"], st)
    if "cons_days" in r:
        v = r["cons_days"]
        if v is None or (isinstance(v, float) and pd.isna(v)) or str(v).strip() == "":
            out["cons_days"] = None
        else:
            try:
                n = float(str(v).strip())
            except ValueError:
                raise ValueError(f"{st}: CONS days must be a whole number, got {v!r}")
            if n != int(n) or not 0 <= n <= CONS_DAYS_MAX:
                raise ValueError(f"{st}: CONS days must be a whole number from 0 to {CONS_DAYS_MAX}, got {v!r}")
            out["cons_days"] = int(n)
    if "remarks" in r:
        out["remarks"] = (_clean(r["remarks"]) or None)
        if out["remarks"]:
            out["remarks"] = out["remarks"][:500]
    return out


def _state(row: Dict[str, Any]) -> str:
    return f"ACTIVE {1 if row.get('is_active', 1) else 0}" + (
        f" · CONS days {row['cons_days']}" if row.get("cons_days") is not None else "")


def save_rows(rows: List[Dict[str, Any]], user: Optional[str] = None, source: str = "PAGE",
              require: Optional[Callable[[str, str], None]] = None) -> Dict[str, Any]:
    """Add / change stores of the FA & CONS store master in one go (the page's Save, an upload).
    A store not added yet is added (ACTIVE 1 unless given); an added store gets only the fields
    that changed, each logged. `require(action, st_cd)` checks the right first: CREATE for a new
    store, EDIT for a change (it raises to refuse). Nothing is written if a row is wrong."""
    ensure_tables()
    clean = [_norm_row(r) for r in rows]
    seen = set()
    for r in clean:
        if r["st_cd"] in seen:
            raise ValueError(f"{r['st_cd']} is given twice")
        seen.add(r["st_cd"])
    added = changed = fields = 0
    with data_engine.begin() as c:
        have = {}
        keys = [r["st_cd"] for r in clean]
        for i in range(0, len(keys), 900):
            part = keys[i:i + 900]
            if not part:
                continue
            inlist = ", ".join(f":k{j}" for j in range(len(part)))
            for x in c.execute(text(
                    f"SELECT st_cd, CAST(is_active AS INT) AS is_active, cons_days, remarks FROM {LIST} WITH (UPDLOCK) "
                    f"WHERE st_cd IN ({inlist})"), {f"k{j}": k for j, k in enumerate(part)}).mappings():
                have[str(x["st_cd"]).upper()] = dict(x)
        msmap = _master_status_map(c, keys)
        # rights first, so nothing is half written
        for r in clean:
            old = have.get(r["st_cd"])
            if old is None:
                if require:
                    require("CREATE", r["st_cd"])
            elif any(k in r and r[k] != old[k] for k in EDIT_FIELDS) and require:
                require("EDIT", r["st_cd"])
        for r in clean:
            st, old = r["st_cd"], have.get(r["st_cd"])
            if old is None:
                c.execute(text(f"""
                    INSERT INTO {LIST} (st_cd, is_active, cons_days, remarks, created_by, updated_by)
                    VALUES (:s, :a, :cd, :r, :u, :u)"""),
                    {"s": st, "a": r.get("is_active", 1), "cd": r.get("cons_days"), "r": r.get("remarks"), "u": user})
                _log(c, st, "ADD", status_at=msmap.get(st), in_master=(st in msmap), remarks=r.get("remarks"),
                     user=user, source=source, new=_state(r))
                added += 1
                continue
            diff = {k: r[k] for k in EDIT_FIELDS if k in r and r[k] != old[k]}
            if not diff:
                continue
            sets = ", ".join(f"{k}=:{k}" for k in diff)
            c.execute(text(f"UPDATE {LIST} SET {sets}, updated_by=:u, updated_at=GETDATE() WHERE st_cd=:s"),
                      {**diff, "u": user, "s": st})
            for k, v in diff.items():
                _log(c, st, "CHANGE", status_at=msmap.get(st), in_master=(st in msmap), user=user, source=source,
                     field=k, old=old[k], new=v)
                fields += 1
            changed += 1
    return {"added": added, "changed": changed, "fields": fields, "rows": len(clean)}


def add_missing(source: str = "master_upc", status: str = "UPC", user: Optional[str] = None) -> Dict[str, Any]:
    """Bulk-add stores that aren't yet in the list (4-character codes only):
       source='master_upc' → UPC stores in the master (default), 'master' → all master
       stores (optionally one status), 'mbq' → stores that have FA/CONS MBQ."""
    ensure_tables()
    with data_engine.begin() as c:
        if source == "mbq":
            rows = [str(r[0]) for r in c.execute(text(
                f"SELECT DISTINCT b.st_cd FROM {MBQ} b WHERE ISNULL(b.is_active,1)=1 AND NOT EXISTS (SELECT 1 FROM {LIST} l WHERE l.st_cd=b.st_cd)")).fetchall()]
        else:
            stt = "UPC" if source == "master_upc" else (status if status and status.upper() != "ALL" else None)
            sfilt = "AND m.ST_STATUS=:stt" if stt else ""
            params = {"stt": stt} if stt else {}
            rows = [str(r[0]) for r in c.execute(text(
                f"SELECT m.ST_CD FROM {MASTER} m WHERE 1=1 {sfilt} "
                f"AND NOT EXISTS (SELECT 1 FROM {LIST} l WHERE l.st_cd=m.ST_CD)"), params).fetchall()]
        rows = [r.strip().upper() for r in rows if len(r.strip()) == CODE_LEN]
        msmap = _master_status_map(c, rows)
        for sc in rows:
            c.execute(text(f"INSERT INTO {LIST} (st_cd, created_by, updated_by) VALUES (:s,:u,:u)"), {"s": sc, "u": user})
            _log(c, sc, "ADD", status_at=msmap.get(sc), in_master=(sc in msmap), remarks=f"bulk:{source}", user=user,
                 source="BULK", new="ACTIVE 1")
    return {"added": len(rows), "source": source}


def add_store(st_cd: str, remarks: Optional[str] = None, user: Optional[str] = None) -> Dict[str, Any]:
    ensure_tables()
    sc = check_code(st_cd)
    with data_engine.begin() as c:
        exists = c.execute(text(f"SELECT 1 FROM {LIST} WHERE st_cd=:s"), {"s": sc}).first()
        msmap = _master_status_map(c, [sc])
        c.execute(text(f"""
            MERGE {LIST} AS t USING (SELECT :s AS st_cd) AS s ON t.st_cd = s.st_cd
            WHEN MATCHED THEN UPDATE SET remarks=:r, updated_by=:u, updated_at=GETDATE()
            WHEN NOT MATCHED THEN INSERT (st_cd, remarks, created_by, updated_by) VALUES (:s,:r,:u,:u);"""),
            {"s": sc, "r": _clean(remarks), "u": user})
        if not exists:
            _log(c, sc, "ADD", status_at=msmap.get(sc), in_master=(sc in msmap), remarks=_clean(remarks), user=user,
                 source="PAGE", new="ACTIVE 1")
    return {"st_cd": sc, "added": not exists, "in_master": sc in msmap}


def delete_store(row_id: int, user: Optional[str] = None) -> None:
    ensure_tables()
    with data_engine.begin() as c:
        row = c.execute(text(f"SELECT st_cd, CAST(is_active AS INT) AS is_active, cons_days FROM {LIST} WHERE id=:i"),
                        {"i": row_id}).mappings().first()
        c.execute(text(f"DELETE FROM {LIST} WHERE id=:i"), {"i": row_id})
        if row:
            msmap = _master_status_map(c, [row["st_cd"]])
            _log(c, row["st_cd"], "REMOVE", status_at=msmap.get(row["st_cd"]), in_master=(row["st_cd"] in msmap),
                 user=user, source="PAGE", old=_state(row))


def ingest_upload(file_bytes: bytes, user: Optional[str] = None,
                  require: Optional[Callable[[str, str], None]] = None) -> Dict[str, Any]:
    """Upload stores: ST_CD (required, 4 characters); ACTIVE (1 / 0) and CONS_DAYS (optional — a
    column left out is not changed; blank CONS_DAYS = the setting). New stores are added (ACTIVE 1
    unless given), added stores get the columns given. Every row is checked first; one wrong row
    stops the file (nothing written) and the reply names it."""
    ensure_tables()
    df = pd.read_excel(io.BytesIO(file_bytes), engine="openpyxl", dtype=object)
    df = df.rename(columns={c: str(c).strip().lower().replace(" ", "_") for c in df.columns})

    def pick(*names):
        for n in names:
            if n in df.columns:
                return n
        return None
    c_st = pick("st_cd", "stcd", "store", "store_code", "site_code", "werks")
    c_act = pick("active", "is_active", "status", "act", "active_1_0")
    c_cd = pick("cons_days", "cons_day", "days", "x_days")
    c_rmk = pick("remarks", "remark", "note", "notes")
    if not c_st:
        raise ValueError("Upload is missing the ST_CD column. Download the template.")
    rows, errors = [], []
    for i, r in df.iterrows():
        sc = str(r.get(c_st) or "").strip().upper()
        if not sc or sc in ("NAN", "NONE"):
            continue
        x: Dict[str, Any] = {"st_cd": sc}
        if c_act and _clean(r.get(c_act)) is not None:
            x["is_active"] = r.get(c_act)
        if c_cd:
            x["cons_days"] = r.get(c_cd)
        if c_rmk and _clean(r.get(c_rmk)):
            x["remarks"] = r.get(c_rmk)
        try:
            _norm_row(x)
        except ValueError as e:
            errors.append(f"row {int(i) + 2}: {e}")
        rows.append(x)
    if errors:
        raise ValueError("Nothing saved — fix these rows: " + "; ".join(errors[:20])
                         + (f" (+{len(errors) - 20} more)" if len(errors) > 20 else ""))
    with data_engine.connect() as c:
        have = {str(a).upper() for (a,) in c.execute(text(f"SELECT st_cd FROM {LIST}")).fetchall()}
        msmap = _master_status_map(c, [x["st_cd"] for x in rows])
    res = save_rows(rows, user=user, source="UPLOAD", require=require)
    missing = list(dict.fromkeys(x["st_cd"] for x in rows if x["st_cd"] not in msmap))
    return {"rows": len(rows), "added": res["added"], "changed": res["changed"],
            "existing": sum(1 for x in rows if x["st_cd"] in have), "missing_in_master": missing}


def list_history(st_cd: Optional[str] = None, limit: int = 300) -> List[Dict[str, Any]]:
    ensure_tables()
    where, params = "", {}
    if st_cd:
        where = "WHERE st_cd=:s"; params["s"] = st_cd.strip().upper()
    with data_engine.connect() as c:
        rows = c.execute(text(
            f"SELECT TOP {int(limit)} id, st_cd, action, status_at, in_master, remarks, changed_by, changed_at, "
            f"field, old_value, new_value, source FROM {HIST} {where} ORDER BY changed_at DESC, id DESC"), params).mappings().all()
    label = {"is_active": "Active", "cons_days": "CONS days", "remarks": "Remarks", "fa_status": "FA", "cons_status": "CONS"}
    return [{"id": r["id"], "st_cd": r["st_cd"], "action": r["action"], "status_at": r["status_at"],
             "in_master": bool(r["in_master"]) if r["in_master"] is not None else None,
             "remarks": r["remarks"], "changed_by": r["changed_by"],
             "changed_at": r["changed_at"].isoformat() if r["changed_at"] else None,
             "field": label.get(r["field"], r["field"]), "old_value": r["old_value"], "new_value": r["new_value"],
             "source": r["source"]} for r in rows]


def sources(sys_conn=None) -> Dict[str, Any]:
    """Where the Store Master page's columns come from (like the BDC Schedule's panel): this
    page's own table, the store master and the setting, with live counts and last changes (IST)."""
    ensure_tables()
    items = list_master()
    rows = items["items"]
    with data_engine.connect() as c:
        last = c.execute(text(f"SELECT TOP 1 updated_at, updated_by FROM {LIST} ORDER BY updated_at DESC")).first()
        hist = c.execute(text(f"SELECT COUNT(*), MAX(changed_at) FROM {HIST}")).first()
    own = {"table": LIST, "rows": sum(1 for r in rows if r["in_list"]),
           "active": sum(1 for r in rows if r["in_list"] and r["is_active"]),
           "last_change_at": last[0].isoformat() if last and last[0] else None,
           "last_change_by": last[1] if last else None,
           "history_table": HIST, "history_rows": int(hist[0] or 0) if hist else 0}
    master = {"table": MASTER, "rows": sum(1 for r in rows if r["in_master"]),
              "upc": sum(1 for r in rows if r["in_master"] and r["status"] == "UPC"),
              "old": sum(1 for r in rows if r["in_master"] and r["status"] == "OLD"),
              "extra": sum(1 for r in rows if r["check"] == "EXTRA"),
              "missing": sum(1 for r in rows if r["check"] == "MISSING"),
              "last_upload": None, "last_edit": None}
    if sys_conn is not None:
        try:
            from app.core.ist_time import utc_to_ist
            ist = (lambda v: utc_to_ist(v).replace(tzinfo=None).isoformat() if v else None)
            up = sys_conn.execute(text(
                "SELECT TOP 1 changed_at, changed_by, row_count FROM audit_log WHERE table_name=:t "
                "AND action_type='BULK_UPLOAD' ORDER BY changed_at DESC, id DESC"), {"t": MASTER}).fetchone()
            ed = sys_conn.execute(text(
                "SELECT TOP 1 changed_at, changed_by, changed_columns FROM audit_log WHERE table_name=:t "
                "AND action_type='UPDATE' ORDER BY changed_at DESC, id DESC"), {"t": MASTER}).fetchone()
            if up:
                master["last_upload"] = {"at": ist(up[0]), "by": up[1], "rows": up[2]}
            if ed:
                master["last_edit"] = {"at": ist(ed[0]), "by": ed[1], "columns": ed[2]}
        except Exception as e:                      # the system DB missing must not hide the rest
            logger.warning(f"[facons store master] audit_log not read: {e}")
    return {"own": own, "store_master": master, "setting": {"cons_days_before_open": items["cons_days_before_open"]}}


def template_bytes() -> bytes:
    sample = pd.DataFrame([{"ST_CD": "ZZ01", "ACTIVE": 1, "CONS_DAYS": ""},
                           {"ST_CD": "ZZ02", "ACTIVE": 0, "CONS_DAYS": 15}],
                          columns=["ST_CD", "ACTIVE", "CONS_DAYS"])
    notes = pd.DataFrame([
        ["ST_CD", "Yes", f"Store code, exactly {CODE_LEN} characters. Name, RDC, HUB, status and opening date come from "
                         "the store master (Master_ALC_INPUT_ST_MASTER) as they are; a code not there is shown as EXTRA and gets nothing."],
        ["ACTIVE", "No", "1 = FA and CONS may go to the store, 0 = nothing goes. Blank = 1 for a new store, unchanged for an added one."],
        ["CONS_DAYS", "No", "This store's own X: CONS goes to a UPC store only from X days before its opening date. "
                            "Blank = the setting (Allocation › Rules). Leave the column out to keep each store's value."],
        ["", "", ""],
        ["Status", "", "UPC = not opened yet, OLD = opened — from the store master. An OLD store gets CONS whenever it is ACTIVE 1."],
        ["Priority", "", "Allocation priority = opening date, older store first."],
    ], columns=["Column", "Required", "Description"])
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        sample.to_excel(w, index=False, sheet_name="Upload")
        notes.to_excel(w, index=False, sheet_name="Instructions")
        for sh, widths in (("Upload", [12, 10, 12]), ("Instructions", [16, 12, 110])):
            ws = w.sheets[sh]
            for i, width in enumerate(widths):
                ws.column_dimensions[chr(65 + i)].width = width
    return buf.getvalue()
