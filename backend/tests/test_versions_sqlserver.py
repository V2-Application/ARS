"""
Versions on a REAL SQL Server (services/version_service.py, 2026-12-16): the first start, the same code again, new code,
older code, two servers at once, corrections.

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch instance (never prod), connected to tempdb (see
test_job_queue_sqlserver.py). The three tables are global temp tables (##...), gone at the end.
"""
import os
import threading
from datetime import datetime

import pytest
from sqlalchemy import create_engine, text

from app.services import version_service as vs

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

NAMES = {"VERSION": "##t_ver", "FEATURE": "##t_verfeat", "LOG": "##t_verlog"}
HISTORY = ["c1", "c2", "c3", "c4"]          # the main line, oldest first


def note(i, **k):
    return {"id": f"note-{i}", "date": "2026-12-16", "type": "New", "module": "Reports", "title": f"Feature {i}", "what": "W",
            "example": "E", "where": "X", "file": "f.json", **k}


@pytest.fixture()
def prod(monkeypatch):
    e = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), pool_size=12)
    ddl = vs.DDL
    for var in sorted(NAMES, key=lambda v: -len(getattr(vs, v))):           # the longest name first: one starts with the other
        real, tmp = getattr(vs, var), NAMES[var]
        ddl = ddl.replace(f"dbo.{real}", f"dbo.{tmp}").replace(f"_{real}", f"_{tmp[2:]}")
        monkeypatch.setattr(vs, var, tmp)
    monkeypatch.setattr(vs, "DDL", ddl)

    def drop():
        with e.begin() as c:
            assert c.execute(text("SELECT DB_NAME()")).scalar() == "tempdb"
            for t in NAMES.values():
                c.execute(text(f"DROP TABLE IF EXISTS {t}"))
    drop()
    code = {"commit": "c1", "notes": [note(1), note(2, type="Fixed")], "missing": [], "git": True, "changed": []}
    at = lambda c: HISTORY.index(c) if c in HISTORY else -1             # noqa: E731
    monkeypatch.setattr(vs, "get_data_engine", lambda: e)
    monkeypatch.setattr(vs, "check_db_connection", lambda: True)
    monkeypatch.setattr(vs, "_has_tables", False)
    monkeypatch.setattr(vs, "_running", {"at": 0.0, "value": None})
    monkeypatch.setattr(vs.code, "load_notes", lambda: (code["notes"], set(), []))
    monkeypatch.setattr(vs.code, "state", lambda notes=None: {
        "commit": code["commit"], "commit_at": datetime(2026, 12, 16, 9, 0), "git": code["git"], "branch": "main",
        "changed_files": code["changed"]})
    monkeypatch.setattr(vs.code, "is_ancestor", lambda a, b: 0 <= at(a) <= at(b))
    monkeypatch.setattr(vs.code, "merges", lambda since, until, covers: code["missing"])
    code["engine"] = e
    yield code
    drop()
    e.dispose()


def numbers():
    return [v["version"] for v in vs.versions()["versions"]]


def test_reading_makes_no_table(prod):
    assert vs.versions() == {"versions": [], "log": [], "running": None}
    assert vs.running(fresh=True) is None and vs.detail(1, True) is None and len(vs.waiting()) == 2
    with prod["engine"].connect() as c:
        assert c.execute(text("SELECT OBJECT_ID('dbo.##t_ver')")).scalar() is None


def test_first_start_then_the_same_code(prod):
    assert vs.record() == {"kind": "NEW", "version": "5.1", "features": 2, "warnings": ["Tables"]}
    assert vs.record() == {"kind": "SAME", "version": "5.1"}
    r = vs.running(fresh=True)
    assert (r["version"], r["kind"], r["features"]) == ("5.1", "NEW", 2)
    assert vs.versions()["versions"][0]["counts"] == {"New": 1, "Fixed": 1} and vs.waiting() == []


def test_new_code_brings_only_the_new_notes(prod):
    vs.record()
    prod.update(commit="c2", notes=prod["notes"] + [note(3)], missing=[
        {"commit": "abc1234", "at": None, "branch": "feature/forgotten", "title": "forgotten thing"}], changed=["backend/main.py"])
    got = vs.record()
    assert (got["version"], got["features"]) == ("5.2", 1)
    vid = vs.versions()["versions"][0]["id"]
    d = vs.detail(vid, admin=True)
    assert [f["title"] for f in d["features"]] == ["Feature 3"]
    checks = {k["key"]: k for k in d["checks"]}
    assert checks["notes"]["items"] == ["forgotten thing (feature/forgotten · abc1234)"] and checks["notes"]["state"] == "warn"
    assert checks["files"]["items"] == ["backend/main.py"] and checks["database"]["state"] == "ok"
    user = vs.detail(vid, admin=False)
    assert user["checks"] is None and "after" not in user["features"][0]


def test_new_code_without_notes_is_a_version_too(prod):
    vs.record()
    prod["commit"] = "c2"
    assert (vs.record()["version"], numbers()) == ("5.2", ["5.2", "5.1"])


def test_older_code_and_forward_again_make_no_version(prod):
    vs.record()
    prod["commit"] = "c3"
    vs.record()
    prod["commit"] = "c1"
    assert vs.record() == {"kind": "BACK", "version": "5.1"}
    assert vs.running(fresh=True)["version"] == "5.1"
    prod["commit"] = "c2"                       # between two versions: 5.1's code and a little more
    assert vs.record() == {"kind": "BACK", "version": "5.1"}
    prod["commit"] = "c3"
    assert vs.record() == {"kind": "FORWARD", "version": "5.2"}
    prod["commit"] = "c4"
    assert vs.record()["version"] == "5.3"
    assert [x["kind"] for x in vs.versions()["log"]] == ["FORWARD", "BACK", "BACK"]


def test_two_starts_at_once_make_one_version(prod, monkeypatch):
    out = []

    class NoLock:                               # two servers do not share this process's lock
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(vs, "_run_lock", NoLock())
    ts = [threading.Thread(target=lambda: out.append(vs.record())) for _ in range(6)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    assert sorted(x["kind"] for x in out) == ["NEW"] + ["SAME"] * 5 and numbers() == ["5.1"]


def test_a_failed_start_leaves_nothing(prod, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("no")
    monkeypatch.setattr(vs, "_insert_feature", boom)
    with pytest.raises(RuntimeError):
        vs.record()
    assert vs.versions()["versions"] == []


def test_corrections(prod):
    vs.record()
    vid = vs.versions()["versions"][0]["id"]
    f = vs.detail(vid, True)["features"][0]
    vs.update_feature(f["id"], {**f, "title": "Better words"}, "admin1")
    vs.add_feature(vid, {"type": "Better", "module": "Reports", "title": "By hand", "what": "W"}, "admin1")
    titles = {x["title"]: x for x in vs.detail(vid, True)["features"]}
    assert titles["Better words"]["changed_by"] == "admin1" and "By hand" in titles
    vs.hide_feature(titles["Better words"]["id"], "admin1")
    assert "Better words" not in {x["title"] for x in vs.detail(vid, True)["features"]}
    prod["commit"] = "c2"
    assert vs.record()["features"] == 0         # a hidden note does not come back
    for wrong in ({"type": "X"}, {"title": " "}):
        with pytest.raises(ValueError):
            vs.add_feature(vid, {"type": "New", "module": "M", "title": "T", "what": "W", **wrong}, "a")
    with pytest.raises(LookupError):
        vs.hide_feature(999999, "a")
    with pytest.raises(LookupError):
        vs.add_feature(999999, {"type": "New", "module": "M", "title": "T", "what": "W"}, "a")
