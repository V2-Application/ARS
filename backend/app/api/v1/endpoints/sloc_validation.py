"""
Store Stock - SLOC Settings API
Table: ARS_STORE_SLOC_SETTINGS (System DB)
  id INT IDENTITY PK | sloc NVARCHAR(50) UNIQUE | kpi NVARCHAR(200) | status NVARCHAR(20) | created_at | updated_at
  | category NVARCHAR(30) NULL — where the stock is (app.services.sloc_category); NULL = Auto, from the name
Table: ARS_SLOC_CATEGORY — the category list (code, label, stop_step …), managed here too
"""
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, validator
from sqlalchemy import text
from loguru import logger

from app.database.session import get_data_engine
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_current_user, require_access
from app.models.rbac import User
from app.services import sloc_category as cat

router       = APIRouter(prefix="/store-stock", tags=["Store Stock"])
TABLE        = "ARS_STORE_SLOC_SETTINGS"
OLD_TABLE    = "ARS_SLOC_SETTINGS"
VALID_STATUS = {"Active", "Inactive"}

# Settings → Roles › Data Validation › Store Sloc Validation (app/security/access_pages/data_validation.py)
PAGE = "STORE_SLOC"
CREATE = RequireAccess(PAGE, "CREATE")
EDIT = RequireAccess(PAGE, "EDIT")
DELETE = RequireAccess(PAGE, "DELETE")


# ── Schemas ──────────────────────────────────────────────────────────────────
class SlocSetting(BaseModel):
    sloc:   str
    kpi:    Optional[str] = None
    status: str = "Active"
    category: Optional[str] = None      # absent = leave as is; "" / AUTO = from the name
    @validator("status")
    def _chk(cls, v):
        if v not in VALID_STATUS: raise ValueError("status must be Active or Inactive")
        return v
    @validator("category")
    def _cat(cls, v):        # checked against the category list when saved
        return v if v is None else str(v).strip().upper()

class BulkUpdateItem(BaseModel):
    sloc:   str
    kpi:    Optional[str] = None
    status: str = "Active"
    category: Optional[str] = None      # absent = leave as is; "" / AUTO = from the name
    @validator("status")
    def _chk(cls, v):
        if v not in VALID_STATUS: raise ValueError("status must be Active or Inactive")
        return v
    @validator("category")
    def _cat(cls, v):        # checked against the category list when saved
        return v if v is None else str(v).strip().upper()

class BulkUpdateRequest(BaseModel):
    items: List[BulkUpdateItem]

class CategoryIn(BaseModel):
    label: str
    step:  Optional[int] = None         # 1–4 = stop step; None = has left the RDC
    code:  Optional[str] = None         # new only — made from the label when blank


def _uname(user: User) -> str:
    return getattr(user, "username", None) or getattr(user, "email", None) or "system"


def _key(sloc) -> str:
    """How two SLOC names are matched: trimmed, case ignored — the way SQL Server compares
    them (Rep_Data is case-insensitive, so the UNIQUE sloc index, the save's WHERE sloc=:sloc
    and the grid's ET_STORE_STOCK join already treat 'LAST 30-DAYS_Sale_Q' and
    'LAST 30-DAYS_SALE_Q' as one SLOC). Matching exactly here showed a saved SLOC as New
    for ever once the feed changed its spelling."""
    return str(sloc).strip().upper()


def _require_row_access(user: User, saved: dict, rows) -> None:
    """rows = [(sloc, kpi, status, category)], category as _checked returns it (None = left
    as is). Setting up a new SLOC or changing a saved one's KPI / category needs Edit;
    switching a saved SLOC Active ↔ Inactive needs Active / Inactive."""
    edit = status = False
    for sloc, kpi, st, category in rows:
        old = saved.get(_key(sloc))
        if old is None:
            edit = True
            continue
        edit |= (kpi or "") != (old["kpi"] or "") or (category is not None and category != (old["category"] or ""))
        status |= st != old["status"]
    if edit:
        require_access(user, PAGE, "EDIT", "Setting up a SLOC or changing its KPI / category")
    if status:
        require_access(user, PAGE, "STATUS", "Switching a SLOC Active / Inactive")


def _checked(category, codes) -> Optional[str]:
    """None = leave as is; "" = back to Auto; else a code on the list (400 otherwise)."""
    if category is None:
        return None
    try:
        return cat.clean(category, codes) or ""
    except ValueError as e:
        raise HTTPException(400, detail=str(e))


# ── DDL helpers (each step in its own batch – SQL Server parse-time safety) ──
def _run(conn, sql, params=None):
    """Execute one SQL batch and commit."""
    if params:
        conn.execute(text(sql), params)
    else:
        conn.execute(text(sql))
    conn.commit()

def _ensure_table(engine):
    """
    Auto-create / auto-migrate ARS_STORE_SLOC_SETTINGS.
    Each ALTER/CREATE is a separate execute() so SQL Server never compiles
    a batch that references columns which don't exist yet.
    """
    with engine.connect() as c:

        # ── Step 1: rename old table (nested IF is required – SQL Server has no IF…AND) ──
        _run(c, f"""
            IF EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{OLD_TABLE}')
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{TABLE}')
                BEGIN
                    EXEC sp_rename '{OLD_TABLE}', '{TABLE}'
                END
            END
        """)

        # ── Step 2: create fresh if still missing ────────────────────────────
        _run(c, f"""
            IF NOT EXISTS (SELECT 1 FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='{TABLE}')
            BEGIN
                CREATE TABLE {TABLE} (
                    id         INT IDENTITY(1,1) PRIMARY KEY,
                    sloc       NVARCHAR(50)  NOT NULL,
                    kpi        NVARCHAR(200) NULL,
                    status     NVARCHAR(20)  NOT NULL DEFAULT 'Active',
                    created_at DATETIME      NOT NULL DEFAULT GETDATE(),
                    updated_at DATETIME      NOT NULL DEFAULT GETDATE(),
                    CONSTRAINT UQ_{TABLE}_sloc UNIQUE (sloc)
                )
            END
        """)

        # ── Step 3: add status column if missing (NULL first, set default after) ──
        _run(c, f"""
            IF NOT EXISTS (
                SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_NAME='{TABLE}' AND COLUMN_NAME='status'
            )
            BEGIN
                ALTER TABLE {TABLE} ADD status NVARCHAR(20) NULL
            END
        """)

        # ── Step 4: copy is_active→status via dynamic SQL (avoids parse-time error) ──
        _run(c, f"""
            IF EXISTS (
                SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_NAME='{TABLE}' AND COLUMN_NAME='is_active'
            )
            BEGIN
                EXEC('UPDATE {TABLE} SET status = CASE WHEN is_active=1 THEN ''Active'' ELSE ''Inactive'' END')
            END
        """)

        # ── Step 5: fill any remaining NULLs in status ───────────────────────
        _run(c, f"UPDATE {TABLE} SET status='Active' WHERE status IS NULL")

        # ── Step 6: drop DEFAULT constraint on is_active FIRST ───────────────
        # SQL Server blocks DROP COLUMN when a DEFAULT constraint exists.
        # Find the auto-generated constraint name and drop it via dynamic SQL.
        _run(c, f"""
            IF EXISTS (
                SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_NAME='{TABLE}' AND COLUMN_NAME='is_active'
            )
            BEGIN
                DECLARE @con NVARCHAR(256)
                SELECT @con = dc.name
                FROM sys.default_constraints dc
                JOIN sys.columns col
                  ON dc.parent_object_id = col.object_id
                 AND dc.parent_column_id = col.column_id
                JOIN sys.tables t ON col.object_id = t.object_id
                WHERE t.name = '{TABLE}' AND col.name = 'is_active'
                IF @con IS NOT NULL
                    EXEC('ALTER TABLE {TABLE} DROP CONSTRAINT [' + @con + ']')
            END
        """)

        # ── Step 7: now drop the column safely ───────────────────────────────
        _run(c, f"""
            IF EXISTS (
                SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_NAME='{TABLE}' AND COLUMN_NAME='is_active'
            )
            BEGIN
                ALTER TABLE {TABLE} DROP COLUMN is_active
            END
        """)

        # ── Step 8: SLOC category (NULL = derived from the name) ─────────────
        _run(c, f"""
            IF NOT EXISTS (
                SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_NAME='{TABLE}' AND COLUMN_NAME='category'
            )
            BEGIN
                ALTER TABLE {TABLE} ADD category NVARCHAR(30) NULL
            END
        """)

        # ── Step 9: the category list (seeded with the built-ins) ─────────────
        cat.ensure_table(c)
        c.commit()


def _find_date_column(engine) -> Optional[str]:
    """Return the date column in ET_STORE_STOCK — by type first, then by name."""
    try:
        with engine.connect() as conn:
            # 1) Try columns with date/datetime type
            row = conn.execute(text("""
                SELECT TOP 1 COLUMN_NAME
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_NAME = 'ET_STORE_STOCK'
                  AND DATA_TYPE IN ('date','datetime','datetime2','smalldatetime')
                ORDER BY ORDINAL_POSITION
            """)).fetchone()
            if row:
                return row[0]

            # 2) Try well-known date column names (any type — could be varchar)
            row = conn.execute(text("""
                SELECT TOP 1 COLUMN_NAME
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_NAME = 'ET_STORE_STOCK'
                  AND UPPER(COLUMN_NAME) IN ('DATE','BUDAT','ERDAT','REPORT_DATE',
                       'POSTING_DATE','DOC_DATE','CREATED_DATE','UPDATED_AT')
                ORDER BY ORDINAL_POSITION
            """)).fetchone()
            if row:
                return row[0]

        return None
    except Exception as e:
        logger.warning(f"_find_date_column error: {e}")
        return None


def _safe_iso(val) -> Optional[str]:
    """Convert a date value (could be date, datetime, or string) to ISO string."""
    if val is None:
        return None
    if hasattr(val, 'isoformat'):
        return val.isoformat()
    # Try parsing string dates
    s = str(val).strip()
    if not s:
        return None
    try:
        from datetime import datetime
        for fmt in ('%Y-%m-%d', '%Y%m%d', '%d/%m/%Y', '%d-%m-%Y', '%Y-%m-%d %H:%M:%S'):
            try:
                return datetime.strptime(s, fmt).date().isoformat()
            except ValueError:
                continue
    except Exception:
        pass
    return s  # Return as-is if can't parse


def _fetch_distinct_slocs(data_engine) -> List[dict]:
    """Return list of {sloc, report_date} from ET_STORE_STOCK."""
    try:
        date_col = _find_date_column(data_engine)
        with data_engine.connect() as conn:
            if date_col:
                rows = conn.execute(text(
                    f"SELECT sloc, MAX([{date_col}]) AS report_date "
                    f"FROM ET_STORE_STOCK WITH (NOLOCK) GROUP BY sloc ORDER BY sloc ASC"
                )).fetchall()
                slocs = [{"sloc": str(r[0]), "report_date": _safe_iso(r[1])}
                         for r in rows if r[0] is not None]
            else:
                rows = conn.execute(text(
                    "SELECT DISTINCT sloc FROM ET_STORE_STOCK WITH (NOLOCK) ORDER BY sloc ASC"
                )).fetchall()
                slocs = [{"sloc": str(r[0]), "report_date": None}
                         for r in rows if r[0] is not None]

        # Add PEND_ALC as virtual SLOC if ARS_pend_alc table exists
        with data_engine.connect() as conn:
            pend_exists = conn.execute(text(
                "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='ARS_pend_alc'"
            )).scalar()
            existing = {s["sloc"] for s in slocs}
            if pend_exists and 'PEND_ALC' not in existing:
                slocs.append({"sloc": "PEND_ALC", "report_date": None})

        return slocs
    except Exception as e:
        logger.error(f"ET_STORE_STOCK query failed: {e}")
        raise


def _fetch_saved(engine, codes) -> dict:
    """_key(sloc) → the saved row; its "sloc" keeps the spelling stored in the table."""
    with engine.connect() as conn:
        cat_col = "category" if cat.has_column(conn) else "NULL"
        rows = conn.execute(text(
            f"SELECT id, sloc, kpi, status, created_at, updated_at, {cat_col} AS category FROM {TABLE}"
        )).fetchall()
    return {
        _key(r[1]): {
            "id": r[0], "sloc": str(r[1]), "kpi": r[2],
            "status": r[3] if r[3] in VALID_STATUS else "Active",
            "created_at": r[4], "updated_at": r[5],
            "category": r[6] if r[6] in codes else None,
        }
        for r in rows
    }


# category: only touched when the request carries it ("" → back to the default).
# WHERE sloc=:sloc ignores case, so a saved SLOC the feed now spells differently is
# updated, not inserted again; sloc=:sloc then stores the spelling the page shows (the feed's).
_UPSERT = f"""
    IF EXISTS (SELECT 1 FROM {TABLE} WHERE sloc=:sloc)
        UPDATE {TABLE} SET sloc=:sloc, kpi=:kpi, status=:status, updated_at=GETDATE(),
               category = CASE WHEN :cat_set = 1 THEN NULLIF(:category, '') ELSE category END
        WHERE sloc=:sloc
    ELSE
        INSERT INTO {TABLE}(sloc,kpi,status,category,created_at,updated_at)
        VALUES(:sloc,:kpi,:status,NULLIF(:category, ''),GETDATE(),GETDATE())
"""


def _upsert_params(sloc, kpi, status, category) -> dict:
    return {"sloc": sloc, "kpi": kpi, "status": status,
            "cat_set": 0 if category is None else 1, "category": category or ""}


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/sloc-settings", response_model=APIResponse)
def get_sloc_settings(current_user: User = Depends(get_current_user)):
    de = get_data_engine()   # ARS_STORE_SLOC_SETTINGS lives in Rep_data

    try:
        _ensure_table(de)
    except Exception as e:
        logger.error(f"_ensure_table failed: {e}")
        raise HTTPException(500, detail=f"DB schema setup failed: {e}")

    try:
        slocs = _fetch_distinct_slocs(de)
    except Exception as e:
        raise HTTPException(500, detail=f"Failed to read ET_STORE_STOCK: {e}")

    try:
        with de.connect() as conn:
            cats = cat.load(conn)
            used = cat.usage(conn, cats)
        codes = cat.codes_of(cats)
        saved = _fetch_saved(de, codes)
    except Exception as e:
        raise HTTPException(500, detail=f"Failed to read {TABLE}: {e}")

    # slocs is now a list of {"sloc": ..., "report_date": ...}
    feed_keys = {_key(s["sloc"]) for s in slocs}

    result = []
    for entry in slocs:
        s = entry["sloc"]
        old = saved.get(_key(s))
        if old is not None:
            # shown (and saved back) with the feed's spelling; saved_as = the stored one
            # when it differs, e.g. 'LAST 30-DAYS_Sale_Q' saved, 'LAST 30-DAYS_SALE_Q' in the feed
            result.append({**old, "sloc": s, "report_date": entry["report_date"], "is_new": False,
                           "saved_as": old["sloc"] if old["sloc"] != s else None,
                           "category_default": cat.default_category(s, codes)})
        else:
            result.append({"id": None, "sloc": s, "kpi": None, "status": "New", "category": None,
                           "category_default": cat.default_category(s, codes),
                           "report_date": entry["report_date"],
                           "created_at": None, "updated_at": None, "is_new": True})

    # saved SLOCs the stock feed no longer has (e.g. grid-only buckets such as
    # ST_STK_V07_QTY / ADHOC) — listed too, so their category can be managed here
    for k, v in saved.items():
        if k not in feed_keys:
            result.append({**v, "report_date": None, "is_new": False, "not_in_feed": True,
                           "category_default": cat.default_category(v["sloc"], codes)})

    new_count = sum(1 for r in result if r["is_new"])

    # Global max date across all SLOCs for freshness alert
    all_dates = [e["report_date"] for e in slocs if e["report_date"]]
    data_date = max(all_dates) if all_dates else None

    return APIResponse(success=True,
        message=f"Loaded {len(result)} SLOC entries ({new_count} new)",
        data={"items": result, "total": len(result), "data_date": data_date,
              "categories": _cat_rows(cats, used), "steps": cat.STEPS})


def _cat_rows(cats, used) -> list:
    return [{**k, "in_use": len(used.get(k["code"], []))} for k in cats]


# access: read — only lists SLOCs in ET_STORE_STOCK not saved yet; Save Changes stores them
@router.post("/sync", response_model=APIResponse)
def sync_slocs(current_user: User = Depends(get_current_user)):
    """Check for new SLOCs in ET_STORE_STOCK (read-only, no DB writes).
    New SLOCs are shown in the GET response as 'New' status until the user
    explicitly saves them via Save Changes."""
    de = get_data_engine()
    try:
        _ensure_table(de)
    except Exception as e:
        raise HTTPException(500, detail=f"DB schema setup failed: {e}")

    try:
        slocs = _fetch_distinct_slocs(de)
    except Exception as e:
        raise HTTPException(500, detail=f"Failed to read ET_STORE_STOCK: {e}")

    with de.connect() as conn:
        codes = cat.codes_of(cat.load(conn))
    saved     = _fetch_saved(de, codes)
    new_slocs = [s["sloc"] for s in slocs if _key(s["sloc"]) not in saved]

    return APIResponse(success=True,
        message=f"Sync check complete. {len(new_slocs)} new SLOC(s) found.",
        data={"new_count": len(new_slocs), "new_slocs": new_slocs})


@router.put("/sloc-settings/{sloc}", response_model=APIResponse)
def update_sloc_setting(sloc: str, payload: SlocSetting,
                        current_user: User = Depends(get_current_user)):
    de = get_data_engine()   # ARS_STORE_SLOC_SETTINGS lives in Rep_data
    try: _ensure_table(de)
    except Exception as e: raise HTTPException(500, detail=str(e))

    with de.connect() as conn:
        codes = cat.codes_of(cat.load(conn))
        category = _checked(payload.category, codes)
        _require_row_access(current_user, _fetch_saved(de, codes),
                            [(sloc, payload.kpi, payload.status, category)])
        conn.execute(text(_UPSERT), _upsert_params(sloc, payload.kpi, payload.status, category))
        conn.commit()
    return APIResponse(success=True, message=f"SLOC '{sloc}' updated.",
                       data={"sloc": sloc, "kpi": payload.kpi, "status": payload.status,
                             "category": category})


@router.put("/sloc-settings", response_model=APIResponse)
def bulk_update(payload: BulkUpdateRequest, current_user: User = Depends(get_current_user)):
    de = get_data_engine()   # ARS_STORE_SLOC_SETTINGS lives in Rep_data
    try: _ensure_table(de)
    except Exception as e: raise HTTPException(500, detail=str(e))

    with de.connect() as conn:
        codes = cat.codes_of(cat.load(conn))
        checked = [_checked(item.category, codes) for item in payload.items]   # all or nothing
        _require_row_access(current_user, _fetch_saved(de, codes),
                            [(i.sloc, i.kpi, i.status, c) for i, c in zip(payload.items, checked)])
        for item, category in zip(payload.items, checked):
            conn.execute(text(_UPSERT), _upsert_params(item.sloc, item.kpi, item.status, category))
        conn.commit()
    return APIResponse(success=True, message=f"{len(payload.items)} SLOC(s) updated.",
                       data={"updated_count": len(payload.items)})


# ── Category list (ARS_SLOC_CATEGORY) ─────────────────────────────────────────
def _cat_call(fn, *args, **kw):
    """Run one category change in its own transaction; 400 / 404 on a refusal."""
    de = get_data_engine()
    try: _ensure_table(de)
    except Exception as e: raise HTTPException(500, detail=str(e))
    with de.connect() as conn:
        try:
            out = fn(conn, *args, **kw)
        except LookupError as e:
            conn.rollback(); raise HTTPException(404, detail=str(e))
        except ValueError as e:
            conn.rollback(); raise HTTPException(400, detail=str(e))
        conn.commit()
        cats = cat.load(conn)
        rows = _cat_rows(cats, cat.usage(conn, cats))
    return out, rows


@router.get("/sloc-categories", response_model=APIResponse)
def list_categories(current_user: User = Depends(get_current_user)):
    _, rows = _cat_call(lambda conn: None)
    return APIResponse(success=True, message=f"{len(rows)} categories", data={"items": rows, "steps": cat.STEPS})


@router.post("/sloc-categories", response_model=APIResponse)
def add_category(payload: CategoryIn, current_user: User = Depends(CREATE)):
    out, rows = _cat_call(cat.add, payload.label, payload.step, payload.code, user=_uname(current_user))
    logger.info(f"SLOC category added {out} by {_uname(current_user)}")
    return APIResponse(success=True, message=f"Category '{out['label']}' ({out['code']}) added.",
                       data={"item": out, "items": rows})


@router.put("/sloc-categories/{code}", response_model=APIResponse)
def edit_category(code: str, payload: CategoryIn, current_user: User = Depends(EDIT)):
    out, rows = _cat_call(cat.edit, code, payload.label, payload.step, user=_uname(current_user))
    logger.info(f"SLOC category edited {out} by {_uname(current_user)}")
    return APIResponse(success=True, message=f"Category {out['code']} saved.", data={"item": out, "items": rows})


@router.delete("/sloc-categories/{code}", response_model=APIResponse)
def remove_category(code: str, current_user: User = Depends(DELETE)):
    _, rows = _cat_call(cat.remove, code)
    logger.info(f"SLOC category removed {code} by {_uname(current_user)}")
    return APIResponse(success=True, message=f"Category {code.upper()} removed.", data={"items": rows})
