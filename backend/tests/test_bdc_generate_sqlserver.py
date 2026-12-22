"""
Generate BDC (2026-11-23) on a REAL SQL Server — app.services.bdc_generate_service:

  - FRESH and GRT apart: a FRESH run takes FRESH + blank-type pending only and never
    stamps a GRT row of the same store × article; a GRT run takes GRT only;
  - stores checked against VW_MASTER_STORE: LISTING 0 and unknown stores are skipped
    (with the reason) and get no BDC; no listed store → refused;
  - any BDC date, Sunday too — printed as BDC DATE (+ Picking Date for FRESH), kept in
    ARS_BDC_HISTORY.FILE_DATE with ALLOC_TYPE;
  - file headers: FRESH Serial No, BDC DATE, BDC NO, VENDOR, MATERIAL NO, BDC-QTY, RECEIVING
    STORE, Picking Date, Remark; GRT (PTL) … QUANTITY, RECEIVING STORE, BIN — bins from the
    BIN2BIN session in bin order, capped at the open pending, the rest with BIN blank;
  - the open-BDC lock and the dispatch controls still hold lines back;
  - one Generate BDC at a time (app lock); a failure part-way saves nothing;
  - revert removes the GRT bin lines; the re-download rebuilds the same file;
  - FA / CONS (central pending step 3, 2026-11-30): their own runs, the FRESH file layout, stores checked
    against the FA & CONS Store Master (ACTIVE 1) instead of LISTING; a FRESH run never takes them.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev instance
(never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_bdc_generate_sqlserver.py -v

Every ARS table name the code uses is rewritten to a global temp table (##…) on the
test engine, so the real statements run against tempdb only.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import os
import re
import urllib.parse
import zipfile

import pytest

from app.services import bdc_generate_service as B
from app.services import pend_alc_service as pas

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

# real name → test table (longest first, so ARS_PEND_ALC_OPERATIONS wins over ARS_PEND_ALC)
MAP = {
    "ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC": "##tb_smj",
    "ARS_DIVISION_DELETE_BDC": "##tb_ddel",
    "ARS_HOLD_ARTICLE_BDC": "##tb_hold",
    "ARS_PEND_ALC_OPERATIONS": "##tb_ops",
    "ARS_BDC_HISTORY_BIN": "##tb_bin",
    "ARS_BDC_HISTORY": "##tb_bh",
    "ARS_PEND_ALC": "##tb_pa",
    "Master_ALC_INPUT_ST_MASTER": "##tb_sm",
    "VW_MASTER_STORE": "##tb_vw",
    "ARS_BBA_ALIGNED": "##tb_bba",
    "ARS_ALLOCATION_MASTER": "##tb_am",
    "ARS_ASYNC_JOBS": "##tb_jobs",
    "ARS_MSA_GEN_ART": "##tb_ga",
    "ARS_BDC_HOLD_AUDIT": "##tb_haud",
    "ARS_SEPARATE_BDC_MAJ_CAT": "##tb_sep",
    "ARS_FACONS_STORE_LIST": "##tb_fcs",
}
NAMES = sorted(MAP, key=len, reverse=True)
_FN = re.compile(r"(OBJECT_ID|COL_LENGTH)\(\s*'(?:dbo\.)?(" + "|".join(NAMES) + r")'", re.I)
_BARE = re.compile(r"(?<![\w#])(?:dbo\.)?(" + "|".join(NAMES) + r")(?!\w)")


def _rewrite_sql(sql: str) -> str:
    sql = _FN.sub(lambda m: f"{m.group(1)}('tempdb..{MAP[m.group(2)]}'", sql)
    return _BARE.sub(lambda m: MAP[m.group(1)], sql)


def _rewrite_param(v):
    if isinstance(v, str):
        bare = v[4:] if v.startswith("dbo.") else v
        if bare in MAP:
            return ("tempdb.." if v.startswith("dbo.") else "") + MAP[bare]
    return v


SUNDAY = "2026-11-29"


@pytest.fixture
def eng(monkeypatch, tmp_path):
    from sqlalchemy import create_engine, event, text
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN))

    @event.listens_for(e, "before_cursor_execute", retval=True)
    def _rw(conn, cursor, statement, parameters, context, executemany):
        statement = _rewrite_sql(statement)
        if executemany and isinstance(parameters, (list, tuple)):
            parameters = [tuple(_rewrite_param(v) for v in p) if isinstance(p, (list, tuple)) else p
                          for p in parameters]
        elif isinstance(parameters, (list, tuple)):
            parameters = tuple(_rewrite_param(v) for v in parameters)
        return statement, parameters

    keep = e.connect().execution_options(isolation_level="AUTOCOMMIT")
    for t in MAP.values():
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    ddl = [
        """CREATE TABLE ARS_PEND_ALC (ID BIGINT IDENTITY(1,1) PRIMARY KEY, SESSION_ID NVARCHAR(50) NOT NULL,
            RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL, ST_CD NVARCHAR(20) NULL,
            ARTICLE_NUMBER NVARCHAR(30) NOT NULL, MAJ_CAT NVARCHAR(50) NULL, GEN_ART_NUMBER NVARCHAR(30) NULL,
            CLR NVARCHAR(20) NULL, ALLOC_MODE NVARCHAR(10) NOT NULL DEFAULT 'AUTO', ALLOC_TYPE NVARCHAR(10) NULL,
            ALLOC_QTY FLOAT NOT NULL DEFAULT 0, BDC_QTY FLOAT NOT NULL DEFAULT 0, DO_QTY FLOAT NOT NULL DEFAULT 0,
            PEND_QTY AS (ALLOC_QTY - DO_QTY) PERSISTED, APPROVED_AT DATETIME NOT NULL DEFAULT GETDATE(),
            LAST_BDC_AT DATETIME NULL, IS_CLOSED BIT NOT NULL DEFAULT 0)""",
        """CREATE TABLE ARS_BDC_HISTORY (ID BIGINT IDENTITY(1,1) PRIMARY KEY, BDC_DATE DATETIME NOT NULL DEFAULT GETDATE(),
            ALLOCATION_NUMBER NVARCHAR(50) NOT NULL, RDC NVARCHAR(20) NOT NULL, SRC_RDC NVARCHAR(20) NULL,
            ST_CD NVARCHAR(20) NULL, ARTICLE_NUMBER NVARCHAR(30) NOT NULL, MAJ_CAT NVARCHAR(50) NULL,
            BDC_QTY FLOAT NOT NULL DEFAULT 0, DO_RECEIVED FLOAT NOT NULL DEFAULT 0,
            STATUS NVARCHAR(20) NOT NULL DEFAULT 'OPEN', LAST_DO_AT DATETIME NULL, CREATED_BY NVARCHAR(100) NULL)""",
        """CREATE TABLE ARS_BDC_HISTORY_BIN (ID BIGINT IDENTITY(1,1) PRIMARY KEY, HISTORY_ID BIGINT NOT NULL,
            ALLOCATION_NUMBER NVARCHAR(50) NOT NULL, SRC_RDC NVARCHAR(20) NOT NULL, ST_CD NVARCHAR(20) NULL,
            ARTICLE_NUMBER NVARCHAR(30) NOT NULL, BIN NVARCHAR(60) NOT NULL DEFAULT '', QTY FLOAT NOT NULL DEFAULT 0,
            CREATED_AT DATETIME NOT NULL DEFAULT GETDATE())""",
        """CREATE TABLE ARS_PEND_ALC_OPERATIONS (OP_ID BIGINT IDENTITY(1,1) PRIMARY KEY, OP_TYPE NVARCHAR(20) NOT NULL,
            OP_KEY NVARCHAR(100) NOT NULL, OP_DATE DATETIME NOT NULL DEFAULT GETDATE(), CREATED_BY NVARCHAR(100) NULL,
            SUMMARY NVARCHAR(500) NULL, ROWS_AFFECTED INT NOT NULL DEFAULT 0, QTY_TOTAL FLOAT NOT NULL DEFAULT 0,
            PAYLOAD NVARCHAR(MAX) NOT NULL, REVERTED_AT DATETIME NULL)""",
        "CREATE TABLE Master_ALC_INPUT_ST_MASTER (ST_CD NVARCHAR(20), ST_NM NVARCHAR(100), RDC NVARCHAR(20), LISTING INT)",
        "CREATE TABLE VW_MASTER_STORE (ST_CD NVARCHAR(20), ST_NM NVARCHAR(100), RDC NVARCHAR(20), HUB NVARCHAR(20), LISTING INT)",
        """CREATE TABLE ARS_BBA_ALIGNED (SESSION_ID INT, BIN NVARCHAR(60), BIN_RDC NVARCHAR(10), ST_CD NVARCHAR(20),
            ART NVARCHAR(40), QTY INT)""",
        "CREATE TABLE ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC (STORE NVARCHAR(20), MAJ_CAT NVARCHAR(50))",
    ]
    for d in ddl:
        keep.execute(text(d))
    keep.execute(text("""INSERT INTO Master_ALC_INPUT_ST_MASTER VALUES
        ('V001','Store One','DH24',1), ('V002','Store Two','DH24',0), ('V004','Store Four','DW01',1)"""))
    keep.execute(text("""INSERT INTO VW_MASTER_STORE VALUES
        ('V001','Store One','DH24','H1',1), ('V004','Store Four','DW01','H2',1)"""))
    keep.execute(text("INSERT INTO ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC VALUES ('V004','HELD_MC')"))
    # (SESSION, SRC_RDC, ST_CD, ART, MAJ_CAT, TYPE, ALLOC, DO)
    pend = [
        ("S1", "DH24", "V001", "0001110001", "M_JEANS", "FRESH", 5, 0),    # FRESH, two sessions add up
        ("S2", "DH24", "V001", "0001110001", "M_JEANS", None, 3, 1),       # blank type = FRESH, pend 2
        ("S1", "DW01", "V001", "0001110002", "M_JEANS", "FRESH", 4, 0),    # second warehouse → 2nd file
        ("S1", "DH24", "V002", "0001110001", "M_JEANS", "FRESH", 6, 0),    # LISTING 0 store → skipped
        ("S1", "DH24", "V004", "0001110003", "HELD_MC", "FRESH", 7, 0),    # held by store × MAJ_CAT
        ("S1", "DW01", "V004", "0001110004", "L_TOPS", "FRESH", 2, 0),     # V004 sendable line
        ("BBA-7", "DH24", "V001", "0001110001", "M_JEANS", "GRT", 9, 2),   # GRT, BIN2BIN, pend 7
        ("S9", "DH24", "V001", "0001110005", "M_JEANS", "GRT", 3, 0),      # GRT, no bin
    ]
    for sid, src, st, art, mc, at, aq, dq in pend:
        keep.execute(text("""INSERT INTO ARS_PEND_ALC (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT,
                               ALLOC_TYPE, ALLOC_QTY, DO_QTY) VALUES (:s, 'DH24', :src, :st, :a, :mc, :t, :aq, :dq)"""),
                     {"s": sid, "src": src, "st": st, "a": art, "mc": mc, "t": at, "aq": aq, "dq": dq})
    # session 7's bins for V001 / art 1: 4 + 3 + 2 = 9 (pending is 7 → the last bin sends 0)
    keep.execute(text("""INSERT INTO ARS_BBA_ALIGNED VALUES
        (7,'DH24-A0-0101-B2','DH24','V001','0001110001',3), (7,'DH24-A0-0101-A2','DH24','V001','0001110001',4),
        (7,'DH24-A0-0202-C1','DH24','V001','0001110001',2), (8,'DH24-Z9-9999-Z9','DH24','V001','0001110001',50)"""))

    monkeypatch.setattr(pas, "_TABLES_PREWARMED", True)
    monkeypatch.setattr(B, "FILE_ROOT", tmp_path)
    yield e, keep
    for t in MAP.values():
        keep.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    keep.close()
    e.dispose()


def _q(keep, sql, **p):
    from sqlalchemy import text
    return keep.execute(text(_rewrite_sql(sql)), p).fetchall()


def _zip_csvs(path):
    out = {}
    with zipfile.ZipFile(path) as z:
        for n in z.namelist():
            out[n] = list(csv.reader(io.StringIO(z.read(n).decode("utf-8"))))
    return out


def test_parse_stores_and_check(eng):
    e, keep = eng
    assert B.parse_stores(" v001, V001;\nv002\tV003 ") == ["V001", "V002", "V003"]
    with pytest.raises(B.BdcError):
        B.parse_stores("V001, BAD-CODE")
    with e.connect() as c:
        chk = B.check_stores(c, ["V001", "V002", "V003"])
    assert [s["st_cd"] for s in chk["ok"]] == ["V001"]
    why = {s["st_cd"]: s["reason"] for s in chk["skipped"]}
    assert "LISTING = 0" in why["V002"]
    assert why["V003"] == "Not in the store master"


def test_fresh_run_sunday_skips_unlisted_and_keeps_grt(eng):
    e, keep = eng
    res = B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001", "V002", "V003", "V004"],
                     username="t", job_id="jobfresh")
    assert res["alloc_type"] == "FRESH" and res["file_date"] == SUNDAY
    assert {s["st_cd"] for s in res["skipped_stores"]} == {"V002", "V003"}
    # V001: DH24 art1 (5 + 2 = 7) + DW01 art2 (4); V004: DW01 art4 (2); V004 art3 is held
    assert res["row_count"] == 3 and res["total_qty"] == 13
    assert sorted(res["bdc_nos"]) == ["DH24", "DW01"]
    fy = res["bdc_nos"]["DH24"].split("-")[0]
    assert re.fullmatch(r"\d{4}-DH24-\d{3}", res["bdc_nos"]["DH24"]) and len(fy) == 4

    # stamps: FRESH rows of the sent keys only — the GRT row of V001 / art1 is untouched
    st = {(r[0], r[1]): (float(r[2]), r[3] is not None) for r in _q(keep,
          "SELECT SESSION_ID, ARTICLE_NUMBER, BDC_QTY, LAST_BDC_AT FROM ARS_PEND_ALC WHERE ST_CD = 'V001'")}
    assert st[("S1", "0001110001")] == (5.0, True) and st[("S2", "0001110001")] == (2.0, True)
    assert st[("BBA-7", "0001110001")] == (0.0, False)
    assert _q(keep, "SELECT COUNT(*) FROM ARS_PEND_ALC WHERE ST_CD IN ('V002') AND LAST_BDC_AT IS NOT NULL")[0][0] == 0

    h = _q(keep, "SELECT ALLOCATION_NUMBER, SRC_RDC, ST_CD, ARTICLE_NUMBER, BDC_QTY, ALLOC_TYPE, "
                 "CONVERT(NVARCHAR(10), FILE_DATE, 120), STATUS FROM ARS_BDC_HISTORY ORDER BY ID")
    assert len(h) == 3 and {r[5] for r in h} == {"FRESH"} and {r[6] for r in h} == {SUNDAY}
    assert {r[7] for r in h} == {"OPEN"}
    ops = _q(keep, "SELECT OP_TYPE, OP_KEY FROM ARS_PEND_ALC_OPERATIONS ORDER BY OP_ID")
    assert [o[1] for o in ops] == [res["bdc_nos"]["DH24"], res["bdc_nos"]["DW01"]]

    files = _zip_csvs(res["zip_path"])
    assert len(files) == 2
    dh = next(v for k, v in files.items() if "_DH24_" in k)
    assert dh[0] == ["Serial No", "BDC DATE", "BDC NO", "VENDOR", "MATERIAL NO", "BDC-QTY",
                     "RECEIVING STORE", "Picking Date", "Remark"]
    assert dh[1] == ["1", SUNDAY, res["bdc_nos"]["DH24"], "DH24", "1110001", "7", "V001", SUNDAY, ""]
    assert res["zip_name"].startswith("ARS_BDC_FRESH_20261129_")

    # nothing left: the second run is refused and says why
    with pytest.raises(B.BdcError) as ex:
        B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001"], username="t")
    assert "open BDC" in str(ex.value)


def test_grt_run_bins_and_revert(eng):
    e, keep = eng
    res = B.generate(e, alloc_type="GRT", file_date="2026-11-24", stores=["V001", "V004"], username="t")
    assert res["row_count"] == 2 and res["total_qty"] == 10 and list(res["bdc_nos"]) == ["DH24"]
    assert res["grt_no_bin_lines"] == 1
    rows = next(iter(_zip_csvs(res["zip_path"]).values()))
    assert rows[0] == ["Serial No", "BDC DATE", "BDC NO", "VENDOR", "MATERIAL NO", "QUANTITY",
                       "RECEIVING STORE", "BIN"]
    # bins in bin order, capped at the open pending 7 (4 + 3, the 3rd bin sends nothing);
    # session 8's bin is another session's → not used; the no-bin line last
    body = [(r[4], r[5], r[6], r[7]) for r in rows[1:]]
    assert body == [("1110001", "4", "V001", "A0-0101-A2"), ("1110001", "3", "V001", "A0-0101-B2"),
                    ("1110005", "3", "V001", "")]
    # only the GRT rows were stamped
    assert _q(keep, "SELECT COUNT(*) FROM ARS_PEND_ALC WHERE LAST_BDC_AT IS NOT NULL")[0][0] == 2
    assert _q(keep, "SELECT COUNT(*) FROM ARS_BDC_HISTORY_BIN")[0][0] == 3

    # the re-download rebuilds the same file
    with e.connect() as c:
        atype, fd, headers, out = B.history_file(c, res["bdc_nos"]["DH24"])
    assert atype == "GRT" and fd == "2026-11-24" and headers == B.GRT_HEADERS
    assert [(r[4], r[5], r[7]) for r in out] == [("1110001", 4, "A0-0101-A2"), ("1110001", 3, "A0-0101-B2"),
                                                ("1110005", 3, "")]

    # revert takes the bin lines away with the history
    import json
    payload = json.loads(_q(keep, "SELECT PAYLOAD FROM ARS_PEND_ALC_OPERATIONS")[0][0])
    with e.connect() as c:
        pas._revert_bdc(c, payload)
        c.commit()
    assert _q(keep, "SELECT COUNT(*) FROM ARS_BDC_HISTORY_BIN")[0][0] == 0
    assert _q(keep, "SELECT COUNT(*) FROM ARS_BDC_HISTORY")[0][0] == 0
    assert _q(keep, "SELECT COUNT(*) FROM ARS_PEND_ALC WHERE LAST_BDC_AT IS NOT NULL")[0][0] == 0


def test_no_listed_store_is_refused(eng):
    e, keep = eng
    with pytest.raises(B.BdcError) as ex:
        B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V002", "V003"], username="t")
    assert "none of the stores is listed" in str(ex.value)
    assert _q(keep, "SELECT COUNT(*) FROM ARS_BDC_HISTORY")[0][0] == 0


def test_one_run_at_a_time(eng):
    from sqlalchemy import text
    e, keep = eng
    holder = e.connect()
    holder.execute(text("EXEC sp_getapplock @Resource = :r, @LockMode = 'Exclusive', @LockOwner = 'Session'"),
                   {"r": B.LOCK_RESOURCE})
    holder.commit()
    try:
        assert B.is_busy(e)
        with pytest.raises(B.BdcBusy):
            B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001"], username="t")
    finally:
        holder.execute(text("EXEC sp_releaseapplock @Resource = :r, @LockOwner = 'Session'"), {"r": B.LOCK_RESOURCE})
        holder.commit()
        holder.close()
    assert B.is_busy(e) is None
    assert _q(keep, "SELECT COUNT(*) FROM ARS_BDC_HISTORY")[0][0] == 0


def test_failure_part_way_saves_nothing(eng, monkeypatch):
    e, keep = eng
    real = pas.log_operation
    calls = []

    def boom(conn, **kw):
        calls.append(kw["op_key"])
        if len(calls) == 2:
            raise RuntimeError("disk full")
        return real(conn, **kw)

    monkeypatch.setattr(pas, "log_operation", boom)
    with pytest.raises(RuntimeError):
        B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001", "V004"], username="t")
    assert len(calls) == 2
    assert _q(keep, "SELECT COUNT(*) FROM ARS_BDC_HISTORY")[0][0] == 0
    assert _q(keep, "SELECT COUNT(*) FROM ARS_PEND_ALC_OPERATIONS")[0][0] == 0
    assert _q(keep, "SELECT COUNT(*) FROM ARS_PEND_ALC WHERE LAST_BDC_AT IS NOT NULL")[0][0] == 0
    assert B.is_busy(e) is None          # the lock went with the failed run


def test_filter_values_cascade(eng):
    e, keep = eng
    with e.connect() as c:
        v = B.filter_values(c, "FRESH", ["V001", "V004"])
        assert [x["value"] for x in v["src_rdc"]] == ["DH24", "DW01"]   # V004's DH24 line is held, V001's is not
        assert [x["value"] for x in v["maj_cat"]] == ["L_TOPS", "M_JEANS"]  # HELD_MC has nothing to send
        dw = next(x for x in v["src_rdc"] if x["value"] == "DW01")
        assert dw["lines"] == 2 and dw["units"] == 6 and dw["stores"] == 2
        # MAJ_CAT list follows the SRC RDC pick, SRC RDC list follows the MAJ_CAT pick
        v2 = B.filter_values(c, "FRESH", ["V001", "V004"], src_rdc="DH24", maj_cat="L_TOPS")
        assert [x["value"] for x in v2["maj_cat"]] == ["M_JEANS"]
        assert [x["value"] for x in v2["src_rdc"]] == ["DW01"]
        assert [x["value"] for x in B.filter_values(c, "GRT", None)["src_rdc"]] == ["DH24"]
        assert B.filter_values(c, "FRESH", []) == {"src_rdc": [], "maj_cat": []}


def test_several_picks(eng):
    e, keep = eng
    assert B.as_list(" DH24, DW01 ,DH24") == ["DH24", "DW01"]
    assert B.as_list(["CLN_FLOOR CLEANER", ""]) == ["CLN_FLOOR CLEANER"]
    with e.connect() as c:
        both = B.preview(c, "FRESH", ["V001", "V004"], src_rdc=["DH24", "DW01"])["totals"]["units"]
        one = B.preview(c, "FRESH", ["V001", "V004"], src_rdc=["DW01"])["totals"]["units"]
        assert both == 13 and one == 6
        mc = B.preview(c, "FRESH", ["V001", "V004"], maj_cat=["M_JEANS", "L_TOPS"])["totals"]["units"]
        assert mc == 13
        v = B.filter_values(c, "FRESH", ["V001", "V004"], maj_cat=["L_TOPS", "M_JEANS"])
        assert [x["value"] for x in v["src_rdc"]] == ["DH24", "DW01"]
    res = B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001", "V004"],
                     src_rdc=["DW01"], maj_cat=["M_JEANS", "L_TOPS"], username="t")
    assert list(res["bdc_nos"]) == ["DW01"] and res["row_count"] == 2 and res["total_qty"] == 6


def test_held_reasons_and_store_lines(eng):
    from sqlalchemy import text
    e, keep = eng
    keep.execute(text(_rewrite_sql("CREATE TABLE ARS_DIVISION_DELETE_BDC (STORE NVARCHAR(20), DIV NVARCHAR(50))")))
    keep.execute(text(_rewrite_sql("CREATE TABLE ARS_MSA_GEN_ART (MAJ_CAT NVARCHAR(200), DIV NVARCHAR(50))")))
    keep.execute(text(_rewrite_sql("INSERT INTO ARS_DIVISION_DELETE_BDC VALUES ('V001', 'KIDS')")))
    keep.execute(text(_rewrite_sql("INSERT INTO ARS_MSA_GEN_ART VALUES ('M_JEANS', 'MENS'), ('L_TOPS', 'KIDS')")))
    # V001 / art 2 (DW01) goes into an open BDC first
    keep.execute(text(_rewrite_sql("""INSERT INTO ARS_BDC_HISTORY (ALLOCATION_NUMBER, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, BDC_QTY)
                                      VALUES ('2627-DW01-009', 'DH24', 'DW01', 'V001', '0001110002', 4)""")))
    with e.connect() as c:
        held = B.held_by_store(c, "FRESH", ["V001", "V004"])
        assert held["V004"] == [{"rule": "STORE_MAJCAT", "label": "store × MAJ_CAT", "keys": ["HELD_MC"],
                                 "lines": 1, "units": 7.0}]
        assert "V001" not in held                     # V001 has no L_TOPS, so the KIDS delete holds nothing
        keep.execute(text(_rewrite_sql("""INSERT INTO ARS_PEND_ALC (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER,
                                MAJ_CAT, ALLOC_TYPE, ALLOC_QTY) VALUES ('S7', 'DH24', 'DH24', 'V001', '0001110009', 'L_TOPS', 'FRESH', 5)""")))
        held = B.held_by_store(c, "FRESH", ["V001"])
        assert held["V001"] == [{"rule": "DIV_DELETE", "label": "division delete", "keys": ["KIDS"],
                                 "lines": 1, "units": 5.0}]
        lines = {(r["src_rdc"], r["article_number"]): r for r in B.store_lines(c, "FRESH", "v001")}
    assert lines[("DH24", "0001110001")]["status"] == "SEND" and lines[("DH24", "0001110001")]["pend_qty"] == 7
    assert lines[("DH24", "0001110001")]["sessions"] == 2 and lines[("DH24", "0001110001")]["material_no"] == "1110001"
    assert lines[("DW01", "0001110002")]["status"] == "IN OPEN BDC"
    assert lines[("DW01", "0001110002")]["open_bdc_no"] == "2627-DW01-009"
    assert lines[("DH24", "0001110009")]["status"] == "HELD"
    assert (lines[("DH24", "0001110009")]["held_by"], lines[("DH24", "0001110009")]["held_key"]) == ("division delete", "KIDS")
    assert all(r["article_number"] != "0001110005" for r in lines.values())   # GRT line not in a FRESH view
    with pytest.raises(B.BdcError):
        with e.connect() as c:
            B.store_lines(c, "FRESH", "V001, V004")


def test_preview_counts(eng):
    e, keep = eng
    with e.connect() as c:
        pv = B.preview(c, "FRESH", ["V001", "V004"])
    by = {(r["st_cd"], r["src_rdc"]): r for r in pv["rows"]}
    assert by[("V001", "DH24")]["lines"] == 1 and by[("V001", "DH24")]["units"] == 7
    assert by[("V004", "DH24")]["held_units"] == 7 and by[("V004", "DH24")]["lines"] == 0
    assert pv["totals"]["units"] == 13


# ── separate BDC (2026-11-26): liquid / damage-prone MAJ_CATs in a BDC of their own ──
def _add_sep_pending(keep):
    from sqlalchemy import text
    rows = [
        ("S1", "DH24", "V001", "0001110021", "HAND WASH", "FRESH", 6),       # separate, beside main art 1
        ("S1", "DH24", "V004", "0001110023", "HAND WASH", None, 5),          # blank type = FRESH, separate
        ("S1", "DW01", "V001", "0001110022", "LS_FACE WASH", "FRESH", 3),    # DW01 separate
        ("S1", "DH24", "V001", "0001110031", "CLN_DISH_WASH", "GRT", 4),     # GRT separate, no bin
    ]
    for sid, src, st, art, mc, at, aq in rows:
        keep.execute(text(_rewrite_sql("""INSERT INTO ARS_PEND_ALC (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER,
                               MAJ_CAT, ALLOC_TYPE, ALLOC_QTY) VALUES (:s, 'DH24', :src, :st, :a, :mc, :t, :aq)""")),
                     {"s": sid, "src": src, "st": st, "a": art, "mc": mc, "t": at, "aq": aq})


def test_separate_table_made_once_with_the_first_list(eng):
    from sqlalchemy import text
    e, keep = eng
    assert B.next_bdc_no("2627-DH24-009") == "2627-DH24-010"
    assert B.next_bdc_no("2627-DH24-099") == "2627-DH24-100"
    with e.connect() as c:
        assert B.ensure_separate_table(c) is True
        assert B.ensure_separate_table(c) is False          # already there — the list is not put in again
    got = _q(keep, "SELECT STORE, MAJ_CAT, ADDED_BY, VALID_FROM, VALID_TO FROM ARS_SEPARATE_BDC_MAJ_CAT ORDER BY ID")
    assert [r[1] for r in got] == list(B.SEPARATE_SEED)
    assert {(r[0], r[2], r[3], r[4]) for r in got} == {("ALL", "SYSTEM", None, None)}
    # a deleted MAJ_CAT stays deleted (the first list goes in only when the table is made)
    keep.execute(text(_rewrite_sql("DELETE FROM ARS_SEPARATE_BDC_MAJ_CAT WHERE MAJ_CAT = 'HAND WASH'")))
    with e.connect() as c:
        B.ensure_schema(c)
    assert _q(keep, "SELECT COUNT(*) FROM ARS_SEPARATE_BDC_MAJ_CAT WHERE MAJ_CAT = 'HAND WASH'")[0][0] == 0


def test_separate_bdc_fresh_own_bdc_no_and_file(eng):
    """Per SRC RDC: the main BDC and, for the Separate BDC MAJ_CATs, a second BDC NO (the next
    number) and file ..._<SRC>_SEPARATE_...; one transaction; each line key in one BDC only."""
    import json
    e, keep = eng
    _add_sep_pending(keep)
    with e.connect() as c:
        pv = B.preview(c, "FRESH", ["V001", "V004"])
        by = {(r["st_cd"], r["src_rdc"]): r for r in pv["rows"]}
        v1 = by[("V001", "DH24")]
        assert (v1["units"], v1["sep_units"], v1["sep_lines"]) == (13, 6, 1)
        assert (by[("V004", "DH24")]["units"], by[("V004", "DH24")]["sep_units"]) == (5, 5)
        assert by[("V001", "DW01")]["sep_units"] == 3 and pv["totals"]["sep_units"] == 14
        lines = {r["article_number"]: r["bdc_file"] for r in B.store_lines(c, "FRESH", "V001")}
        assert lines["0001110021"] == "SEPARATE" and lines["0001110001"] == "MAIN"
    res = B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001", "V004"], username="t")
    assert res["row_count"] == 6 and res["total_qty"] == 27
    assert (res["file_count"], res["separate_count"], res["rdc_count"], res["separate_lines"]) == (4, 2, 2, 3)
    nos = res["bdc_nos"]
    assert sorted(nos) == ["DH24", "DH24-SEPARATE", "DW01", "DW01-SEPARATE"]
    for src in ("DH24", "DW01"):
        assert nos[f"{src}-SEPARATE"] == B.next_bdc_no(nos[src])
    files = _zip_csvs(res["zip_path"])
    assert len(files) == 4
    sep = next(v for k, v in files.items() if "_DH24_SEPARATE_" in k)
    assert [(r[2], r[3], r[4], r[5], r[6]) for r in sep[1:]] == [
        (nos["DH24-SEPARATE"], "DH24", "1110021", "6", "V001"), (nos["DH24-SEPARATE"], "DH24", "1110023", "5", "V004")]
    main = next(v for k, v in files.items() if "_DH24_" in k and "SEPARATE" not in k)
    assert [(r[4], r[5]) for r in main[1:]] == [("1110001", "7")]
    # history: each BDC its own lines; no store x article in two BDCs
    h = _q(keep, "SELECT ALLOCATION_NUMBER, ST_CD, ARTICLE_NUMBER, MAJ_CAT FROM ARS_BDC_HISTORY")
    assert {r[2] for r in h if r[0] == nos["DH24-SEPARATE"]} == {"0001110021", "0001110023"}
    assert {r[3] for r in h if r[0] in (nos["DH24-SEPARATE"], nos["DW01-SEPARATE"])} == {"HAND WASH", "LS_FACE WASH"}
    assert len({(r[1], r[2]) for r in h}) == len(h) == 6
    ops = _q(keep, "SELECT OP_KEY, SUMMARY, PAYLOAD FROM ARS_PEND_ALC_OPERATIONS ORDER BY OP_ID")
    assert [o[0] for o in ops] == [nos["DH24"], nos["DH24-SEPARATE"], nos["DW01"], nos["DW01-SEPARATE"]]
    p = json.loads(ops[1][2])
    assert "(SEPARATE BDC)" in ops[1][1] and p["bdc_part"] == "SEPARATE" and p["separate_maj_cats"] == ["HAND WASH"]
    assert json.loads(ops[0][2])["bdc_part"] == "MAIN"
    # the separate BDC re-downloads like any other
    with e.connect() as c:
        atype, fd, headers, out = B.history_file(c, nos["DW01-SEPARATE"])
    assert atype == "FRESH" and [(r[4], r[5], r[6]) for r in out] == [("1110022", 3, "V001")]
    # reverting the separate BDC frees only its lines
    with e.connect() as c:
        pas._revert_bdc(c, json.loads(ops[1][2]))
        c.commit()
    assert _q(keep, "SELECT COUNT(*) FROM ARS_BDC_HISTORY")[0][0] == 4
    assert _q(keep, "SELECT COUNT(*) FROM ARS_PEND_ALC WHERE LAST_BDC_AT IS NULL AND MAJ_CAT = 'HAND WASH'")[0][0] == 2


def test_separate_bdc_grt_store_rule_and_period(eng):
    from sqlalchemy import text
    e, keep = eng
    _add_sep_pending(keep)
    with e.connect() as c:
        B.ensure_separate_table(c)
    # GRT: the dish wash line goes in its own GRT BDC, with BIN blank
    res = B.generate(e, alloc_type="GRT", file_date="2026-11-24", stores=["V001"], username="t")
    assert sorted(res["bdc_nos"]) == ["DH24", "DH24-SEPARATE"]
    sep = next(v for k, v in _zip_csvs(res["zip_path"]).items() if "_DH24_SEPARATE_" in k)
    assert sep[0] == B.GRT_HEADERS and [(r[4], r[5], r[7]) for r in sep[1:]] == [("1110031", "4", "")]
    assert res["grt_no_bin_lines"] == 2                    # art 5 (main) + art 31 (separate)
    # a rule for one store: only that store's HAND WASH is separate; an expired rule is not used
    keep.execute(text(_rewrite_sql("DELETE FROM ARS_SEPARATE_BDC_MAJ_CAT WHERE MAJ_CAT = 'HAND WASH'")))
    keep.execute(text(_rewrite_sql("INSERT INTO ARS_SEPARATE_BDC_MAJ_CAT (STORE, MAJ_CAT) VALUES ('V004', 'HAND WASH')")))
    keep.execute(text(_rewrite_sql("UPDATE ARS_SEPARATE_BDC_MAJ_CAT SET VALID_TO = DATEADD(DAY, -1, CAST(SYSDATETIME() AS DATE)) "
                                   "WHERE MAJ_CAT = 'LS_FACE WASH'")))
    with e.connect() as c:
        by = {(r["st_cd"], r["src_rdc"]): r for r in B.preview(c, "FRESH", ["V001", "V004"])["rows"]}
    assert by[("V001", "DH24")]["sep_units"] == 0 and by[("V004", "DH24")]["sep_units"] == 5
    assert by[("V001", "DW01")]["sep_units"] == 0           # FACE WASH rule expired -> main BDC
    res = B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001", "V004"], username="t")
    assert sorted(res["bdc_nos"]) == ["DH24", "DH24-SEPARATE", "DW01"]
    assert next(f for f in res["files"] if f["part"] == "SEPARATE")["lines"] == 1


def _add_fc(keep):
    """FA & CONS lines + the FA & CONS Store Master: V001 ACTIVE 1, V002 ACTIVE 1 (LISTING 0 in the clothing
    master — a FA / CONS BDC does not look at LISTING), V004 ACTIVE 0."""
    from sqlalchemy import text
    keep.execute(text(_rewrite_sql("CREATE TABLE ARS_FACONS_STORE_LIST (st_cd NVARCHAR(20), is_active BIT)")))
    keep.execute(text(_rewrite_sql("INSERT INTO ARS_FACONS_STORE_LIST VALUES ('V001',1), ('V002',1), ('V004',0)")))
    for sid, src, st, art, typ, q in (("FACONS-5", "DH24", "V001", "0005000001", "CONS", 4),
                                      ("FACONS-MANUAL-20261130", "DH24", "V002", "0005000002", "CONS", 3),
                                      ("FACONS-5", "DW01", "V004", "0005000003", "CONS", 2),
                                      ("FACONS-6", "DH24", "V001", "0006000001", "FA", 1)):
        keep.execute(text(_rewrite_sql("""INSERT INTO ARS_PEND_ALC (SESSION_ID, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT,
                               GEN_ART_NUMBER, ALLOC_TYPE, ALLOC_QTY) VALUES (:s, :src, :src, :st, :a, 'CO_BAGS', 'R1', :t, :q)""")),
                     {"s": sid, "src": src, "st": st, "a": art, "t": typ, "q": q})


def test_fa_cons_store_check_uses_the_fa_cons_store_master(eng):
    e, keep = eng
    _add_fc(keep)
    with e.connect() as c:
        chk = B.check_stores(c, ["V001", "V002", "V004", "V003"], "CONS")
        fresh = B.check_stores(c, ["V002"], "FRESH")
    assert [s["st_cd"] for s in chk["ok"]] == ["V001", "V002"]
    why = {s["st_cd"]: s["reason"] for s in chk["skipped"]}
    assert "ACTIVE = 0 on the FA & CONS Store Master" in why["V004"]
    assert why["V003"] == "Not on the FA & CONS Store Master"
    assert chk["ok"][1]["listing"] == 1 and chk["ok"][0]["rdc"] == "DH24"
    assert fresh["ok"] == []                                # clothing still needs LISTING = 1


def test_cons_run_fresh_layout_own_type_and_fresh_run_leaves_it(eng):
    e, keep = eng
    _add_fc(keep)
    # a FRESH run on V001 takes its FRESH lines only — the CONS / FA lines stay unstamped
    B.generate(e, alloc_type="FRESH", file_date=SUNDAY, stores=["V001"], username="t")
    assert _q(keep, "SELECT COUNT(*) FROM ARS_PEND_ALC WHERE ALLOC_TYPE IN ('CONS','FA') AND LAST_BDC_AT IS NOT NULL")[0][0] == 0
    res = B.generate(e, alloc_type="CONS", file_date=SUNDAY, stores=["V001", "V002", "V004"], username="t")
    assert res["alloc_type"] == "CONS" and res["row_count"] == 2 and res["total_qty"] == 7
    assert [s["st_cd"] for s in res["skipped_stores"]] == ["V004"]
    assert list(res["bdc_nos"]) == ["DH24"] and res["zip_name"].startswith("ARS_BDC_CONS_20261129_")
    rows = next(iter(_zip_csvs(res["zip_path"]).values()))
    assert rows[0] == B.FRESH_HEADERS
    assert [(r[4], r[5], r[6], r[7]) for r in rows[1:]] == [("5000001", "4", "V001", SUNDAY), ("5000002", "3", "V002", SUNDAY)]
    h = _q(keep, "SELECT ST_CD, ALLOC_TYPE, BDC_QTY FROM ARS_BDC_HISTORY WHERE ALLOC_TYPE = 'CONS' ORDER BY ST_CD")
    assert [(r[0], r[1], float(r[2])) for r in h] == [("V001", "CONS", 4.0), ("V002", "CONS", 3.0)]
    # only the CONS lines were stamped; the FA line of V001 waits for a FA run
    st = {r[0]: r[1] is not None for r in _q(keep, "SELECT ARTICLE_NUMBER, LAST_BDC_AT FROM ARS_PEND_ALC "
                                                   "WHERE ALLOC_TYPE IN ('CONS','FA')")}
    assert st == {"0005000001": True, "0005000002": True, "0005000003": False, "0006000001": False}
    with e.connect() as c:
        atype, fd, headers, out = B.history_file(c, res["bdc_nos"]["DH24"])
    assert atype == "CONS" and headers == B.FRESH_HEADERS and len(out) == 2


def test_fa_run_with_no_active_store_is_refused(eng):
    e, keep = eng
    _add_fc(keep)
    with pytest.raises(B.BdcError) as ex:
        B.generate(e, alloc_type="FA", file_date=SUNDAY, stores=["V004"], username="t")
    assert "ACTIVE 1 on the FA & CONS Store Master" in str(ex.value)
    assert B.norm_type(" cons ") == "CONS"
    with pytest.raises(B.BdcError):
        B.norm_type("XYZ")
