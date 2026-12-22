"""
BDC Check's BDC list and line read on a REAL SQL Server — app.services.bdc_check_service:

  - the picker lists a BDC while SAP has not taken it: no line DO'd, not closed on the Open BDC Report,
    some line still OPEN;
  - lines cancelled in ARS after Generate (Adhoc Close) do NOT keep a BDC out (2026-12-03: 2627-DH24-023,
    13 of 43,441 lines adhoc-closed 4 minutes after Generate, was missing from the list);
  - the check reads every line of such a BDC (its SAP file still has the cancelled lines).

Opt-in like tests/test_bdc_generate_sqlserver.py (ARS_TEST_MSSQL); same ## tables.
"""
from __future__ import annotations

import pytest

from app.services import bdc_check_service as BC
from tests.test_bdc_generate_sqlserver import DSN, _q, _rewrite_sql, eng  # noqa: F401  (fixture)

pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")


def _lines(keep, no, rows, src="DH24"):
    """rows = [(store, article, qty, status, do_received, closed_by)]"""
    from sqlalchemy import text
    for st, art, qty, status, do_rec, by in rows:
        keep.execute(text(_rewrite_sql(
            "INSERT INTO ARS_BDC_HISTORY (ALLOCATION_NUMBER, RDC, SRC_RDC, ST_CD, ARTICLE_NUMBER, MAJ_CAT, BDC_QTY, "
            "DO_RECEIVED, STATUS, CLOSED_BY) VALUES (:n, :s, :s, :st, :a, 'M_SUIT', :q, :d, :x, :b)")),
            {"n": no, "s": src, "st": st, "a": art, "q": qty, "d": do_rec, "x": status, "b": by})


def test_list_keeps_a_bdc_with_adhoc_cancelled_lines_and_reads_every_line(eng):
    from sqlalchemy import text
    e, keep = eng
    keep.execute(text(_rewrite_sql("ALTER TABLE ARS_BDC_HISTORY ADD CLOSED_BY NVARCHAR(100) NULL")))
    _lines(keep, "2627-DH24-023", [("HL03", "1113095852005", 1, "OPEN", 0, None),
                                   ("HL03", "1113095853005", 1, "CANCELLED", 0, None),     # Adhoc Close
                                   ("HL11", "1113095854004", 2, "OPEN", 0, None)])
    _lines(keep, "2627-DH24-024", [("HL03", "1240065124001", 24, "OPEN", 0, None)])
    _lines(keep, "2627-DH24-021", [("HL03", "1240065124001", 24, "CONFIRMED", 24, None),   # DO'd
                                   ("HL11", "1240065124001", 24, "CANCELLED", 0, None)])
    _lines(keep, "2627-DH24-005", [("HL03", "1111113735006", 5, "CANCELLED", 0, "boss"),   # Open BDC Report close
                                   ("HL11", "1111113735006", 5, "OPEN", 0, None)])
    _lines(keep, "2627-DW01-099", [("HB06", "1111113735006", 5, "CANCELLED", 0, None)], src="DW01")  # nothing open

    with e.connect() as c:
        got = {b["bdc_no"]: b for b in BC.bdc_list(c, 14)}
        assert sorted(got) == ["2627-DH24-023", "2627-DH24-024"]
        b = got["2627-DH24-023"]
        assert (b["lines"], b["open_lines"], b["do_lines"], b["cancelled_lines"]) == (3, 2, 0, 1)
        assert (b["stores"], b["articles"], b["qty"], b["src_rdc"], b["alloc_type"]) == (2, 3, 4.0, "DH24", "FRESH")

        ls = BC.read_lines(c, ["2627-DH24-023"])
        assert [(x["store"], x["art_raw"], x["status"]) for x in ls] == [
            ("HL03", "1113095852005", "OPEN"), ("HL03", "1113095853005", "CANCELLED"),
            ("HL11", "1113095854004", "OPEN")]

        counts = {r[0]: tuple(r[1:]) for r in c.execute(text(
            f"SELECT ALLOCATION_NUMBER, {BC._counts_sql(c)} FROM ARS_BDC_HISTORY GROUP BY ALLOCATION_NUMBER"))}
    assert counts["2627-DH24-005"][4] == 1 and counts["2627-DH24-021"][2] == 1
    assert [m.split(":")[0] for m in BC.not_open(counts)] == ["2627-DH24-005", "2627-DH24-021", "2627-DW01-099"]
