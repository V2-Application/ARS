"""
backend/sql/vw_master_store.sql on a REAL SQL Server, on both plant-master layouts.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance
(never prod), connected to tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_vw_master_store_sqlserver.py -v

The view's SELECT is run as a plain query over session #temp tables (a view can't
read #temp tables, and the test login may not create objects).

20-Nov-2026: the Snowflake source of GD_SF_STORE_PLANT_MASTER changed from
ARS_BRONZE.STORE_PLANT_MASTER (text columns, ID, FEST_STATUS) to
AKS_SILVER.SLV_MIS_STORE_MASTER (typed columns, SN, no FEST_STATUS) and the view
failed with binding errors. The view must now work on BOTH layouts:
  - listed stores only, one row each (the ACT plant row beats a closed duplicate)
  - dates parse from text and from DATE; Excel's zero date (30-12-1899) is no date,
    so it never makes a store inactive
  - FEST_STATUS is always 'NA'; a store with no plant row is active with 'NA' dims
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
needs_sql = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

VIEW_FILE = Path(__file__).resolve().parents[1] / "sql" / "vw_master_store.sql"


def _select() -> str:
    src = VIEW_FILE.read_text(encoding="utf-8")
    batch = next(b for b in re.split(r"(?im)^\s*GO\s*$", src) if "CREATE OR ALTER VIEW" in b)
    body = batch.split("CREATE OR ALTER VIEW [dbo].[VW_MASTER_STORE]", 1)[1]
    body = re.sub(r"^\s*AS\s*\n", "", body, count=1).strip().rstrip(";").strip()
    return (body.replace("dbo.Master_ALC_INPUT_ST_MASTER", "[#ZZVG_ST]")
                .replace("dbo.GD_SF_STORE_PLANT_MASTER", "[#ZZVG_PM]"))


NEW_LAYOUT = """CREATE TABLE [#ZZVG_PM] (SN BIGINT, ZONE VARCHAR(10), REG VARCHAR(10), AREA VARCHAR(10),
    ST_FULL_NM VARCHAR(50), ST_CD VARCHAR(10), ST_NM VARCHAR(50), ST_PART VARCHAR(10), RDC_CD VARCHAR(10),
    RDC_NM VARCHAR(10), ST_TYP VARCHAR(20), ST_FIX DECIMAL(18,3), AVG_AREA_PER_FIX DECIMAL(18,3),
    AVG_PSF DECIMAL(18,2), EXCESS_DAYS BIGINT, ST_STAT VARCHAR(10), STATE VARCHAR(50), ST_AREA DECIMAL(18,2),
    ST_OP_DT DATE, ST_CL_DT DATE, ZONE_RETAIL VARCHAR(10), IN_TR_DAYS BIGINT, OLD_NEW VARCHAR(10),
    ACT_ST_AREA DECIMAL(18,2), UPDATED_AT DATETIME2, _GD_RUN_ID BIGINT, _GD_LOADED_AT DATETIME2(0));
INSERT INTO [#ZZVG_PM] (SN, ZONE, REG, ST_FULL_NM, ST_CD, ST_TYP, ST_FIX, ST_STAT, STATE, ST_OP_DT, ST_CL_DT, OLD_NEW) VALUES
    (1, 'EAST', 'R1', 'PATNA', 'HB05', 'STORE', 920.085, 'ACT', 'BIHAR', '2012-04-29', NULL, 'OLD'),
    (2, 'EAST', 'R1', 'PATNA OLD ROW', 'HB05', 'STORE', 1, 'IN-ACT', 'BIHAR', '2010-01-01', '2011-01-01', 'CLOSED'),
    (3, 'NA', 'R17', 'DN02 HUB', 'DN02', 'HUB', 0, 'ACT', NULL, '2020-01-01', '1899-12-30', 'NEW'),
    (4, 'NA', NULL, 'CONTAI', 'HW50', 'STORE', 0, 'IN-ACT', NULL, NULL, NULL, 'CLOSED');"""

OLD_LAYOUT = """CREATE TABLE [#ZZVG_PM] (SN VARCHAR(10), ZONE VARCHAR(10), REG VARCHAR(10), AREA VARCHAR(10),
    ST_FULL_NM VARCHAR(50), ST_CD VARCHAR(10), ST_NM VARCHAR(50), ST_PART VARCHAR(10), FEST_STATUS VARCHAR(10),
    ST_TYP VARCHAR(20), ST_FIX VARCHAR(20), AVG_AREA_PER_FIX VARCHAR(20), AVG_PSF VARCHAR(20),
    EXCESS_DAYS VARCHAR(20), ST_STAT VARCHAR(10), STATE VARCHAR(50), ST_AREA VARCHAR(20), ST_OP_DT VARCHAR(20),
    ST_CL_DT VARCHAR(20), NO_OF_FLR VARCHAR(10), IN_TR_DAYS VARCHAR(10), OLD_NEW VARCHAR(10), ID INT,
    _GD_RUN_ID BIGINT, _GD_LOADED_AT DATETIME2(0));
INSERT INTO [#ZZVG_PM] (ID, ZONE, REG, ST_FULL_NM, ST_CD, FEST_STATUS, ST_TYP, ST_FIX, ST_STAT, STATE, ST_OP_DT, ST_CL_DT, OLD_NEW) VALUES
    (1, 'EAST', 'R1', 'PATNA', 'HB05', 'DW01', 'STORE', '920.085', 'ACT', 'BIHAR', '29-Apr-12', '0.00', 'OLD'),
    (2, 'EAST', 'R1', 'PATNA OLD ROW', 'HB05', 'DW01', 'STORE', '1', 'IN-ACT', 'BIHAR', '1-Jan-10', '1/1/2011', 'CLOSED'),
    (3, '#N/A', 'NA', 'DN02 HUB', 'DN02', 'NA', 'HUB', 'NA', 'ACT', '', '1/1/2020', 'NA', 'NEW'),
    (4, 'NA', 'NA', 'CONTAI', 'HW50', 'DW01', 'STORE', '0', 'IN-ACT', '', 'NA', 'NA', 'CLOSED');"""

STORE_MASTER = """CREATE TABLE [#ZZVG_ST] (ST_CD NVARCHAR(10), ST_NM NVARCHAR(50), RDC NVARCHAR(10), HUB NVARCHAR(10),
    ST_STATUS NVARCHAR(10), LISTING INT, OP_DT DATE, MANUAL_ST_PRIORITY INT, SL_CVR DECIMAL(9,2),
    INT_DAYS INT, PRD_DAYS INT);
INSERT INTO [#ZZVG_ST] VALUES
    ('HB05', 'PTN', 'DW01', 'DK02', 'OLD', 1, '2012-04-29', NULL, 2, 3, 2),
    ('DN02', 'HUB-DN02', 'DW01', NULL, 'OLD', 1, NULL, NULL, 2, 3, 2),
    ('HW50', 'CONTAI', 'DW01', NULL, 'OLD', 1, NULL, NULL, 2, 3, 2),
    ('ZZ99', 'NO PLANT ROW', 'DH24', NULL, 'UPC', 1, NULL, NULL, 2, 3, 2),
    ('XX01', 'UNLISTED', 'DH24', NULL, 'OLD', 0, NULL, NULL, 2, 3, 2);"""


@pytest.fixture()
def cur():
    cn = pyodbc.connect(DSN, autocommit=True)
    c = cn.cursor()
    c.execute("IF OBJECT_ID('tempdb..#ZZVG_ST') IS NOT NULL DROP TABLE [#ZZVG_ST];"
              "IF OBJECT_ID('tempdb..#ZZVG_PM') IS NOT NULL DROP TABLE [#ZZVG_PM];")
    c.execute(STORE_MASTER)
    yield c
    cn.close()


@needs_sql
@pytest.mark.parametrize("layout", ["new_typed_sn", "old_text_id"])
def test_view_select_on_both_layouts(cur, layout):
    cur.execute(NEW_LAYOUT if layout == "new_typed_sn" else OLD_LAYOUT)
    cur.execute(_select())
    cols = [d[0] for d in cur.description]
    rows = {r[cols.index("ST_CD")]: dict(zip(cols, r)) for r in cur.fetchall()}
    assert sorted(rows) == ["DN02", "HB05", "HW50", "ZZ99"]            # listed only, no fan-out
    hb = rows["HB05"]
    assert hb["ST_FULL_NM"] == "PATNA" and hb["ST_STAT"] == "ACT" and hb["IS_ACTIVE"] == 1   # ACT row won
    assert str(hb["PLANT_OP_DT"]) == "2012-04-29" and hb["ST_CL_DT"] is None
    assert float(hb["ST_FIX"]) == 920.085 and hb["FEST_STATUS"] == "NA" and hb["HAS_PLANT"] == 1
    dn = rows["DN02"]
    assert dn["ST_CL_DT"] is None and dn["IS_ACTIVE"] == 1 and dn["ZONE"] == "NA"   # no Excel zero-date close
    assert str(dn["PLANT_OP_DT"]) == "2020-01-01"
    assert rows["HW50"]["IS_ACTIVE"] == 0                                # IN-ACT / CLOSED
    zz = rows["ZZ99"]
    assert zz["HAS_PLANT"] == 0 and zz["IS_ACTIVE"] == 1 and zz["ZONE"] == "NA" and zz["FEST_STATUS"] == "NA"


def test_view_reads_no_column_outside_both_layouts():
    """The header lists the plant columns the view may read; every P.<col> / PM.<col> is in it,
    and FEST_STATUS / ID / SN are not read (they are in only one layout)."""
    src = VIEW_FILE.read_text(encoding="utf-8")
    body = src.split("CREATE OR ALTER VIEW", 1)[1].split("\nGO", 1)[0]
    used = set(re.findall(r"\bP(?:M)?\.([A-Z_][A-Z0-9_]*)", body)) - {"ST_CD_KEY", "RN"}
    allowed = {"ST_CD", "ST_FULL_NM", "ZONE", "REG", "AREA", "STATE", "ST_PART", "ST_TYP", "ST_STAT", "OLD_NEW",
               "ST_OP_DT", "ST_CL_DT", "ST_AREA", "ST_FIX", "AVG_PSF", "EXCESS_DAYS", "_GD_LOADED_AT"}
    assert used <= allowed, used - allowed
