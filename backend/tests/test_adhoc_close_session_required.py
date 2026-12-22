"""Adhoc Close: SESSION_ID is required on every row (user 2026-11-26) — the parts
that need no database: the input check, the ready-upload Excel and the log text.
The SQL side (close, NOT_IN_SESSION, Fill sessions) is in
test_adhoc_close_qty_sqlserver.py."""
from __future__ import annotations

import io

import pandas as pd
import pytest

from app.services.pend_alc_service import (ADHOC_FILE_COLS, adhoc_close_xlsx,
                                           normalise_adhoc_close_rows)


def _r(sid="S1", **kw):
    return {"src_rdc": "DH24", "st_cd": "V001", "article_number": "A1", "session_id": sid, **kw}


def test_rows_without_session_are_refused_in_one_line():
    lines, errors = normalise_adhoc_close_rows([_r(), _r(sid=""), _r(sid=None, row_no=7), _r(sid="  ")])
    assert len(lines) == 1 and lines[0]["sid"] == "S1"
    assert len(errors) == 1
    assert errors[0].startswith("SESSION_ID is required")
    assert "missing on 3 row(s): 2, 7, 4" in errors[0]              # the file's own row numbers


def test_many_rows_without_session_list_the_first_ten():
    _, errors = normalise_adhoc_close_rows([_r(sid="") for _ in range(25)])
    assert "missing on 25 row(s): 1, 2, 3, 4, 5, 6, 7, 8, 9, 10 … +15 more" in errors[0]


def test_missing_session_comes_first_and_other_errors_still_show():
    _, errors = normalise_adhoc_close_rows([_r(sid=""), _r(qty="2.5")])
    assert errors[0].startswith("SESSION_ID is required") and "whole number" in errors[1]


def test_fill_sessions_reads_rows_without_session():
    lines, errors = normalise_adhoc_close_rows([_r(sid=""), _r(sid="", qty="3")], require_session=False)
    assert errors == [] and len(lines) == 1                           # same key → merged
    assert lines[0]["sid"] == "" and lines[0]["qty"] is None          # a blank QTY wins = close all


def test_ready_upload_excel_has_the_template_columns_first():
    rows = [{"src_rdc": "DH24", "st_cd": "V001", "article_number": "A1", "session_id": "S1",
             "qty": 5, "reason": "r", "pending": 13.0}]
    data = adhoc_close_xlsx(rows, {"PENDING_IN_SESSION": "pending"},
                            {"Nothing pending": ([{"row": 3, "article_number": "ZZ"}],
                                                 {"FROM_ROW": "row", "ARTICLE_NUMBER": "article_number"})})
    book = pd.read_excel(io.BytesIO(data), sheet_name=None, dtype=str, keep_default_na=False)
    assert list(book) == ["AdhocClose", "Nothing pending"]
    first = book["AdhocClose"]
    assert list(first.columns) == ADHOC_FILE_COLS + ["PENDING_IN_SESSION"]
    assert first.iloc[0][ADHOC_FILE_COLS].tolist() == ["DH24", "V001", "A1", "S1", "5", "r"]
    assert book["Nothing pending"].iloc[0].tolist() == ["3", "ZZ"]
    # the upload reads the first sheet only and ignores the note column
    up = pd.read_excel(io.BytesIO(data), dtype=str)
    assert list(up.columns)[:6] == ADHOC_FILE_COLS


@pytest.mark.parametrize("sessions, text", [
    ([], ""),
    (["S1"], " from session S1"),
    (["S1", "S2"], " from sessions S1, S2"),
    (["S1", "S2", "S3", "S4", "S5"], " from sessions S1, S2, S3 (+2 more)"),
])
def test_operations_log_summary_names_the_sessions(sessions, text):
    from app.api.v1.endpoints.pend_alc import _sessions_text
    assert _sessions_text(sessions) == text
