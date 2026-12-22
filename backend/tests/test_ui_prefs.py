"""
Table views on the server (app.services.ui_prefs): a user's own view, the admin default, back to default,
the Display for all tables, admin-only defaults and the Settings list — on an in-memory SQLite engine
(the same SQLAlchemy Core statements as on SQL Server).

    python -m pytest tests/test_ui_prefs.py -v
"""
import os
import sys
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.services import ui_prefs as up  # noqa: E402


@pytest.fixture(autouse=True)
def mem_db():
    e = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    up._engine_override = e
    up._ready.clear()
    yield e
    up._engine_override = None
    up._ready.clear()


def U(uid, name, *roles):
    return SimpleNamespace(id=uid, username=name, role_codes=list(roles))


ADMIN, RAVI, ASHA = U(1, "santosh", "ADMIN"), U(2, "ravi", "USER"), U(3, "asha", "USER")
T = "alcReport.table.alc.st"


def test_user_view_saved_and_loaded_only_for_that_user():
    up.save_mine(RAVI, T, {"hidden": ["ZONE"]}, "ST one-liner", "/reports/alc-report")
    assert up.load(RAVI)["mine"][T] == {"hidden": ["ZONE"]}
    assert T not in up.load(ASHA)["mine"]
    up.save_mine(RAVI, T, {"hidden": ["ZONE", "REG"]})            # second save updates, no duplicate row
    assert up.load(RAVI)["mine"][T]["hidden"] == ["ZONE", "REG"]


def test_default_is_admin_only_and_seen_by_every_user():
    with pytest.raises(PermissionError):
        up.save_default(RAVI, T, {"hidden": ["HUB"]})
    up.save_default(ADMIN, T, {"hidden": ["HUB"]}, "ST one-liner", "/reports/alc-report")
    for u in (RAVI, ASHA, ADMIN):
        d = up.load(u)["defaults"][T]
        assert d["prefs"] == {"hidden": ["HUB"]} and d["updated_by"] == "santosh" and d["updated_at"] is not None
    assert up.load(ADMIN)["admin"] is True and up.load(RAVI)["admin"] is False


def test_back_to_default_removes_only_the_users_view():
    up.save_default(ADMIN, T, {"hidden": ["HUB"]})
    up.save_mine(RAVI, T, {"hidden": []})
    up.save_mine(ASHA, T, {"hidden": ["RDC"]})
    assert up.clear_mine(RAVI, T) == 1
    assert T not in up.load(RAVI)["mine"] and T in up.load(ASHA)["mine"]
    assert up.load(RAVI)["defaults"][T]["prefs"] == {"hidden": ["HUB"]}


def test_display_for_all_tables_and_settings_list():
    up.save_default(ADMIN, up.ALL_TABLES, {"text": "L", "numbers": "auto"})
    up.save_mine(RAVI, up.ALL_TABLES, {"text": "S"})
    up.save_mine(ASHA, T, {"hidden": ["ZONE"]})
    rows = {r["table_id"]: r for r in up.list_defaults()}
    assert rows["*"]["label"] == "All tables" and rows["*"]["users_own"] == 1
    assert "Text L" in rows["*"]["what"] and "Numbers Auto k·L·Cr" in rows["*"]["what"]
    with pytest.raises(PermissionError):
        up.clear_default(RAVI, up.ALL_TABLES)
    assert up.clear_default(ADMIN, up.ALL_TABLES) == 1
    assert up.list_defaults() == []


def test_bad_input_refused():
    with pytest.raises(ValueError):
        up.save_mine(RAVI, "", {"a": 1})
    with pytest.raises(ValueError):
        up.save_mine(RAVI, T, ["not", "an", "object"])
    with pytest.raises(ValueError):
        up.save_mine(RAVI, T, {"x": "y" * (up.MAX_JSON + 1)})


def test_super_admin_counts_as_admin():
    assert up.is_admin(U(9, "root", "SUPER_ADMIN")) and not up.is_admin(U(8, "x"))


def test_summary_words():
    assert up.summary("*", {"freeze": 1, "zebra": True, "numbers": "auto"}) == "Freeze 1, Zebra on, Numbers Auto k·L·Cr"
    assert up.summary("t", {"hidden": ["A", "B"], "display": {"text": "L"}}) == "Text L, 2 hidden"


# ── named views (user, 2026-11-27: "view format defined user wise so that can select as required") ──
def test_named_views_kept_per_user_and_replaced_by_name():
    up.save_view(RAVI, T, "Short stores", {"hidden": ["ZONE"]}, label="ST one-liner", page="/reports/alc-report")
    up.save_view(RAVI, T, "  Short   stores ", {"hidden": ["ZONE", "REG"]})      # same name (spaces folded) replaces it
    up.save_view(RAVI, T, "All columns", {"hidden": []})
    v = up.load(RAVI)["views"][T]
    assert sorted(v) == ["All columns", "Short stores"]
    assert v["Short stores"]["prefs"] == {"hidden": ["ZONE", "REG"]} and v["Short stores"]["by"] == "ravi" and v["Short stores"]["at"]
    assert v["All columns"].get("label") is None and "page" not in v["All columns"]
    assert T not in up.load(ASHA)["views"]                                        # another user sees none of them
    assert T not in up.load(RAVI)["mine"] and up.load(RAVI)["shared_views"] == {}  # a named view is not "your view"


def test_named_view_delete_and_last_one_removes_the_row():
    up.save_view(RAVI, T, "A", {"hidden": ["X"]})
    up.save_view(RAVI, T, "B", {"hidden": ["Y"]})
    assert up.delete_view(RAVI, T, "A") is True
    assert up.delete_view(RAVI, T, "A") is False                                  # already gone
    assert list(up.load(RAVI)["views"][T]) == ["B"]
    assert up.delete_view(RAVI, T, "B") is True
    assert T not in up.load(RAVI)["views"]
    with up.engine().connect() as c:
        assert c.execute(up.select(up.PREFS).where(up.PREFS.c.SCOPE == up.VIEWS)).first() is None


def test_published_views_admin_only_and_seen_by_everyone():
    with pytest.raises(PermissionError):
        up.save_view(RAVI, T, "Team", {"hidden": ["HUB"]}, shared=True)
    up.save_view(ADMIN, T, "Team", {"hidden": ["HUB"]}, shared=True, label="ST one-liner", page="/reports/alc-report")
    assert up.load(RAVI)["shared_views"][T]["Team"]["label"] == "ST one-liner"
    assert up.load(RAVI)["shared_views"][T]["Team"]["page"] == "/reports/alc-report"
    for u in (RAVI, ASHA, ADMIN):
        assert up.load(u)["shared_views"][T]["Team"]["prefs"] == {"hidden": ["HUB"]}
        assert up.load(u)["shared_views"][T]["Team"]["by"] == "santosh"
    with pytest.raises(PermissionError):
        up.delete_view(ASHA, T, "Team", shared=True)
    assert up.delete_view(ADMIN, T, "Team", shared=True) is True
    assert T not in up.load(RAVI)["shared_views"]
    # a published view never touches the default or anyone's own view
    assert up.list_defaults() == [] and up.load(ADMIN)["mine"] == {}


def test_named_view_limits():
    with pytest.raises(ValueError):
        up.save_view(RAVI, T, "   ", {"a": 1})
    with pytest.raises(ValueError):
        up.save_view(RAVI, T, "x" * (up.MAX_VIEW_NAME + 1), {"a": 1})
    with pytest.raises(ValueError):
        up.save_view(RAVI, T, "big", {"x": "y" * (up.MAX_JSON + 1)})
    for i in range(up.MAX_VIEWS):
        up.save_view(RAVI, T, f"v{i}", {"i": i})
    with pytest.raises(ValueError):
        up.save_view(RAVI, T, "one too many", {"i": -1})
    up.save_view(RAVI, T, "v0", {"i": 100})                                       # replacing an existing name is fine
    assert up.load(RAVI)["views"][T]["v0"]["prefs"] == {"i": 100}


def test_older_reader_ignores_named_view_rows():
    # what an older build's load() selects: only DEFAULT and the user's USER rows
    up.save_view(RAVI, T, "A", {"hidden": ["X"]})
    up.save_view(ADMIN, T, "Team", {"hidden": ["HUB"]}, shared=True)
    with up.engine().connect() as c:
        old = c.execute(up.select(up.PREFS).where(
            (up.PREFS.c.SCOPE == "DEFAULT") | up.and_(up.PREFS.c.SCOPE == "USER", up.PREFS.c.USER_ID == 2))).all()
    assert old == []


# ── header names + the column directory (user, 2026-11-30: admin-only rename, central directory) ──────
COLS_T = "msaAllocReview.table.national"


def test_tables_report_their_columns_into_the_directory():
    cols = [{"key": "MAJ_CAT", "label": "MAJ_CAT"}, {"key": "REQ_REM", "label": "MJ_REQ_REM"}, {"key": "", "label": "x"}]
    assert up.report_columns(COLS_T, cols, "msa_vs_alloc_national", "/reports/msa-alloc") == 2   # the blank key is skipped
    assert up.report_columns(COLS_T, cols, "msa_vs_alloc_national", "/reports/msa-alloc") == 0   # nothing new, seen today
    up.report_columns(COLS_T, [{"key": "REQ_REM", "label": "MJ REQ LEFT"}, {"key": "V01", "label": "V01"}])  # page relabelled + a new column
    rows = {r["col_key"]: r for r in up.list_columns()}
    assert set(rows) == {"MAJ_CAT", "REQ_REM", "V01"}
    assert rows["REQ_REM"]["default_label"] == "MJ REQ LEFT" and rows["REQ_REM"]["page"] == "/reports/msa-alloc"
    assert rows["MAJ_CAT"]["table_label"] == "msa_vs_alloc_national" and rows["MAJ_CAT"]["last_seen"] is not None
    assert all(r["shown_name"] is None for r in rows.values())
    with pytest.raises(ValueError):
        up.report_columns("", cols)


def test_only_admins_rename_and_every_user_sees_the_name():
    up.report_columns(COLS_T, [{"key": "REQ_REM", "label": "MJ_REQ_REM"}])
    with pytest.raises(PermissionError):
        up.set_col_names(RAVI, [{"table_id": COLS_T, "col_key": "REQ_REM", "name": "Need left"}])
    assert up.set_col_names(ADMIN, [{"table_id": COLS_T, "col_key": "REQ_REM", "name": "  Need   left "}]) == 1
    for u in (RAVI, ASHA, ADMIN):
        assert up.load(u)["col_names"] == {COLS_T: {"REQ_REM": "Need left"}}
    r = next(x for x in up.list_columns() if x["col_key"] == "REQ_REM")
    assert r["shown_name"] == "Need left" and r["updated_by"] == "santosh" and r["updated_at"] is not None
    # a later report (default header changed) keeps the shown name
    up.report_columns(COLS_T, [{"key": "REQ_REM", "label": "MJ REQ"}])
    assert up.col_names() == {COLS_T: {"REQ_REM": "Need left"}}
    # empty name = back to the default
    up.set_col_names(ADMIN, [{"table_id": COLS_T, "col_key": "REQ_REM", "name": ""}])
    assert up.col_names() == {} and up.load(RAVI)["col_names"] == {}


def test_rename_a_column_not_in_the_directory_yet_and_in_bulk():
    items = [{"table_id": COLS_T, "col_key": "PROC_GRT", "name": "GRT ready", "default_label": "PROC_GRT",
              "table_label": "national", "page": "/reports/msa-alloc"},
             {"table_id": "other.table.x", "col_key": "PROC_GRT", "name": "GRT ready"}]
    assert up.set_col_names(ADMIN, items) == 2
    rows = {(r["table_id"], r["col_key"]): r for r in up.list_columns()}
    assert rows[(COLS_T, "PROC_GRT")]["default_label"] == "PROC_GRT" and rows[(COLS_T, "PROC_GRT")]["page"] == "/reports/msa-alloc"
    assert up.col_names() == {COLS_T: {"PROC_GRT": "GRT ready"}, "other.table.x": {"PROC_GRT": "GRT ready"}}


def test_header_name_limits():
    with pytest.raises(ValueError):
        up.set_col_names(ADMIN, [{"table_id": COLS_T, "col_key": "A", "name": "x" * (up.MAX_NAME + 1)}])
    with pytest.raises(ValueError):
        up.set_col_names(ADMIN, [{"table_id": COLS_T, "col_key": "", "name": "x"}])
    with pytest.raises(ValueError):
        up.report_columns(COLS_T, [{"key": f"k{i}", "label": "x"} for i in range(up.MAX_COLS + 1)])
    assert up.set_col_names(ADMIN, []) == 0
