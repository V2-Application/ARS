"""
MIX factor (MIX_F) — option slot plan, Phase 2 setting.

How many more pieces a MIX slot holds than a normal option slot. From Phase 3
(slot counter) a wall gives its MIX pieces

    MIX slots = MIX pieces ÷ (ACS_D × MIX_F)

e.g. HN42 YBW_PYJAMA, 34 MIX pieces, ACS_D 12: MIX_F 1.0 → 3 slots, 1.2 → 2,
1.5 → 2, 2.0 → 1. In Phase 2 the value is only stamped on every MIX line
(column MIX_F) and recorded with the run; nothing reads it yet, so it changes
no quantity.

Where the value comes from (read once at run start, so the whole run uses the
same values):
    1. ARS_MIX_FACTOR row for the line's MAJ_CAT (Listing page › MIX factor ›
       per category), else
    2. the Listing page's MIX factor (run setting listing.mix_factor, default 1.2).

Every change to ARS_MIX_FACTOR is written to ARS_MIX_FACTOR_LOG (who, when IST,
old → new). Times: SYSDATETIME() (the SQL Server clock is IST).
"""
import math
from typing import Any, Callable, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

TABLE = "ARS_MIX_FACTOR"
LOG_TABLE = "ARS_MIX_FACTOR_LOG"
COL = "MIX_F"
DEFAULT = 1.2
MIN = 0.5
MAX = 5.0

_DDL = [
    f"""
    IF OBJECT_ID('{TABLE}', 'U') IS NULL
    CREATE TABLE [{TABLE}] (
        [MAJ_CAT]     NVARCHAR(100) NOT NULL PRIMARY KEY,
        [MIX_FACTOR]  FLOAT         NOT NULL,
        [REMARKS]     NVARCHAR(500) NULL,
        [UPDATED_BY]  NVARCHAR(100) NULL,
        [UPDATED_AT]  DATETIME      NOT NULL DEFAULT SYSDATETIME()
    )
    """,
    f"""
    IF OBJECT_ID('{LOG_TABLE}', 'U') IS NULL
    CREATE TABLE [{LOG_TABLE}] (
        [LOG_ID]      BIGINT IDENTITY(1,1) PRIMARY KEY,
        [MAJ_CAT]     NVARCHAR(100) NOT NULL,
        [ACTION]      NVARCHAR(10)  NOT NULL,
        [OLD_FACTOR]  FLOAT         NULL,
        [NEW_FACTOR]  FLOAT         NULL,
        [REMARKS]     NVARCHAR(500) NULL,
        [CHANGED_BY]  NVARCHAR(100) NULL,
        [CHANGED_AT]  DATETIME      NOT NULL DEFAULT SYSDATETIME()
    )
    """,
]


def validate(value: Any) -> float:
    """A number from MIN to MAX, kept to 2 decimals. ValueError otherwise."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"MIX factor must be a number from {MIN} to {MAX}")
    if math.isnan(v) or math.isinf(v) or v < MIN or v > MAX:
        raise ValueError(f"MIX factor must be from {MIN} to {MAX} (got {value})")
    return round(v, 2)


def clean_cat(maj_cat: Any) -> str:
    c = str(maj_cat or "").strip()
    if not c:
        raise ValueError("MAJ_CAT is required")
    if len(c) > 100:
        raise ValueError("MAJ_CAT is longer than 100 characters")
    return c


def ensure_tables(conn) -> None:
    for sql in _DDL:
        conn.execute(text(sql))
    conn.commit()


def _exists(conn, name: str) -> bool:
    return bool(conn.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": name}).scalar())


def load(conn) -> Dict[str, float]:
    """{MAJ_CAT: factor} — read-only; {} when the table is not there yet."""
    if not _exists(conn, TABLE):
        return {}
    rows = conn.execute(text(
        f"SELECT [MAJ_CAT], [MIX_FACTOR] FROM [{TABLE}] WITH (NOLOCK)"
    )).fetchall()
    out = {}
    for cat, val in rows:
        try:
            out[str(cat).strip()] = validate(val)
        except ValueError:
            logger.warning(f"{TABLE}: {cat} has {val!r}, outside {MIN}–{MAX} — skipped")
    return out


def rows(conn) -> List[Dict[str, Any]]:
    if not _exists(conn, TABLE):
        return []
    res = conn.execute(text(
        f"SELECT [MAJ_CAT], [MIX_FACTOR], [REMARKS], [UPDATED_BY], [UPDATED_AT] "
        f"FROM [{TABLE}] WITH (NOLOCK) ORDER BY [MAJ_CAT]"
    )).fetchall()
    return [{"MAJ_CAT": r[0], "MIX_FACTOR": r[1], "REMARKS": r[2],
             "UPDATED_BY": r[3], "UPDATED_AT": r[4]} for r in res]


def log_rows(conn, maj_cat: Optional[str] = None, limit: int = 500) -> List[Dict[str, Any]]:
    if not _exists(conn, LOG_TABLE):
        return []
    where, params = "", {"n": int(max(1, min(limit, 5000)))}
    if maj_cat:
        where, params["c"] = "WHERE [MAJ_CAT] = :c", str(maj_cat).strip()
    res = conn.execute(text(
        f"SELECT TOP (:n) [LOG_ID], [MAJ_CAT], [ACTION], [OLD_FACTOR], [NEW_FACTOR], "
        f"[REMARKS], [CHANGED_BY], [CHANGED_AT] FROM [{LOG_TABLE}] WITH (NOLOCK) {where} "
        f"ORDER BY [LOG_ID] DESC"
    ), params).fetchall()
    keys = ("LOG_ID", "MAJ_CAT", "ACTION", "OLD_FACTOR", "NEW_FACTOR", "REMARKS",
            "CHANGED_BY", "CHANGED_AT")
    return [dict(zip(keys, r)) for r in res]


def upsert(conn, maj_cat: Any, value: Any, user: Optional[str],
           remarks: Optional[str] = None) -> Dict[str, Any]:
    """Add or change one category's factor. Returns {action, old, new}.
    Same value and remarks → action 'SAME', nothing written."""
    cat, new = clean_cat(maj_cat), validate(value)
    rem = (str(remarks).strip()[:500] or None) if remarks is not None else None
    ensure_tables(conn)
    old = conn.execute(text(
        f"SELECT [MIX_FACTOR], [REMARKS] FROM [{TABLE}] WITH (UPDLOCK, HOLDLOCK) WHERE [MAJ_CAT] = :c"
    ), {"c": cat}).fetchone()
    if old is not None and float(old[0]) == new and (old[1] or None) == rem:
        conn.rollback()
        return {"action": "SAME", "old": float(old[0]), "new": new}
    if old is None:
        action = "ADD"
        conn.execute(text(
            f"INSERT INTO [{TABLE}] ([MAJ_CAT], [MIX_FACTOR], [REMARKS], [UPDATED_BY], [UPDATED_AT]) "
            f"VALUES (:c, :v, :r, :u, SYSDATETIME())"
        ), {"c": cat, "v": new, "r": rem, "u": user})
    else:
        action = "EDIT"
        conn.execute(text(
            f"UPDATE [{TABLE}] SET [MIX_FACTOR] = :v, [REMARKS] = :r, [UPDATED_BY] = :u, "
            f"[UPDATED_AT] = SYSDATETIME() WHERE [MAJ_CAT] = :c"
        ), {"c": cat, "v": new, "r": rem, "u": user})
    conn.execute(text(
        f"INSERT INTO [{LOG_TABLE}] ([MAJ_CAT], [ACTION], [OLD_FACTOR], [NEW_FACTOR], [REMARKS], "
        f"[CHANGED_BY], [CHANGED_AT]) VALUES (:c, :a, :o, :n, :r, :u, SYSDATETIME())"
    ), {"c": cat, "a": action, "o": (float(old[0]) if old is not None else None),
        "n": new, "r": rem, "u": user})
    conn.commit()
    return {"action": action, "old": (float(old[0]) if old is not None else None), "new": new}


def delete(conn, maj_cat: Any, user: Optional[str]) -> Optional[float]:
    """Remove one category's own value (it then uses the page default).
    Returns the removed factor, None when there was no row."""
    cat = clean_cat(maj_cat)
    ensure_tables(conn)
    old = conn.execute(text(
        f"SELECT [MIX_FACTOR] FROM [{TABLE}] WITH (UPDLOCK, HOLDLOCK) WHERE [MAJ_CAT] = :c"
    ), {"c": cat}).fetchone()
    if old is None:
        conn.rollback()
        return None
    conn.execute(text(f"DELETE FROM [{TABLE}] WHERE [MAJ_CAT] = :c"), {"c": cat})
    conn.execute(text(
        f"INSERT INTO [{LOG_TABLE}] ([MAJ_CAT], [ACTION], [OLD_FACTOR], [NEW_FACTOR], "
        f"[CHANGED_BY], [CHANGED_AT]) VALUES (:c, 'DELETE', :o, NULL, :u, SYSDATETIME())"
    ), {"c": cat, "o": float(old[0]), "u": user})
    conn.commit()
    return float(old[0])


# ── listing run ─────────────────────────────────────────────────────────────
def stamp(conn, run: Callable[[Any, str], Any], listing_table: str,
          default: float, cats: Dict[str, float]) -> int:
    """Add MIX_F to the listing and write it on every MIX line: the category's
    own value, else the default. Other rows stay NULL. Returns lines stamped."""
    try:
        run(conn, f"ALTER TABLE [{listing_table}] ADD [{COL}] FLOAT NULL")
    except Exception:
        pass  # column exists
    params: Dict[str, Any] = {"d": float(default)}
    case = ":d"
    if cats:
        whens = []
        for i, (cat, val) in enumerate(sorted(cats.items())):
            params[f"c{i}"], params[f"v{i}"] = cat, float(val)
            whens.append(f"WHEN :c{i} THEN :v{i}")
        case = f"CASE LTRIM(RTRIM([MAJ_CAT])) {' '.join(whens)} ELSE :d END"
    res = conn.execute(text(
        f"UPDATE [{listing_table}] SET [{COL}] = {case} WHERE [OPT_TYPE] = 'MIX'"
    ), params)
    conn.commit()
    return int(res.rowcount or 0)
