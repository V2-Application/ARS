"""
mbq_overshoot_check.py

Regression check for the 2026-10-14 HW34/YBW_SWEATER_FS bug: NaN-poisoned
`round_ship.sum()` silently skipped the 5h2 mj_req_rem_dict decrement, so
TBL OPTs over-shipped MJ_MBQ_REV at the WERKS+MAJ_CAT grain.

One function. Count (WERKS, MAJ_CAT) cells of ONE session where
SUM(SHIP_QTY) > MJ_MBQ_REV. Not a hard failure — just logs the count so the
operator sees it in the session log.

Where the session's rows live: end_session() runs after Part 8.4 has parked
the run, so its rows are in ARS_ALLOC_PARKED / ARS_LISTING_WORKING_PARKED;
Approve moves them to *_HISTORY and deletes them from *_PARKED. A session is
in exactly one of the two, so PARKED UNION ALL HISTORY never double-counts and
the check also works when called for an already-approved session. Every read
is filtered by SESSION_ID (indexed on all four tables) — an unscoped scan of
the history tables would sum every past session and hold the session row in
RUNNING (blocking the next /generate) for the length of the scan.
"""
from __future__ import annotations

from typing import Dict, Any

from loguru import logger
from sqlalchemy import text

from app.database.session import get_data_engine


def check_mbq_overshoots(session_id: str) -> Dict[str, Any]:
    """Return overshoot stats for the session.

    Returns:
        {
          "session_id": str,
          "overshoot_cells": int,     # count of (WERKS, MAJ_CAT) cells overshooting
          "total_cells":    int,      # total cells with SHIP > 0
          "worst_overshoot": float,   # max (SUM(SHIP) - MJ_MBQ_REV) over overshooting cells, 0 if none
        }
        All counts are 0 and worst_overshoot=0.0 on query failure (best-effort).
    """
    out: Dict[str, Any] = {
        "session_id": session_id,
        "overshoot_cells": 0,
        "total_cells": 0,
        "worst_overshoot": 0.0,
    }
    sql = text("""
        WITH alloc AS (
            SELECT WERKS, MAJ_CAT, SHIP_QTY
            FROM ARS_ALLOC_PARKED WHERE SESSION_ID = :sid
            UNION ALL
            SELECT WERKS, MAJ_CAT, SHIP_QTY
            FROM ARS_ALLOC_HISTORY WHERE SESSION_ID = :sid
        ),
        ship AS (
            SELECT WERKS, MAJ_CAT,
                   SUM(ISNULL(SHIP_QTY, 0)) AS ship_sum
            FROM alloc
            GROUP BY WERKS, MAJ_CAT
            HAVING SUM(ISNULL(SHIP_QTY, 0)) > 0
        ),
        lw AS (
            SELECT WERKS, MAJ_CAT, MJ_MBQ_REV
            FROM ARS_LISTING_WORKING_PARKED WHERE SESSION_ID = :sid
            UNION ALL
            SELECT WERKS, MAJ_CAT, MJ_MBQ_REV
            FROM ARS_LISTING_WORKING_HISTORY WHERE SESSION_ID = :sid
        ),
        cap AS (
            SELECT WERKS, MAJ_CAT,
                   MAX(TRY_CAST(MJ_MBQ_REV AS FLOAT)) AS mbq_rev
            FROM lw
            GROUP BY WERKS, MAJ_CAT
        )
        SELECT
            COUNT(*)                                          AS total_cells,
            SUM(CASE WHEN s.ship_sum > c.mbq_rev
                     THEN 1 ELSE 0 END)                       AS overshoot_cells,
            ISNULL(MAX(CASE WHEN s.ship_sum > c.mbq_rev
                            THEN s.ship_sum - c.mbq_rev END), 0) AS worst
        FROM ship s
        LEFT JOIN cap c
          ON c.WERKS = s.WERKS AND c.MAJ_CAT = s.MAJ_CAT
    """)
    try:
        with get_data_engine().connect() as conn:
            row = conn.execute(sql, {"sid": session_id}).fetchone()
            if row:
                out["total_cells"] = int(row[0] or 0)
                out["overshoot_cells"] = int(row[1] or 0)
                out["worst_overshoot"] = float(row[2] or 0.0)
    except Exception as e:
        logger.warning(f"[mbq_overshoot_check] query failed for {session_id}: {e}")
    return out
