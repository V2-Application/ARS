#!/usr/bin/env python
"""
Migration 048 — correct DO_RECEIVED / STATUS / LAST_DO_AT on ARS_BDC_HISTORY (2026-12-15).

Until the DO upload fix of 2026-12-15 a DO closed its BDC line (CONFIRMED) before the DO qty was written, so
DO_RECEIVED stayed 0, and the BDC NO match had no store, so a DO qty went to other stores' lines and a DO qty 0
cancelled every store's line. ARS_PEND_ALC was always right. This script works out the real DO qty per BDC line
from the uploads themselves (ARS_PEND_ALC_OPERATIONS, OP_TYPE 'DO', not reverted) and writes it on the line.

  python scripts/048_bdc_do_received.py status                    # what is wrong (read only)
  python scripts/048_bdc_do_received.py apply --yes               # back up the changed lines, then correct them
  python scripts/048_bdc_do_received.py undo --run "<RUN_AT>" --yes
  … --since 2026-10-26        only BDCs made on or after that day (status and apply)

Rules (user, 2026-12-15):
  DO qty of a key = what the upload took from pending for SRC_RDC + store + article, plus its overflow there.
  It goes on the lines that upload settled, oldest BDC first, never above BDC_QTY.
  full = CONFIRMED · short = CLOSED_PARTIAL · none = CANCELLED (LAST_DO_AT empty).
Only lines settled by an upload made with the OLD code are touched (its payload has `auto_history_closes`; the new
code's has not). OPEN lines stay OPEN; lines cancelled by Adhoc Close or on the Open BDC Report are not touched.
An OPEN line with a DO qty (the old code's revert of a corrected upload) goes back to 0.

Run it again after the fixed code is deployed: uploads made by the old code in between are corrected then, and
lines already right are left alone. Old values are kept in ARS_BDC_HISTORY_DO_FIX, one RUN_AT per run.
Writes go in short steps of 4,000 lines. Run from backend/ (its .env picks the database).
"""
import argparse
import datetime
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HIST, PEND, OPS, BAK = "dbo.ARS_BDC_HISTORY", "dbo.ARS_PEND_ALC", "dbo.ARS_PEND_ALC_OPERATIONS", "dbo.ARS_BDC_HISTORY_DO_FIX"
STEP = 4000
_D = "COLLATE DATABASE_DEFAULT"
_SRC = "COALESCE(NULLIF({a}.SRC_RDC, ''), {a}.RDC)"


def build(cur, say=lambda m: None, since: str = "1900-01-01") -> int:
    """Fill #fix with every line of a BDC made on or after `since` whose stored values differ from the real ones.
    Reads only."""
    cur.execute("SET NOCOUNT ON; SET LOCK_TIMEOUT 30000;")
    cur.execute(f"""
        IF OBJECT_ID('tempdb..#pu')  IS NOT NULL DROP TABLE #pu;
        IF OBJECT_ID('tempdb..#dq')  IS NOT NULL DROP TABLE #dq;
        IF OBJECT_ID('tempdb..#ln')  IS NOT NULL DROP TABLE #ln;
        IF OBJECT_ID('tempdb..#fix') IS NOT NULL DROP TABLE #fix;
        CREATE TABLE #pu (pid BIGINT NOT NULL, qty FLOAT NOT NULL);
        CREATE TABLE #dq (op_id BIGINT NOT NULL, src NVARCHAR(20) {_D}, st NVARCHAR(20) {_D}, art NVARCHAR(30) {_D}, qty FLOAT NOT NULL);
        CREATE TABLE #ln (op_id BIGINT NOT NULL, op_date DATETIME NOT NULL, hid BIGINT NOT NULL);
    """)
    cur.execute(f"SELECT MIN(BDC_DATE) FROM {HIST} WHERE BDC_DATE >= CAST(? AS DATE)", since)
    first = cur.fetchone()[0]
    if first is not None:
        cur.execute(f"SELECT OP_ID, OP_DATE FROM {OPS} WHERE OP_TYPE = 'DO' AND REVERTED_AT IS NULL AND OP_DATE >= ? ORDER BY OP_ID", first)
        ops = cur.fetchall()
    else:
        ops = []
    say(f"DO uploads to read: {len(ops)} (since the first BDC, {first})")
    for i, (op, at) in enumerate(ops, 1):
        # the lines this upload settled; none = new code's upload, or no BDC line at all → nothing to correct
        cur.execute(f"""
            INSERT INTO #ln (op_id, op_date, hid)
            SELECT DISTINCT o.OP_ID, o.OP_DATE, x.hid
              FROM {OPS} o
             CROSS APPLY (SELECT hid FROM OPENJSON(o.PAYLOAD, '$.history_updates')     WITH (hid BIGINT '$.history_id')
                          UNION ALL
                          SELECT hid FROM OPENJSON(o.PAYLOAD, '$.auto_history_closes') WITH (hid BIGINT '$.history_id')) x
             WHERE o.OP_ID = ? AND JSON_QUERY(o.PAYLOAD, '$.auto_history_closes') IS NOT NULL
            OPTION (MAXDOP 2)""", op)
        cur.execute("SELECT COUNT(*) FROM #ln WHERE op_id = ?", op)
        if cur.fetchone()[0]:
            cur.execute("TRUNCATE TABLE #pu")
            cur.execute(f"""
                INSERT INTO #pu (pid, qty)
                SELECT j.pid, SUM(j.qty) FROM {OPS} o
                 CROSS APPLY OPENJSON(o.PAYLOAD, '$.pend_updates') WITH (pid BIGINT '$.pend_alc_id', qty FLOAT '$.qty_added') j
                 WHERE o.OP_ID = ? GROUP BY j.pid OPTION (MAXDOP 2)""", op)
            cur.execute(f"""
                INSERT INTO #dq (op_id, src, st, art, qty)
                SELECT ?, {_SRC.format(a='P')}, ISNULL(P.ST_CD, ''), P.ARTICLE_NUMBER, u.qty
                  FROM #pu u JOIN {PEND} P ON P.ID = u.pid OPTION (MAXDOP 2)""", op)
            cur.execute("""SELECT COUNT(*) FROM #pu""")
            n_pu = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM #dq WHERE op_id = ?", op)
            if cur.fetchone()[0] != n_pu:
                raise SystemExit(f"DO upload {op}: pending rows of its log are gone from {PEND} — stopped, nothing written")
            cur.execute(f"""
                INSERT INTO #dq (op_id, src, st, art, qty)
                SELECT o.OP_ID, j.rdc, j.st_cd, j.art, j.q FROM {OPS} o
                 CROSS APPLY OPENJSON(o.PAYLOAD, '$.overflow_rows')
                       WITH (rdc NVARCHAR(20), st_cd NVARCHAR(20), art NVARCHAR(30), q FLOAT '$.overflow_qty') j
                 WHERE o.OP_ID = ? AND ISNULL(j.st_cd, '') <> '' AND j.q > 0 OPTION (MAXDOP 2)""", op)
        if i % 50 == 0:
            say(f"  read {i} of {len(ops)}")
    cur.execute("CREATE CLUSTERED INDEX cx ON #ln (hid)")
    cur.execute("CREATE CLUSTERED INDEX cx ON #dq (src, st, art, op_id)")
    cur.execute(f"""
        ;WITH d AS (SELECT op_id, src, st, art, SUM(qty) AS qty FROM #dq GROUP BY op_id, src, st, art),
        l AS (
            SELECT H.ID, H.BDC_DATE, H.BDC_QTY, H.DO_RECEIVED, H.STATUS, H.LAST_DO_AT, t.op_id, t.op_date,
                   ISNULL(d.qty, 0) AS qty,
                   SUM(H.BDC_QTY) OVER (PARTITION BY t.op_id, {_SRC.format(a='H')}, ISNULL(H.ST_CD, ''), H.ARTICLE_NUMBER
                                        ORDER BY H.BDC_DATE, H.ID ROWS UNBOUNDED PRECEDING) AS upto
              FROM {HIST} H
              JOIN (SELECT hid, MAX(op_id) AS op_id, MAX(op_date) AS op_date FROM #ln GROUP BY hid) t ON t.hid = H.ID
              LEFT JOIN d ON d.op_id = t.op_id AND d.src = {_SRC.format(a='H')} AND d.st = ISNULL(H.ST_CD, '') AND d.art = H.ARTICLE_NUMBER
             WHERE H.STATUS <> 'OPEN' AND H.BDC_DATE >= CAST('{since}' AS DATE)
        ),
        n AS (SELECT *, CASE WHEN qty >= upto THEN BDC_QTY WHEN qty > upto - BDC_QTY THEN qty - (upto - BDC_QTY) ELSE 0 END AS new_do FROM l),
        v AS (SELECT *, CAST(CASE WHEN new_do <= 0 THEN 'CANCELLED' WHEN new_do >= BDC_QTY THEN 'CONFIRMED' ELSE 'CLOSED_PARTIAL' END AS NVARCHAR(20)) AS new_status,
                     CASE WHEN new_do > 0 THEN ISNULL(LAST_DO_AT, op_date) END AS new_at FROM n)
        SELECT CAST(ID AS BIGINT) AS ID, BDC_DATE, BDC_QTY, DO_RECEIVED AS old_do, CAST(STATUS AS NVARCHAR(20)) AS old_status, LAST_DO_AT AS old_at,
               new_do, new_status, new_at, op_id
          INTO #fix FROM v
         WHERE ABS(DO_RECEIVED - new_do) > 0.0001 OR STATUS <> new_status {_D} OR ISNULL(LAST_DO_AT, '19000101') <> ISNULL(new_at, '19000101')
        UNION ALL
        SELECT ID, BDC_DATE, BDC_QTY, DO_RECEIVED, STATUS, LAST_DO_AT, 0, STATUS, NULL, NULL
          FROM {HIST} H WHERE STATUS = 'OPEN' AND DO_RECEIVED > 0 AND BDC_DATE >= CAST('{since}' AS DATE)
           AND NOT EXISTS (SELECT 1 FROM #ln t WHERE t.hid = H.ID)
    """)
    cur.execute("CREATE UNIQUE CLUSTERED INDEX cx ON #fix (ID)")
    cur.execute("SELECT COUNT(*) FROM #fix")
    return cur.fetchone()[0]


def report(cur) -> None:
    def show(title, sql):
        cur.execute(sql)
        print(f"\n{title}\n  " + " | ".join(d[0] for d in cur.description))
        for r in cur.fetchall():
            print("  " + " | ".join("" if v is None else f"{v:,.0f}" if isinstance(v, (int, float)) else str(v) for v in r))
    show("Lines to correct, by BDC month",
         """SELECT CONVERT(CHAR(7), BDC_DATE, 120) AS month, COUNT(*) AS lines, SUM(CASE WHEN ABS(old_do - new_do) > 0.0001 THEN 1 ELSE 0 END) AS qty_wrong,
                   SUM(BDC_QTY) AS bdc_qty, SUM(old_do) AS do_now, SUM(new_do) AS do_real
              FROM #fix GROUP BY CONVERT(CHAR(7), BDC_DATE, 120) ORDER BY 1""")
    show("By status, now and real",
         """SELECT old_status, new_status, COUNT(*) AS lines, SUM(old_do) AS do_now, SUM(new_do) AS do_real
              FROM #fix GROUP BY old_status, new_status ORDER BY 1, 2""")
    show("The whole table",
         f"""SELECT COUNT(*) AS lines, SUM(H.BDC_QTY) AS bdc_qty, SUM(H.DO_RECEIVED) AS do_now, SUM(ISNULL(f.new_do, H.DO_RECEIVED)) AS do_real
               FROM {HIST} H LEFT JOIN #fix f ON f.ID = H.ID""")


def apply(cur, say=lambda m: None):
    """Old values → BAK (one RUN_AT), then the new values in steps of STEP lines. Returns (run_at, changed)."""
    cur.execute(f"""
        IF OBJECT_ID('{BAK}', 'U') IS NULL AND OBJECT_ID('tempdb..{BAK}') IS NULL
            CREATE TABLE {BAK} (RUN_AT DATETIME NOT NULL, ID BIGINT NOT NULL,
                OLD_DO_RECEIVED FLOAT NOT NULL, OLD_STATUS NVARCHAR(20) NOT NULL, OLD_LAST_DO_AT DATETIME NULL,
                NEW_DO_RECEIVED FLOAT NOT NULL, NEW_STATUS NVARCHAR(20) NOT NULL, NEW_LAST_DO_AT DATETIME NULL,
                OP_ID BIGINT NULL, PRIMARY KEY (RUN_AT, ID))""")
    cur.execute("SELECT CONVERT(VARCHAR(19), SYSDATETIME(), 120)")      # IST, whole seconds
    run = cur.fetchone()[0]
    cur.execute(f"INSERT INTO {BAK} SELECT CAST('{run}' AS DATETIME), ID, old_do, old_status, old_at, new_do, new_status, new_at, op_id FROM #fix")
    cur.execute(f"SELECT COUNT(*) FROM {BAK} WHERE RUN_AT = CAST('{run}' AS DATETIME)")
    kept = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM #fix")
    total = cur.fetchone()[0]
    if kept != total:
        raise SystemExit(f"backup has {kept} of {total} lines — stopped, nothing corrected")
    say(f"old values kept in {BAK}, RUN_AT {run}: {kept:,} lines")
    return run, _walk(cur, run, "NEW", "OLD", say)


def undo(cur, run: str, say=lambda m: None) -> int:
    return _walk(cur, run, "OLD", "NEW", say)


def _walk(cur, run: str, to: str, frm: str, say) -> int:
    """Set the `to` values on the run's lines that still hold the `frm` values, STEP lines at a time."""
    done, last, t0 = 0, -1, time.time()
    while True:
        cur.execute(f"""SELECT MAX(ID) FROM (SELECT TOP ({STEP}) ID FROM {BAK} WHERE RUN_AT = CAST(? AS DATETIME) AND ID > ? ORDER BY ID) x""", run, last)
        upto = cur.fetchone()[0]
        if upto is None:
            return done
        cur.execute(f"""
            SET NOCOUNT OFF;
            UPDATE H SET H.DO_RECEIVED = b.{to}_DO_RECEIVED, H.STATUS = b.{to}_STATUS, H.LAST_DO_AT = b.{to}_LAST_DO_AT
              FROM {HIST} H JOIN {BAK} b ON b.ID = H.ID
             WHERE b.RUN_AT = CAST(? AS DATETIME) AND b.ID > ? AND b.ID <= ?
               AND H.STATUS = b.{frm}_STATUS AND H.DO_RECEIVED = b.{frm}_DO_RECEIVED""", run, last, upto)
        before = done
        done += max(cur.rowcount, 0)
        last = upto
        if done // 200_000 != before // 200_000:
            say(f"  {done:,} lines, {time.time() - t0:.0f} s")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["status", "apply", "undo"])
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--run", help="RUN_AT of the run to undo, e.g. \"2026-12-15 15:10:00\"")
    ap.add_argument("--since", default="1900-01-01", type=lambda v: datetime.date.fromisoformat(v).isoformat())
    a = ap.parse_args()
    if a.action != "status" and not a.yes:
        sys.exit(f"{a.action} needs --yes")
    if a.action == "undo" and not a.run:
        sys.exit("undo needs --run")
    from app.database.session import get_data_engine
    raw = get_data_engine().raw_connection()
    try:
        raw.driver_connection.autocommit = True         # every step commits by itself
        cur = raw.cursor()
        cur.execute("SELECT @@SERVERNAME + ' / ' + DB_NAME()")
        print("database:", cur.fetchone()[0])

        def say(m):
            print(m, flush=True)
        if a.action == "undo":
            print(f"put back: {undo(cur, a.run, say):,} lines")
            return
        n = build(cur, say, a.since)
        report(cur)
        print(f"\n{n:,} lines to correct")
        if a.action == "apply" and n:
            run, done = apply(cur, say)
            print(f"corrected {done:,} of {n:,} lines; undo: python scripts/048_bdc_do_received.py undo --run \"{run}\" --yes")
            if done != n:
                print(f"{n - done:,} lines changed meanwhile and were left as they are — run status again")
    finally:
        raw.driver_connection.autocommit = False
        raw.close()


if __name__ == "__main__":
    main()
