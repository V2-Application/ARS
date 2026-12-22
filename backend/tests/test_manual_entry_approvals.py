"""Manual Entry on the approval engine (approvals/connectors/manual_pend.py, 2026-12-11): a send becomes request
lines per MAJ_CAT (rows kept as compact lists), rows over the stock / MAJ_CAT need check go only when asked, a data
error refuses the send, the rows' conditions, the resend payload, and the write (check again, insert, ops log, all
on the caller's transaction). No database: the check and the pending writer are stubbed."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import manual_pend_check as mpc  # noqa: E402
from app.services import pend_alc_service as pas  # noqa: E402
from app.services import sz1_approve_service as sz1  # noqa: E402
from app.services.approvals import flow  # noqa: E402
from app.services.approvals.connectors import manual_pend as mp  # noqa: E402
from app.services.approvals.connectors.manual_pend import ManualPend  # noqa: E402
from app.services.approvals.requests import Refused  # noqa: E402

C = ManualPend()

# article → (MAJ_CAT, errors): [] = OK, NO_STOCK / NEED_SHORT = over the check (approvable), NO_STORE = data error
OUTCOME = {"A1": ("M_JEANS", []), "A2": ("M_JEANS", ["NO_STOCK"]), "A3": ("L_KURTI", []),
           "A4": ("L_KURTI", ["NEED_SHORT"]), "A9": ("L_KURTI", ["NO_STORE"])}


def fake_check(conn, rows, default_alloc_type=None):
    lines = []
    for r in rows:
        mc, errs = OUTCOME[r["article_number"]]
        lines.append({"row": r["row"], "status": "ERROR" if errs else "OK", "errors": errs,
                      "error_text": "; ".join(f"{e} text" for e in errs), "src_rdc": r.get("src_rdc") or "DW01",
                      "st_cd": r["st_cd"], "article_number": r["article_number"], "alloc_qty": float(r["alloc_qty"]),
                      "maj_cat": mc, "gen_art_number": "G" + r["article_number"], "clr": "RED",
                      "remarks": r.get("remarks"), "stock_type": (r.get("alloc_type") or default_alloc_type or "FRESH"),
                      "can_approve": bool(errs) and mpc.can_approve(errs)})
    return {"lines": lines}


def row(n, art, qty=10, st="S001", typ=None, rmk=None):
    return {"row": n, "src_rdc": "DW01", "st_cd": st, "article_number": art, "alloc_qty": str(qty),
            "alloc_type": typ, "remarks": rmk}


@pytest.fixture(autouse=True)
def _stub_check(monkeypatch):
    monkeypatch.setattr(mpc, "check_manual_rows", fake_check)


def test_ok_rows_become_one_line_per_maj_cat():
    prep = C.prepare(None, {"rows": [row(1, "A1", 10), row(2, "A3", 5, st="S002", typ="GRT", rmk="top up")],
                            "file_name": "jeans.xlsx"}, "deepak", None)
    assert [x["ITEM"] for x in prep["LINES"]] == ["L_KURTI", "M_JEANS"]
    token = prep["LINES"][0]["KEY"].split(":")[0]
    assert [x["KEY"] for x in prep["LINES"]] == [f"{token}:L_KURTI:1", f"{token}:M_JEANS:1"]
    assert prep["LINES"][0]["DATA"]["R"] == [[2, "DW01", "S002", "A3", "GRT", 5.0, "top up", ""]]
    assert prep["FACTS"] == {"SCOPES": ["FRESH", "GRT"], "ROWS": 2, "QTY": 15.0, "OVER_ROWS": 0, "OVER_QTY": 0,
                             "MAJ_CATS": 2}
    assert prep["TITLE"] == "2 row(s) · 15 pcs · FRESH/GRT · jeans.xlsx"
    assert prep["SUMMARY"]["FILE"] == "jeans.xlsx" and prep["SUMMARY"]["MAJ_CATS"] == 2


def test_every_send_has_its_own_keys():
    a = C.prepare(None, {"rows": [row(1, "A1")]}, "deepak", None)
    b = C.prepare(None, {"rows": [row(1, "A1")]}, "deepak", None)
    assert a["LINES"][0]["KEY"] != b["LINES"][0]["KEY"]      # rows waiting elsewhere never block a new send


def test_rows_over_the_check_go_only_when_asked():
    rows = [row(1, "A1"), row(2, "A2", 7)]
    with pytest.raises(Refused, match="no longer pass the stock / MAJ_CAT need check") as e:
        C.prepare(None, {"rows": rows}, "deepak", None)
    assert e.value.errors == [{"where": "row 2", "error": "NO_STOCK text"}]
    prep = C.prepare(None, {"rows": rows, "include_over": True}, "deepak", None)
    r2 = prep["LINES"][0]["DATA"]["R"][1]
    assert r2[mp.R_WHY] == "NO_STOCK|NO_STOCK text"
    assert prep["FACTS"]["OVER_ROWS"] == 1 and prep["FACTS"]["OVER_QTY"] == 7.0
    assert "1 over the check" in prep["TITLE"]


def test_a_data_error_refuses_the_whole_send():
    with pytest.raises(Refused, match="1 row\\(s\\) have a data error to correct — nothing sent") as e:
        C.prepare(None, {"rows": [row(1, "A1"), row(2, "A9")], "include_over": True}, "deepak", None)
    assert e.value.errors[0]["where"] == "row 2"
    with pytest.raises(Refused, match="No rows"):
        C.prepare(None, {"rows": []}, "deepak", None)


def test_a_big_maj_cat_is_split_into_parts(monkeypatch):
    monkeypatch.setattr(mp, "LINE_ROWS", 2)
    prep = C.prepare(None, {"rows": [row(i, "A1", st=f"S{i:03}") for i in range(1, 6)]}, "deepak", None)
    assert [len(x["DATA"]["R"]) for x in prep["LINES"]] == [2, 2, 1]
    assert [x["DATA"]["PART"] for x in prep["LINES"]] == [1, 2, 3]
    assert C.line_view(prep["LINES"][1]["DATA"])["MAJ_CAT"] == "M_JEANS (part 2)"


def test_line_view_and_route_facts_of_a_check():
    prep = C.prepare(None, {"rows": [row(1, "A3", 4), row(2, "A4", 6, st="S009")], "include_over": True},
                     "deepak", None)
    v = C.line_view(prep["LINES"][0]["DATA"])
    assert v == {"MAJ_CAT": "L_KURTI", "ROWS": 2, "PCS": 10, "OVER_ROWS": 1, "OVER_PCS": 6, "WHY_OVER": "NEED SHORT 1",
                 "STORES": 2, "SRC_RDC": "DW01", "TYPE": "FRESH"}
    res = fake_check(None, [row(1, "A3", 4), row(2, "A4", 6), row(3, "A9")])
    assert C.facts_of_check(res, False) == {"SCOPES": ["FRESH"], "ROWS": 1, "QTY": 4.0, "OVER_ROWS": 0, "OVER_QTY": 0,
                                            "MAJ_CATS": 1, "ITEMS": ["L_KURTI"]}
    f = C.facts_of_check(res, True)
    assert (f["ROWS"], f["OVER_ROWS"], f["QTY"]) == (2, 1, 10.0)


def test_rows_by_type_and_conditions():
    rows = [{"SORT": 1, "SCOPE": "*", "WHEN_RULE": "OVER_GT", "THRESHOLD": 0, "ACTIVE": True},
            {"SORT": 2, "SCOPE": "GRT", "WHEN_RULE": "QTY_GT", "THRESHOLD": 500, "ACTIVE": True},
            {"SORT": 3, "SCOPE": "*", "WHEN_RULE": "ALWAYS", "THRESHOLD": None, "ACTIVE": True}]
    assert flow.match(rows, {"SCOPES": ["FRESH"], "ROWS": 3, "QTY": 30, "OVER_ROWS": 1}, C)["SORT"] == 1
    assert flow.match(rows, {"SCOPES": ["GRT"], "ROWS": 3, "QTY": 900, "OVER_ROWS": 0}, C)["SORT"] == 2
    assert flow.match(rows, {"SCOPES": ["GRT"], "ROWS": 3, "QTY": 90, "OVER_ROWS": 0}, C)["SORT"] == 3
    assert C.holds("ROWS_GT", 100, {"ROWS": 101}) and not C.holds("ROWS_GT", 100, {"ROWS": 100})
    assert C.scopes(None) == ["FRESH", "GRT", "FA", "CONS"]
    assert C.rights({}) == ["CREATE"]


def test_resend_payload_sends_the_same_rows_again():
    prep = C.prepare(None, {"rows": [row(2, "A2", 7, rmk="r2"), row(1, "A1")], "include_over": True}, "deepak", None)
    p = C.payload_of(prep["LINES"], {"REMARKS": "for diwali", "SOURCE": "UPLOAD", "SUMMARY": '{"FILE": "x.xlsx"}'})
    assert [r["row"] for r in p["rows"]] == [1, 2]
    assert p["rows"][1] == {"row": 2, "src_rdc": "DW01", "st_cd": "S001", "article_number": "A2", "alloc_qty": 7.0,
                            "alloc_type": "FRESH", "remarks": "r2"}
    assert p["include_over"] and p["remarks"] == "for diwali" and p["file_name"] == "x.xlsx"


class _Conn:
    def execute(self, *a, **k):   # pragma: no cover - the stubs below never reach the database
        raise AssertionError("no SQL expected")


@pytest.fixture
def written(monkeypatch):
    got = {}
    monkeypatch.setattr(mpc, "take_lock", lambda conn: True)
    monkeypatch.setattr(mpc, "release_lock", lambda conn: got.setdefault("released", True))
    monkeypatch.setattr(sz1, "assert_txn_alive", lambda conn: None)

    def w(conn, rows, session_id=None):
        assert isinstance(conn, sz1.NoCommit)       # the writer's own commit cannot end the engine's transaction
        got["rows"], got["sid"] = rows, session_id
        return {"inserted": len(rows), "inserted_ids": list(range(1, len(rows) + 1)), "msa_adjusted": {}}
    monkeypatch.setattr(pas, "write_manual_pend_alc", w)
    monkeypatch.setattr(pas, "log_operation", lambda conn, **k: got.setdefault("log", k))
    return got


def _lines(rows, include_over=True):
    prep = C.prepare(None, {"rows": rows, "include_over": include_over}, "deepak", None)
    return [{**x, "ID": 40 + i} for i, x in enumerate(prep["LINES"])]


def test_an_approval_writes_the_rows_with_the_request_in_remarks(written):
    lines = _lines([row(1, "A1", 10, rmk="own note"), row(2, "A2", 7)])
    out = C.write(_Conn(), {"REQ_ID": 12, "CREATED_BY": "deepak"}, lines, "Ajay (9000000001)")
    rs = written["rows"]
    assert [r["remarks"] for r in rs] == ["REQ-12: own note", "REQ-12 APPROVED AS IS (NO STOCK)"]
    assert rs[0]["maj_cat"] == "M_JEANS" and rs[0]["gen_art_number"] == "GA1" and rs[0]["alloc_qty"] == 10.0
    assert written["sid"].startswith("MANUAL-") and written["sid"].endswith("-REQ12-40")
    log = written["log"]
    assert log["op_type"] == "MANUAL" and log["payload"]["req_id"] == 12 and log["payload"]["over_rows"] == 1
    assert log["created_by"] == "deepak" and "1 row(s) approved as they are" in log["summary"]
    assert out["inserted"] == 2 and out["qty"] == 17.0 and out["over"] == 1 and written["released"]
    assert C.written_text(out).startswith("2 row(s) / 17 pcs saved to pending")


def test_a_data_error_now_writes_nothing(written, monkeypatch):
    lines = _lines([row(1, "A1")])
    monkeypatch.setitem(OUTCOME, "A1", ("M_JEANS", ["NO_STORE"]))
    with pytest.raises(ValueError, match="data error now"):
        C.write(_Conn(), {"REQ_ID": 3, "CREATED_BY": "deepak"}, lines, "Ajay")
    assert "rows" not in written and written["released"]


def test_rows_over_the_check_with_no_approver_need_the_makers_right(written, monkeypatch):
    lines = _lines([row(1, "A2")])
    monkeypatch.setattr(ManualPend, "maker_may_approve", lambda self, req: False)
    with pytest.raises(ValueError, match="nobody approved them"):
        C.write(_Conn(), {"REQ_ID": 5, "CREATED_BY": "deepak", "DIRECT": "No approval row"}, lines, "deepak")
    monkeypatch.setattr(ManualPend, "maker_may_approve", lambda self, req: True)
    assert C.write(_Conn(), {"REQ_ID": 5, "CREATED_BY": "deepak", "DIRECT": "top-level approver"}, lines,
                   "deepak")["over"] == 1


def test_a_busy_lock_writes_nothing(written, monkeypatch):
    monkeypatch.setattr(mpc, "take_lock", lambda conn: False)
    with pytest.raises(ValueError, match="another manual upload"):
        C.write(_Conn(), {"REQ_ID": 7, "CREATED_BY": "deepak"}, _lines([row(1, "A1")]), "Ajay")


def test_manual_entry_is_on_the_registry():
    from app.services.approvals import registry
    assert registry.get("MANUAL_PEND").NAME == "Manual Entry"
    assert registry.get("MANUAL_PEND").OFF_WITHOUT_ROWS
