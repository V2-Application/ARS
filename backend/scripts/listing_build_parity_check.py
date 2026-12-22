"""Prove the Listing build speed-ups (FSD_LISTING_ALLOC_RUNTIME) change no numbers.

Compares two parked (or approved) Listing sessions that ran on the SAME inputs:
session A with the speed-up switches INACTIVE, session B with them ACTIVE.
Read only — every query is scoped by SESSION_ID, nothing is written.

Switches covered (Business Rules → Listing & Alloc):
    LST_GRID_REQ_SINGLE_PASS   Part 4e grid REQ in one pass        (FS-LAR-24)
    LST_MP_ONCE                vw_master_product read once         (FS-LAR-20)
    LST_WORKING_CALC_IN_SELECT Part 7 growth, GH/H, PRI/SEC_CT%, ALLOC_FLAG in the
                               SELECT INTO                         (FS-LAR-25)
    LST_GRID_JOIN_SINGLE_PASS  Part 4a grid columns in one pass    (FS-LAR-22)
    LST_OPT_CALC_SINGLE_PASS   Parts 4b–4d in one pass             (FS-LAR-23)
    LST_FEWER_PASSES           Parts 3.5 – 3.6 in one pass         (2026-12-14)
    LST_LISTING_CX             option key clustered + statistics   (2026-12-14)

How to produce the two sessions:
    1. Set the switches under test INACTIVE. Wait 30 s (rule cache).
    2. Listing → Generate with the usual Run Setup.          → session A
    3. Set them ACTIVE. Wait 30 s. Generate again, SAME Run Setup, and no
       Get Data / MSA / Grid refresh in between.             → session B
       (Run both as ADMIN / SUPER_ADMIN — the one-parked-run guard is
       bypassed for admins, so A stays parked while B runs.)
    4. python scripts/listing_build_parity_check.py A B            (preset all)
    5. Reject both sessions on Parked Runs (or approve B as the real run).

Presets (--preset), compared per option row (WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR):
    4e   every <grid>_STK_TTL / _REQ / _REQ_ORIG / _REQ_REV, MJ audit columns,
         ELIG_FLAG, ALLOC_FLAG, PRI_CT%, ALLOC_QTY, HOLD_QTY
    mp   GEN_ART_DESC, SEG, every product attribute Grid Builder joins on
         (read from ARS_GRID_BUILDER — dynamic), ELIG_FLAG, ALLOC_FLAG, ALLOC_QTY, HOLD_QTY
    growth  (Part 7) every <grid>_MBQ / _MBQ_ORIG / _MBQ_REV / _REQ / _REQ_ORIG / _REQ_REV,
         MJ_REQ_WITH_EXC / NO_EXC, every GH_* / H_*, SZ_APPLICABLE, PRI_CT%, SEC_CT%,
         ELIG_FLAG, ALLOC_FLAG, ALLOC_QTY, HOLD_QTY
    part4   every <grid>_STK_TTL / _STR / _CONT / _MBQ / _OPT_CNT / _DISP_Q, ACS_D,
         PER_OPT_SALE, SEG, OPT_MBQ, OPT_REQ, OPT_MBQ_WH, OPT_REQ_WH, OPT_REQ_ROD,
         MAX_DAILY_SALE, ART_EXCESS, EXCESS_STK, ELIG_FLAG, ALLOC_FLAG, ALLOC_QTY, HOLD_QTY
    all  every column both sessions have, except date/time columns and
         SESSION / BATCH / RUN ids
plus the session's allocation totals (lines, SHIP, HOLD).

LST_MP_ONCE caveat: when vw_master_product holds two rows for one article the
old path took an arbitrary one and the new path keeps one deterministically.
Session B's log line "Part 3.6: vw_master_product read once → #lst_mp (N
articles, D with duplicate rows)" gives D; parity is only claimed when D = 0.

Usage (from backend/, with the .env of the environment that ran them):
    python scripts/listing_build_parity_check.py 20261021_101500_123 20261021_123000_456
    python scripts/listing_build_parity_check.py A B --preset mp --show 20
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from loguru import logger  # noqa: E402

logger.remove()
from sqlalchemy import text  # noqa: E402

from app.database.session import data_engine  # noqa: E402

WORKING = ("ARS_LISTING_WORKING_PARKED", "ARS_LISTING_WORKING_HISTORY")
ALLOC = ("ARS_ALLOC_PARKED", "ARS_ALLOC_HISTORY")
KEYS = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"]
OUTCOME = {"ELIG_FLAG", "ALLOC_FLAG", "ALLOC_QTY", "HOLD_QTY"}
PRESET_4E = re.compile(
    r"^(.+_STK_TTL|.+_REQ|.+_REQ_ORIG|.+_REQ_REV|MJ_STK_TTL_ORIG|MJ_REQ_WITH_EXC|MJ_REQ_NO_EXC"
    r"|ELIG_FLAG|ALLOC_FLAG|PRI_CT%|ALLOC_QTY|HOLD_QTY)$",
    re.IGNORECASE,
)
PRESET_GROWTH = re.compile(
    r"^(.+_MBQ|.+_MBQ_ORIG|.+_MBQ_REV|.+_REQ|.+_REQ_ORIG|.+_REQ_REV|MJ_REQ_WITH_EXC|MJ_REQ_NO_EXC"
    r"|GH_.+|H_.+|SZ_APPLICABLE|SEC_CT%"
    r"|ELIG_FLAG|ALLOC_FLAG|PRI_CT%|ALLOC_QTY|HOLD_QTY)$",
    re.IGNORECASE,
)
PRESET_PART4 = re.compile(
    r"^(.+_STK_TTL|.+_STR|.+_CONT|.+_MBQ|.+_OPT_CNT|.+_DISP_Q|ACS_D|PER_OPT_SALE|SEG|OPT_MBQ|OPT_REQ"
    r"|OPT_MBQ_WH|OPT_REQ_WH|OPT_REQ_ROD|MAX_DAILY_SALE|ART_EXCESS|EXCESS_STK"
    r"|ELIG_FLAG|ALLOC_FLAG|ALLOC_QTY|HOLD_QTY)$",
    re.IGNORECASE,
)
VOLATILE = re.compile(r"(SESSION|BATCH|RUN_ID|PARKED|APPROVED|CREATED|UPDATED)", re.IGNORECASE)
TIME_TYPES = {"date", "datetime", "datetime2", "smalldatetime", "datetimeoffset", "time", "timestamp"}


def locate(conn, tables, sid):
    for t in tables:
        if conn.execute(text(f"SELECT TOP 1 1 FROM [{t}] WHERE SESSION_ID = :s"), {"s": sid}).fetchone():
            return t
    return None


def columns(conn, table):
    return conn.execute(text(
        "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_NAME = :t ORDER BY ORDINAL_POSITION"
    ), {"t": table}).fetchall()


def grid_attributes(conn):
    """Product attributes Grid Builder joins on (dynamic, as Part 4 reads them)."""
    out = set()
    for (h,) in conn.execute(text(
        "SELECT hierarchy_columns FROM [ARS_GRID_BUILDER] "
        "WHERE UPPER(status) = 'ACTIVE' AND ISNULL(pivot_only, 0) = 0"
    )).fetchall():
        try:
            out |= {str(c).upper() for c in (json.loads(h) if isinstance(h, str) else h) or []}
        except Exception:
            pass
    return out - set(KEYS)


def pick_columns(conn, common, preset):
    names = [c for c, _ in common if c.upper() not in KEYS]
    if preset == "4e":
        return [c for c in names if PRESET_4E.match(c)]
    if preset == "growth":
        return [c for c in names if PRESET_GROWTH.match(c)]
    if preset == "part4":
        return [c for c in names if PRESET_PART4.match(c)]
    if preset == "mp":
        want = grid_attributes(conn) | {"GEN_ART_DESC", "SEG"} | OUTCOME
        return [c for c in names if c.upper() in want]
    return [c for c, t in common
            if c.upper() not in KEYS and t.lower() not in TIME_TYPES and not VOLATILE.search(c)]


def main(argv=None, default_preset="all"):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("session_a", help="run with the switches INACTIVE")
    ap.add_argument("session_b", help="run with the switches ACTIVE")
    ap.add_argument("--preset", choices=("all", "4e", "mp", "growth", "part4"), default=default_preset)
    ap.add_argument("--show", type=int, default=10, help="sample differing rows to print")
    o = ap.parse_args(argv)

    with data_engine.connect() as c:
        c.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        wa, wb = locate(c, WORKING, o.session_a), locate(c, WORKING, o.session_b)
        if not wa or not wb:
            sys.exit(f"session not found in {WORKING}: "
                     f"{o.session_a if not wa else ''} {o.session_b if not wb else ''}".strip())

        cols_b = {n for n, _ in columns(c, wb)}
        common = [(n, t) for n, t in columns(c, wa) if n in cols_b]
        cmp_cols = pick_columns(c, common, o.preset)
        sel = ", ".join(f"[{x}]" for x in KEYS + cmp_cols)
        a_sql = f"SELECT {sel} FROM [{wa}] WHERE SESSION_ID = :a"
        b_sql = f"SELECT {sel} FROM [{wb}] WHERE SESSION_ID = :b"
        p = {"a": o.session_a, "b": o.session_b}

        n_a = c.execute(text(f"SELECT COUNT(*) FROM [{wa}] WHERE SESSION_ID = :a"), p).scalar()
        n_b = c.execute(text(f"SELECT COUNT(*) FROM [{wb}] WHERE SESSION_ID = :b"), p).scalar()
        a_not_b = c.execute(text(f"SELECT COUNT(*) FROM ({a_sql} EXCEPT {b_sql}) d"), p).scalar()
        b_not_a = c.execute(text(f"SELECT COUNT(*) FROM ({b_sql} EXCEPT {a_sql}) d"), p).scalar()

        only = sorted(set(n for n, _ in columns(c, wa)) ^ cols_b)
        print(f"preset            {o.preset}")
        print(f"working rows      A={n_a:,} ({wa})  B={n_b:,} ({wb})")
        print(f"columns compared  {len(cmp_cols)}: {', '.join(cmp_cols)}")
        if only:
            print(f"columns in one session only (not compared): {', '.join(only)}")
        print(f"rows only in A    {a_not_b:,}")
        print(f"rows only in B    {b_not_a:,}")

        if (a_not_b or b_not_a) and o.show:
            print(f"\nfirst {o.show} rows of A that B does not have:")
            for r in c.execute(text(f"SELECT TOP {int(o.show)} * FROM ({a_sql} EXCEPT {b_sql}) d"), p):
                print("  ", dict(zip(KEYS + cmp_cols, r)))

        tot = {}
        for tag, sid in (("A", o.session_a), ("B", o.session_b)):
            t = locate(c, ALLOC, sid)
            tot[tag] = c.execute(text(f"""
                SELECT COUNT(*), ISNULL(SUM(SHIP_QTY), 0), ISNULL(SUM(HOLD_QTY), 0)
                FROM [{t}] WHERE SESSION_ID = :s
                  AND (ISNULL(SHIP_QTY, 0) > 0 OR ISNULL(HOLD_QTY, 0) > 0)
            """), {"s": sid}).fetchone() if t else (None, None, None)
            print(f"alloc {tag}           lines={tot[tag][0]}  ship={tot[tag][1]}  hold={tot[tag][2]}")

    same = n_a == n_b and not a_not_b and not b_not_a and tuple(tot["A"]) == tuple(tot["B"])
    print("\nPARITY OK — session B matches session A" if same
          else "\nPARITY FAILED — keep the switches inactive; send this output")
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
