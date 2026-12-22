"""
BIN2BIN ALC phase 4 — a live dry run of re-check → approve → transfer list →
revert → locks against Rep_Data that writes NOTHING permanent.

    cd backend            (the folder with .env)
    python scripts/bba_approve_dryrun.py [bins]        default 25 bins

How it stays read-only:
  * the ARS_BBA_* tables are SESSION TEMP tables (#ARS_BBA_*), made from
    042_bba_module.sql's CREATE TABLE statements with Rep_Data's collation;
  * ARS_PEND_ALC writes go to a temp copy (#ARS_PEND_ALC); Pend ALC's MSA / grid
    delta and its operations log are replaced by recorders;
  * table DDL (ensure_tables) and the settings table are not touched;
  * everything runs on ONE connection in ONE transaction, rolled back at the end.
It READS the real SAP_LQUA, VW_MASTER_PRODUCT, Master_ALC_INPUT_ST_MASTER,
ARS_MSA_TOTAL, the grid (1SZ Step 2 SQL) and ARS_PEND_ALC_OPERATIONS.

The fixture: real DH24 E01 bins from SAP_LQUA (their real articles), sent to real
DH24 stores, then changed on purpose — one bin's quantity, one bin's mix, a bin
that is not in LQUA, a bin locked by another session — so every AP_* path runs.
"""
from __future__ import annotations

import os
import re
import sys
from contextlib import contextmanager

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from sqlalchemy import exc as sa_exc  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.database.session import data_engine  # noqa: E402
from app.services import bba_approve_service as A  # noqa: E402
from app.services import bba_jobs as J  # noqa: E402
from app.services import bba_schema as S  # noqa: E402
from app.services import bba_settings  # noqa: E402
from app.services import pend_alc_service as P  # noqa: E402

N_BINS = int(sys.argv[1]) if len(sys.argv) > 1 else 25
DDL = open(os.path.join(HERE, "scripts", "042_bba_module.sql"), encoding="utf-8").read()
OK = []


def check(cond, what):
    OK.append(bool(cond))
    print(("  PASS  " if cond else "  FAIL  ") + what)


# ── redirect the module to temp tables ──────────────────────────────────────
_q, _exists = S.q, S.exists


def q(name):
    return f"[#{name}]" if name.startswith("ARS_BBA_") else _q(name)


def exists(conn, name):
    if name.startswith(("ARS_BBA_", "#")):
        n = name if name.startswith("#") else "#" + name
        return conn.execute(text("SELECT OBJECT_ID(:n)"), {"n": f"tempdb..{n}"}).scalar() is not None
    return _exists(conn, name)


def has_col(conn, table, col):
    t = f"tempdb..#{table.lstrip('#')}" if table.startswith(("ARS_BBA_", "#")) else f"dbo.{table}"
    return conn.execute(text("SELECT COL_LENGTH(:t, :c)"), {"t": t, "c": col}).scalar() is not None


class OneEngine:
    """data_engine stand-in: every connect()/begin() is the one test connection, never committed."""
    def __init__(self, conn):
        self.c = conn

    @contextmanager
    def connect(self):
        yield self.c

    @contextmanager
    def begin(self):
        yield self.c


SETTINGS = bba_settings.defaults()
SETTINGS.update(INV_LQUA_TABLE="SAP_LQUA")          # the RFC sample is what Rep_Data has today
S.q, S.exists, S.ensure_tables = q, exists, (lambda force=False: None)
A._has_col = has_col
A.PEND_TABLE = "#ARS_PEND_ALC"
A.SAMPLE_ROWS = 0                                   # let the 10k-quant sample be judged (test only)
bba_settings.get_all = bba_settings.get_all_safe = lambda: dict(SETTINGS)
CALLS = []
P.apply_pend_alc_delta_by_session = lambda conn, sid, sign=1: (CALLS.append(("delta", sid, sign))
                                                               or {"msa_total": 0, "grid_rollup": 9, "error": None})
P.log_operation = lambda conn, **kw: CALLS.append(("op", kw["op_type"], kw["op_key"], kw["rows_affected"])) or 990001


def temp_ddl():
    out = []
    for name, body in re.findall(r"CREATE TABLE dbo\.(ARS_BBA_\w+) \((.*?)\n    \);", DDL, re.S):
        body = re.sub(r"(NVARCHAR\((?:\d+|MAX)\))", r"\1 COLLATE DATABASE_DEFAULT", body)
        body = re.sub(r"CONSTRAINT (\w+)", r"CONSTRAINT \1_T", body)
        out.append(f"CREATE TABLE #{name} ({body}\n)")
    for uq, ix, name, cols, where in re.findall(
            r"CREATE (UNIQUE )?INDEX (\w+) ON dbo\.(ARS_BBA_\w+) \(([^)]*)\)( WHERE [^;]*)?;", DDL):
        out.append(f"CREATE {uq}INDEX {ix} ON #{name} ({cols}){where}")
    return out


def main():
    conn = data_engine.connect()
    eng = OneEngine(conn)
    A.data_engine = J.data_engine = eng
    try:
        for stmt in temp_ddl():
            conn.execute(text(stmt))
        conn.execute(text("""
            CREATE TABLE #ARS_PEND_ALC (
                ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL,
                RDC VARCHAR(50) COLLATE DATABASE_DEFAULT, SRC_RDC NVARCHAR(20) COLLATE DATABASE_DEFAULT,
                ST_CD VARCHAR(20) COLLATE DATABASE_DEFAULT, ARTICLE_NUMBER NVARCHAR(30) COLLATE DATABASE_DEFAULT NOT NULL,
                MAJ_CAT NVARCHAR(50) COLLATE DATABASE_DEFAULT, GEN_ART_NUMBER NVARCHAR(30) COLLATE DATABASE_DEFAULT,
                CLR NVARCHAR(20) COLLATE DATABASE_DEFAULT, ALLOC_MODE NVARCHAR(10) COLLATE DATABASE_DEFAULT NOT NULL,
                SOURCE NVARCHAR(20) COLLATE DATABASE_DEFAULT NOT NULL, ALLOC_QTY FLOAT NOT NULL, BDC_QTY FLOAT NOT NULL DEFAULT 0,
                DO_QTY FLOAT NOT NULL DEFAULT 0, IS_CLOSED BIT NOT NULL DEFAULT 0, REMARKS NVARCHAR(500) COLLATE DATABASE_DEFAULT,
                ALLOC_TYPE NVARCHAR(10) COLLATE DATABASE_DEFAULT, PEND_QTY AS (ALLOC_QTY - DO_QTY))"""))
        print(f"temp tables made ({len(temp_ddl())} statements from 042 + #ARS_PEND_ALC)")

        # ── fixture: real DH24 E01 bins and their articles
        bins = [r[0] for r in conn.execute(text(f"""
            SELECT TOP ({N_BINS}) UPPER(LTRIM(RTRIM(LGPLA))) FROM SAP_LQUA WITH (NOLOCK)
             WHERE UPPER(LTRIM(RTRIM(WERKS))) = 'DH24' AND UPPER(LTRIM(RTRIM(LGTYP))) = 'E01'
             GROUP BY UPPER(LTRIM(RTRIM(LGPLA)))
            HAVING SUM(TRY_CAST(VERME AS DECIMAL(18,3))) > 0 AND COUNT(*) >= 2
               AND MAX(CASE WHEN TRY_CAST(VERME AS DECIMAL(18,3)) <= 0 THEN 1 ELSE 0 END) = 0
             ORDER BY UPPER(LTRIM(RTRIM(LGPLA)))"""))]
        lgpla_in = ", ".join("'" + b.replace("'", "''") + "'" for b in bins)
        content = [dict(r._mapping) for r in conn.execute(text(f"""
            SELECT UPPER(LTRIM(RTRIM(q.LGPLA))) AS LGPLA, x.ART, CAST(SUM(TRY_CAST(q.VERME AS DECIMAL(18,3))) AS INT) AS QTY,
                   MIN(UPPER(LTRIM(RTRIM(p.MAJ_CAT)))) AS MAJ_CAT, MIN(UPPER(ISNULL(NULLIF(LTRIM(RTRIM(p.SZ)), ''), 'A'))) AS SZ,
                   MIN(CAST(p.GEN_ART_NUMBER AS NVARCHAR(40))) AS GEN_ART_NUMBER, MIN(p.CLR) AS CLR
              FROM SAP_LQUA q WITH (NOLOCK)
             CROSS APPLY (SELECT CASE WHEN PATINDEX('%[^0]%', LTRIM(RTRIM(q.MATNR))) = 0 THEN LTRIM(RTRIM(q.MATNR))
                                      ELSE SUBSTRING(LTRIM(RTRIM(q.MATNR)), PATINDEX('%[^0]%', LTRIM(RTRIM(q.MATNR))), 40) END AS ART) x
              LEFT JOIN VW_MASTER_PRODUCT p ON p.ARTICLE_NUMBER = TRY_CAST(x.ART AS BIGINT)
             WHERE UPPER(LTRIM(RTRIM(q.WERKS))) = 'DH24' AND UPPER(LTRIM(RTRIM(q.LGTYP))) = 'E01'
               AND UPPER(LTRIM(RTRIM(q.LGPLA))) IN ({lgpla_in})
             GROUP BY UPPER(LTRIM(RTRIM(q.LGPLA))), x.ART""")).fetchall()]
        stores = [dict(r._mapping) for r in conn.execute(text(
            "SELECT TOP 5 ST_CD, ST_NM, RDC FROM Master_ALC_INPUT_ST_MASTER WHERE RDC = 'DH24' AND LISTING = 1 ORDER BY ST_CD"))]
        print(f"fixture: {len(bins)} real bins, {len(content)} bin × article rows, stores {[s['ST_CD'] for s in stores]}")

        def new_build(kind, **cols):
            keys = ", ".join(["KIND", "STATUS"] + list(cols))
            vals = ", ".join([":k", "'DONE'"] + [f":{c}" for c in cols])
            return conn.execute(text(f"INSERT INTO {S.q(S.BUILD)} ({keys}) OUTPUT INSERTED.BUILD_ID VALUES ({vals})"),
                                {"k": kind, **cols}).scalar()
        stamp = conn.execute(text("SELECT CONVERT(NVARCHAR(30), modify_date, 126) FROM sys.tables WHERE name = 'SAP_LQUA'")).scalar()
        inv = new_build("INV", SOURCE="SAP_LQUA", PARAMS_JSON=J.dumps({"lqua_table": "SAP_LQUA", "rdc_lgtyp": {"DH24": ["E01"]},
                                                                       "qty_basis": "VERME"}),
                        SRC_JSON=J.dumps({"pulled_at": stamp}))
        req = new_build("REQ", SOURCE="ARS_DEMAND", PARAMS_JSON=J.dumps({"multiplier_pct": 100}))
        pack = new_build("PACK", INV_ID=inv, REQ_ID=req)
        sid = conn.execute(text(f"""INSERT INTO {S.q(S.SESSION)} (PACK_ID, STATUS, WAREHOUSE_RULE, CHECKS_PASSED, SUMMARY_JSON, CREATED_BY)
                                    OUTPUT INSERTED.SESSION_ID VALUES (:p, 'PARKED', 'SAME', 1, '{{}}', 'dryrun')"""), {"p": pack}).scalar()
        sid2 = conn.execute(text(f"""INSERT INTO {S.q(S.SESSION)} (PACK_ID, STATUS, WAREHOUSE_RULE, CHECKS_PASSED, CREATED_BY)
                                     OUTPUT INSERTED.SESSION_ID VALUES (:p, 'PARKED', 'SAME', 1, 'dryrun')"""), {"p": pack}).scalar()

        fake_empty, fake_lgpla = "DH24-ZZ-9999-Z9", "ZZ-9999-Z9"
        rows, bin_rows = [], []
        by_bin = {}
        for c in content:
            by_bin.setdefault(c["LGPLA"], []).append(c)
        by_bin[fake_lgpla] = [{"LGPLA": fake_lgpla, "ART": by_bin[bins[0]][0]["ART"], "QTY": 5, "MAJ_CAT": by_bin[bins[0]][0]["MAJ_CAT"],
                               "SZ": "A", "GEN_ART_NUMBER": None, "CLR": None}]
        for i, (lg, arts) in enumerate(sorted(by_bin.items())):
            st = stores[i % len(stores)]
            b = f"DH24-{lg}"
            tot = sum(a["QTY"] for a in arts)
            bin_rows.append({"bid": inv, "b": b, "lg": lg, "n": len(arts), "q": tot})
            for a in arts:
                mapped = a["MAJ_CAT"] is not None
                cons = int(a["QTY"] * 0.8)
                rows.append({"s": sid, "b": b, "a": a["ART"], "seq": i + 1, "g": a["GEN_ART_NUMBER"], "c": a["CLR"],
                             "m": a["MAJ_CAT"] if mapped else "#UNMAPPED", "z": a["SZ"] if mapped else "A",
                             "k": a["MAJ_CAT"] or "#UNMAPPED", "st": st["ST_CD"], "nm": st["ST_NM"], "q": a["QTY"],
                             "cons": cons, "ex": a["QTY"] - cons, "tot": tot})
        conn.execute(text(f"""INSERT INTO {S.q(S.BIN)} (BUILD_ID, BIN, BIN_RDC, LGTYP, LGPLA, ROWS_N, KEYS_MJ, KEYS_SZ, QTY, QTY_UNMAPPED, INCLUDED)
                              VALUES (:bid, :b, 'DH24', 'E01', :lg, :n, 1, 1, :q, 0, 1)"""), bin_rows)
        conn.execute(text(f"""
            INSERT INTO {S.q(S.ALIGNED)} (SESSION_ID, BIN, ART, ALIGN_SEQ, BIN_RDC, GEN_ART_NUMBER, CLR, MAJ_CAT, SZ, ALLOC_KEY,
                   ST_CD, ST_NM, ST_RDC, STORE_SEQ, CROSS_RDC, QTY, REQ_ORIGINAL, REV_REQ, MIN_BIN_QTY_OR_REV_QTY, REQ_CONSUMED,
                   EXCESS, REQ_AFTER, TOTAL_QTY_BIN_WISE, TOTAL_MIN_BIN_REV_QTY_BIN_WISE, CONT_PERCENT, THRESHOLD_USED, PHASE,
                   PASS_NO, STRATEGY_USED)
            VALUES (:s, :b, :a, :seq, 'DH24', :g, :c, :m, :z, :k, :st, :nm, 'DH24', 1, 0, :q, :q, :q, :cons, :cons, :ex, 0,
                    :tot, :tot, 80, 75, 'MAJ_CAT', 1, 'ONE_BIN_ALL_STORES')"""), rows)
        b_qty, b_lock = f"DH24-{bins[0]}", f"DH24-{bins[2]}"
        # the mix change needs a bin with 2+ articles, one of them holding 2+ units
        b_mix = next((f"DH24-{lg}" for lg in bins[3:] if len(by_bin[lg]) >= 2 and max(a["QTY"] for a in by_bin[lg]) >= 2),
                     f"DH24-{bins[1]}")
        conn.execute(text(f"UPDATE TOP (1) {S.q(S.ALIGNED)} SET QTY = QTY + 1 WHERE SESSION_ID = :s AND BIN = :b"), {"s": sid, "b": b_qty})
        two = conn.execute(text(f"SELECT TOP 2 ART FROM {S.q(S.ALIGNED)} WHERE SESSION_ID = :s AND BIN = :b ORDER BY QTY DESC, ART"),
                           {"s": sid, "b": b_mix}).fetchall()
        two = two if len(two) == 2 and conn.execute(text(f"SELECT QTY FROM {S.q(S.ALIGNED)} WHERE SESSION_ID = :s AND BIN = :b AND ART = :a"),
                                                    {"s": sid, "b": b_mix, "a": two[0][0]}).scalar() >= 2 else []
        if len(two) == 2:
            conn.execute(text(f"UPDATE {S.q(S.ALIGNED)} SET QTY = QTY - 1 WHERE SESSION_ID = :s AND BIN = :b AND ART = :a"),
                         {"s": sid, "b": b_mix, "a": two[0][0]})
            conn.execute(text(f"UPDATE {S.q(S.ALIGNED)} SET QTY = QTY + 1 WHERE SESSION_ID = :s AND BIN = :b AND ART = :a"),
                         {"s": sid, "b": b_mix, "a": two[1][0]})
        conn.execute(text(f"""INSERT INTO {S.q(S.BIN_LOCK)} (BIN, BIN_RDC, SESSION_ID, ST_CD, QTY_AT_LOCK, STATUS, LOCKED_BY)
                              VALUES (:b, 'DH24', 77, 'XX01', 1, 'ACTIVE', 'other')"""), {"b": b_lock})
        print(f"session {sid}: {len(rows)} aligned rows; changed {b_qty} (qty) {b_mix} (mix), fake {fake_empty}, locked {b_lock}")

        # ── 1. re-check: every AP_* path
        print("\n1. recheck (full)")
        r1 = A.recheck(sid, None, conn)
        codes = {(c["code"], c["level"]) for c in r1["checks"]}
        for c in r1["checks"]:
            print(f"     {c['level']:5s} {c['code']:15s} {c['count']:>6} {c['title']}")
        reasons = {c["BIN"]: c["REASON"] for c in r1["changed_bins"]}
        check(not r1["ok"], "blocked before excluding")
        check(reasons.get(b_qty) == "QTY", f"{b_qty} → QTY")
        check(reasons.get(fake_empty) == "EMPTY", f"{fake_empty} → EMPTY")
        if len(two) == 2:
            check(reasons.get(b_mix) == "CONTENT", f"{b_mix} → CONTENT")
        check(("AP_LOCKED", "block") in codes and b_lock in r1["exclude_suggest"], f"{b_lock} → AP_LOCKED, suggested")
        check(("AP_MSA_FREE", "note") in codes, "AP_MSA_FREE: GRT not tracked by MSA → note")
        check(r1["store_room"] is not None, f"AP_STORE_ROOM computed on the live grid ({(r1['store_room'] or {}).get('count')} over)")
        print(f"     totals {r1['totals']}  {r1['seconds']}s")

        print("\n2. recheck without the suggested bins")
        r2 = A.recheck(sid, r1["exclude_suggest"], conn)
        check(r2["ok"], f"ok after leaving out {len(r1['exclude_suggest'])} bins; warn = {r2['warn']}")
        check(r2["totals"]["excluded_bins"] == len(r1["exclude_suggest"]), "excluded bins counted")
        try:
            A.recheck(sid, "DH24-NOT-A-BIN", conn)
            check(False, "unknown exclude refused")
        except ValueError as e:
            check("not bins of session" in str(e), "unknown exclude refused")

        print("\n3. approve")
        res = A.approve(sid, r1["exclude_suggest"], "dryrun", "dry run")
        pend = conn.execute(text("SELECT COUNT(*), SUM(ALLOC_QTY), MIN(ALLOC_MODE), MIN(SOURCE), MIN(ALLOC_TYPE), MIN(SESSION_ID), "
                                 "COUNT(DISTINCT RDC) FROM #ARS_PEND_ALC")).fetchone()
        locks = conn.execute(text(f"SELECT COUNT(*) FROM {S.q(S.BIN_LOCK)} WHERE SESSION_ID = :s AND STATUS = 'ACTIVE'"), {"s": sid}).scalar()
        head = conn.execute(text(f"SELECT STATUS, PEND_SESSION_ID, EXCLUDED_BINS_JSON FROM {S.q(S.SESSION)} WHERE SESSION_ID = :s"),
                            {"s": sid}).fetchone()
        print(f"     {res['rows']} rows, {res['units']} units, {res['bins_locked']} bins locked; pend {tuple(pend)}")
        check(pend[0] == r2["totals"]["pend_rows"] and abs(float(pend[1]) - r2["totals"]["pend_units"]) < 0.01, "pend rows = preview")
        check((pend[2], pend[3], pend[4], pend[5]) == ("BIN2BIN", "BIN2BIN", "GRT", f"BBA-{sid}"), "SESSION_ID / mode / source / type")
        check(locks == r2["totals"]["bins"], "one ACTIVE lock per approved bin")
        check(head[0] == "APPROVED" and head[1] == f"BBA-{sid}" and b_lock in head[2], "session APPROVED, exclusions recorded")
        check(("delta", f"BBA-{sid}", 1) in CALLS and any(c[0] == "op" and c[1] == "APPROVE_BBA" for c in CALLS), "delta +1 and APPROVE_BBA op")
        unm = conn.execute(text(f"SELECT COUNT(*) FROM #ARS_PEND_ALC p JOIN {S.q(S.ALIGNED)} a ON a.ART = p.ARTICLE_NUMBER "
                                f"WHERE a.SESSION_ID = :s AND a.MAJ_CAT = '#UNMAPPED'"), {"s": sid}).scalar()
        check(unm == 0, "no unmapped article posted")
        try:
            A.approve(sid, r1["exclude_suggest"], "dryrun")
            check(False, "second approve refused")
        except ValueError as e:
            check("Cannot approve" in str(e), "second approve refused (AP_STATE)")

        print("\n4. transfer list")
        tl = A.transfer_list(sid)
        walk = [b["LGPLA"] for b in tl["bins"]]
        check(walk == sorted(walk, key=lambda x: A.R.walk_key(x)), "bins in walking order")
        check(not set(r1["exclude_suggest"]) & {b["BIN"] for b in tl["bins"]}, "excluded bins left out")
        check(all(b["LOCK_STATUS"] == "ACTIVE" for b in tl["bins"]), "lock status on every line")
        name, data = A.transfer_xlsx(sid)
        check(data[:2] == b"PK" and len(data) > 2000, f"{name}: {len(data):,} bytes")
        print("     first lines:", [(b["WALK_SEQ"], b["LGPLA"], b["ST_CD"], b["UNITS"]) for b in tl["bins"][:4]])

        print("\n5. queue / locks")
        qu = A.queue()
        ap = [a for a in qu["approved"] if a["SESSION_ID"] == sid]
        check(ap and ap[0]["can_revert"] and ap[0]["pend"]["rows"] == res["rows"], "approved session listed, revertable")
        check(any(p["SESSION_ID"] == sid2 for p in qu["parked"]), "other parked session queued")
        lk = A.locks(status="ACTIVE")
        check(lk["total"] == res["bins_locked"] + 1, f"{lk['total']} active locks listed")

        print("\n6. revert (the BIN2BIN side, as _revert_approve_bba calls it after the −1 delta and DELETE)")
        check(A.revert_blockers(conn, sid) == [], "no blocker before BDC")
        gate = P._check_approve_bba_revert(conn, {"payload": {"session_id": f"BBA-{sid}", "bba_session_id": sid},
                                                  "op_key": f"BBA-{sid}"})
        check(gate == [], "Pend ALC's revert gate for APPROVE_BBA passes (no BDC / DO, APPROVED, nothing dispatched)")
        conn.execute(text("DELETE FROM #ARS_PEND_ALC WHERE SESSION_ID = :p"), {"p": f"BBA-{sid}"})
        ro = A.reopen_after_revert(conn, sid, f"BBA-{sid}", "dryrun", 990001)
        st = conn.execute(text(f"SELECT STATUS, SUMMARY_JSON FROM {S.q(S.SESSION)} WHERE SESSION_ID = :s"), {"s": sid}).fetchone()
        check(ro["reopened"] == 1 and ro["locks_released"] == res["bins_locked"], f"re-parked, {ro['locks_released']} locks released")
        check(st[0] == "PARKED" and '"approvals"' in st[1], "PARKED with the approval kept in SUMMARY_JSON")

        print("\n7. approve again, then locks by hand and from LQUA")
        res2 = A.approve(sid, r1["exclude_suggest"], "dryrun")
        check(res2["bins_locked"] == res["bins_locked"], "a released bin can be locked again")
        try:
            with conn.begin_nested():
                conn.execute(text(f"INSERT INTO {S.q(S.BIN_LOCK)} (BIN, BIN_RDC, SESSION_ID, ST_CD, QTY_AT_LOCK, STATUS) "
                                  f"SELECT TOP 1 BIN, BIN_RDC, 99, ST_CD, 1, 'ACTIVE' FROM {S.q(S.BIN_LOCK)} WHERE STATUS = 'ACTIVE'"))
            check(False, "double ACTIVE lock impossible")
        except sa_exc.IntegrityError:
            check(True, "double ACTIVE lock impossible (UX_ARS_BBA_BIN_LOCK_ACTIVE)")
        lid = conn.execute(text(f"SELECT MIN(LOCK_ID) FROM {S.q(S.BIN_LOCK)} WHERE SESSION_ID = :s AND STATUS = 'ACTIVE'"), {"s": sid}).scalar()
        rl = A.release_lock(lid, "dry run test", "dryrun")
        check(rl["status"] == "RELEASED" and rl["warn"], "manual release, warns about open pending")
        try:
            A.release_lock(lid, "again", "dryrun")
            check(False, "released twice refused")
        except ValueError:
            check(True, "releasing a released lock refused")
        conn.execute(text(f"UPDATE {S.q(S.BIN_LOCK)} SET STATUS = 'RELEASED' WHERE BIN = :b AND STATUS = 'ACTIVE'"),
                     {"b": f"DH24-{bins[-1]}"})
        conn.execute(text(f"""INSERT INTO {S.q(S.BIN_LOCK)} (BIN, BIN_RDC, SESSION_ID, ST_CD, QTY_AT_LOCK, STATUS, LOCKED_AT)
                              VALUES ('DH24-ZZ-9998-Z8', 'DH24', 78, 'XX01', 3, 'ACTIVE', DATEADD(HOUR, -5000, SYSDATETIME())),
                                     (:b, 'DH24', 78, 'XX01', 3, 'ACTIVE', DATEADD(HOUR, -5000, SYSDATETIME()))"""),
                     {"b": f"DH24-{bins[-1]}"})
        au = A.auto_release("dryrun")
        disp = {r[0]: r[1] for r in conn.execute(text(f"SELECT BIN, STATUS FROM {S.q(S.BIN_LOCK)} WHERE SESSION_ID = 78"))}
        print(f"     auto_release: {au}")
        check(disp.get("DH24-ZZ-9998-Z8") == "DISPATCHED", "an old lock on an empty bin → DISPATCHED")
        check(disp.get(f"DH24-{bins[-1]}") == "ACTIVE", "an old lock on a bin LQUA still holds stays ACTIVE")
        check(all(v == "ACTIVE" or k == f"DH24-{bins[-1]}" for k, v in
                  conn.execute(text(f"SELECT BIN, STATUS FROM {S.q(S.BIN_LOCK)} WHERE SESSION_ID = :s AND STATUS <> 'RELEASED'"),
                               {"s": sid}).fetchall()), "today's locks untouched (LQUA is older than them)")

        print("\n8. discard")
        check(A.discard(sid2, "dryrun")["status"] == "DISCARDED", "parked → DISCARDED")
        try:
            A.discard(sid, "dryrun")
            check(False, "approved session cannot be discarded")
        except ValueError:
            check(True, "approved session cannot be discarded")
    finally:
        conn.rollback()
        conn.close()
    print(f"\n{sum(OK)}/{len(OK)} checks passed — rolled back, nothing written")
    return 0 if all(OK) else 1


if __name__ == "__main__":
    sys.exit(main())
