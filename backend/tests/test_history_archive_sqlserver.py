"""
History & Archive on a REAL SQL Server, as far as temp tables allow:

- the four control tables (policy, change log, session register, run log)
  are created and the default rows seeded (all off);
- prepare keeps the newest X runs of the GROUP (one list for the approve
  tables), copies them with the table's CHECK / DEFAULT constraints into a
  clustered page-compressed table, registers every run;
- the move: runs past X → archive, runs past X that are already older than
  Y days (or Y = 0) → deleted, archive runs past Y days → deleted, the
  archive reorganised; the register and the run log follow;
- a date-keyed archive (PURGE_ONLY) loses rows older than Y days, never a
  DATE that is not a date or in the future;
- revert is refused when ANY switched approve table holds the run only in
  its archive (tables keep different X);
- approve / revert keep the register in step.

Not covered here: sp_rename and the <table>_ALL view (temp tables can't be
renamed or put in a view) — switch / undo / drop-old are run first on the
smallest table (ARS_ALLOC_RDC_SPLIT_HISTORY) on prod, with `status` before and after.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev
instance (never prod), DATABASE=tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
"""
from __future__ import annotations

import os
import urllib.parse
from datetime import date, timedelta

import pytest

from app.services import history_archive as ha
from app.services import history_policy as hp

DSN = os.getenv("ARS_TEST_MSSQL")
pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

X = "##ars_hist"
X2 = "##ars_hist2"
STK = "##ars_stock_arch"
CTRL = {"POLICY": "##ars_hp_policy", "POLICY_LOG": "##ars_hp_log",
        "REGISTER": "##ars_hp_reg", "RUN_LOG": "##ars_hp_run"}
TEMP = [X, X + "_NEW", X + "_OLD", X + "_ARCHIVE", X2, X2 + "_OLD", X2 + "_ARCHIVE", STK, *CTRL.values()]
DAYS = {"S1": 40, "S2": 20, "S3": 10, "S4": 5, "S5": 2}


def _drop_all(c):
    from sqlalchemy import text
    for t in TEMP:
        c.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE [{t}]"))
    c.commit()


def _make_hist(c, name, sessions):
    from sqlalchemy import text
    c.execute(text(f"""CREATE TABLE [{name}] (WERKS NVARCHAR(10), MAJ_CAT NVARCHAR(50), QTY INT,
                       NOTE NVARCHAR(MAX), ALLOC_TYPE NVARCHAR(10) DEFAULT (''),
                       SESSION_ID NVARCHAR(50) NOT NULL, PARKED_AT DATETIME NOT NULL,
                       PARK_STATUS NVARCHAR(20) NOT NULL, APPROVED_AT DATETIME NOT NULL,
                       APPROVED_BY NVARCHAR(200) NOT NULL,
                       CONSTRAINT CK_{name.lstrip('#')}_t CHECK (ALLOC_TYPE IN ('FRESH','GRT','')))"""))
    for sid in sessions:
        c.execute(text(f"""
            INSERT INTO [{name}] (WERKS, MAJ_CAT, QTY, NOTE, ALLOC_TYPE, SESSION_ID, PARKED_AT, PARK_STATUS,
                                  APPROVED_AT, APPROVED_BY)
            SELECT CONCAT('HB', n % 7), CONCAT('MC', n % 5), n, NULL, 'FRESH', :sid,
                   DATEADD(day, -:d, GETDATE()), 'PARKED', DATEADD(day, -:d, GETDATE()), 'tester'
            FROM (SELECT TOP 300 ROW_NUMBER() OVER (ORDER BY (SELECT 1)) AS n FROM sys.all_objects) x
        """), {"sid": sid, "d": DAYS[sid]})


def _switched(c, name):
    """A switched table as the switch leaves it: X_OLD beside it, columnstore archive."""
    from sqlalchemy import text
    c.execute(text(f"SELECT TOP 0 * INTO [{name}_OLD] FROM [{name}]"))
    c.execute(text(f"SELECT TOP 0 * INTO [{name}_ARCHIVE] FROM [{name}]"))
    c.execute(text(f"CREATE CLUSTERED COLUMNSTORE INDEX CCI_{name.lstrip('#')} ON [{name}_ARCHIVE]"))
    c.commit()


@pytest.fixture
def eng(monkeypatch):
    from sqlalchemy import create_engine
    for k, v in CTRL.items():
        monkeypatch.setattr(hp, k, v)
    monkeypatch.setattr(hp, "_ready", False)
    monkeypatch.setattr(ha, "ARCHIVE_BATCH_ROWS", 120)
    monkeypatch.setattr(ha, "PURGE_BATCH_ROWS", 100)
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN), pool_size=4)
    holder = e.connect()               # keeps the ## tables alive for the whole test
    _drop_all(holder)
    _make_hist(holder, X, ["S1", "S2", "S3", "S4", "S5"])
    holder.commit()
    hp.ensure_tables(holder)
    hp.add_policy(holder, {"TABLE_NAME": X, "MODE": "SPLIT", "TABLE_GROUP": hp.APPROVE_GROUP,
                           "HOT_KEEP_SESSIONS": 2, "ARCHIVE_KEEP_DAYS": 15, "SORT_ORDER": 2}, "tester")
    import app.database.session as dbs
    monkeypatch.setattr(dbs, "get_data_engine", lambda: e)
    yield e
    _drop_all(holder)
    holder.close()
    e.dispose()


def _keys(c, table):
    from sqlalchemy import text
    return sorted(r[0] for r in c.execute(text(f"SELECT DISTINCT SESSION_ID FROM [{table}]")))


def _where(c, table):
    from sqlalchemy import text
    return {r[0]: r[1] for r in c.execute(text(
        f"SELECT SESSION_KEY, LOCATION FROM [{CTRL['REGISTER']}] WHERE TABLE_NAME = :t"), {"t": table})}


def test_control_tables_and_default_rows(eng):
    with eng.connect() as c:
        pols = {p["TABLE_NAME"]: p for p in hp.policies(c)}
        assert {"ARS_LISTING_WORKING_HISTORY", "ARS_ALLOC_HISTORY", "ET_STORE_STOCK_ARCHIVE_DATA", X} <= set(pols)
        assert not any(p["IS_ON"] for p in pols.values())                 # everything starts off
        lwh = pols["ARS_LISTING_WORKING_HISTORY"]
        assert (lwh["HOT_KEEP_SESSIONS"], lwh["ARCHIVE_KEEP_DAYS"], lwh["MODE"]) == (3, 30, "SPLIT")
        assert lwh["ARCHIVE_TABLE"] == "ARS_LISTING_WORKING_HISTORY_ARCHIVE"
        stk = pols["ET_STORE_STOCK_ARCHIVE_DATA"]
        assert (stk["MODE"], stk["KEY_COL"], stk["ARCHIVE_KEEP_DAYS"], stk["HOT_KEEP_SESSIONS"]) == ("PURGE_ONLY", "DATE", 10, None)
        hp.ensure_tables(c)                                                # idempotent
        assert len(hp.policies(c)) == len(pols)


def test_policy_edit_validation_and_change_log(eng):
    with eng.connect() as c:
        res = hp.update_policy(c, X, {"HOT_KEEP_SESSIONS": "3", "ARCHIVE_KEEP_DAYS": ""}, "alice")
        assert res["changed"] == {"HOT_KEEP_SESSIONS": 3, "ARCHIVE_KEEP_DAYS": None}
        log = hp.policy_log(c, X)
        assert {(r["FIELD_NAME"], r["OLD_VALUE"], r["NEW_VALUE"], r["CHANGED_BY"]) for r in log} >= {
            ("HOT_KEEP_SESSIONS", "2", "3", "alice"), ("ARCHIVE_KEEP_DAYS", "15", None, "alice")}
        for bad in ({"HOT_KEEP_SESSIONS": 0}, {"HOT_KEEP_SESSIONS": "2.5"}, {"ARCHIVE_KEEP_DAYS": -1},
                    {"MODE": "PURGE_ONLY"}):
            with pytest.raises(ValueError):
                hp.update_policy(c, X, bad, "alice")
        assert hp.update_policy(c, X, {"HOT_KEEP_SESSIONS": 3}, "alice")["changed"] == {}
        with pytest.raises(ValueError):                                   # already managed
            hp.add_policy(c, {"TABLE_NAME": X}, "alice")
        with pytest.raises(ValueError):                                   # derived name
            hp.add_policy(c, {"TABLE_NAME": X + "_ARCHIVE"}, "alice")
        with pytest.raises(ValueError):                                   # no such column
            hp.add_policy(c, {"TABLE_NAME": X2, "KEY_COL": "NOPE"}, "alice")


def test_prepare_keeps_the_newest_x_runs(eng):
    from sqlalchemy import text
    with eng.connect() as c:
        plan = ha.prepare_plan(c, X)
        assert plan["ok"], plan["problems"]
        assert plan["kept"] == ["S5", "S4"] and plan["runs_in_table"] == 5
        assert plan["old_drop_after"] == (date.today() - timedelta(days=10) + timedelta(days=16)).isoformat()
        assert any("CHECK" in s for s in plan["sql"]) and any("DEFAULT" in s for s in plan["sql"])
    res = ha.prepare(eng, X)
    assert res["rows"] == 600
    with eng.connect() as c:
        assert _keys(c, X + "_NEW") == ["S4", "S5"]
        idx = {r[0]: r[1] for r in c.execute(text(
            f"SELECT name, type_desc FROM tempdb.sys.indexes WHERE object_id = OBJECT_ID('tempdb..{X}_NEW')"))}
        assert idx["IX_ars_hist_session"] == "CLUSTERED" and idx["IX_ars_hist_approved_at"] == "NONCLUSTERED"
        comp = c.execute(text(f"""SELECT DISTINCT data_compression_desc FROM tempdb.sys.partitions
                                 WHERE object_id = OBJECT_ID('tempdb..{X}_NEW')""")).fetchall()
        assert [r[0] for r in comp] == ["PAGE"]
        with pytest.raises(Exception):                                     # the CHECK came along
            c.execute(text(f"INSERT INTO [{X}_NEW] (ALLOC_TYPE, SESSION_ID, PARKED_AT, PARK_STATUS, "
                           f"APPROVED_AT, APPROVED_BY) VALUES ('BAD', 'S', GETDATE(), 'P', GETDATE(), 'x')"))
        c.rollback()
        assert _where(c, X) == {s: "HOT" for s in DAYS}                    # every run registered
        assert ha.prepare_plan(c, X)["ok"] is False                        # _NEW exists now


def test_move_keeps_x_archives_and_deletes_past_y(eng):
    from sqlalchemy import text
    with eng.connect() as c:
        _switched(c, X)
        hp.update_policy(c, X, {"IS_ON": True}, "alice")
    dry = ha.move_to_archive(eng, dry_run=True, tables=[X])
    t = dry["tables"][X]
    assert t["keep_runs"] == ["S5", "S4"]
    assert [s["key"] for s in t["to_archive"]] == ["S3"]                   # 10 days: within Y = 15
    assert [s["key"] for s in t["to_delete"]] == ["S1", "S2"]              # past X and already past Y
    with eng.connect() as c:
        assert _keys(c, X) == ["S1", "S2", "S3", "S4", "S5"]               # preview changed nothing
    res = ha.move_to_archive(eng, tables=[X], run_type="RUN_NOW", user="alice")
    info = res["tables"][X]
    assert (info["status"], info["moved_rows"], info["sessions_moved"], info["purged_rows"]) == ("DONE", 300, 1, 600)
    with eng.connect() as c:
        assert _keys(c, X) == ["S4", "S5"] and _keys(c, X + "_ARCHIVE") == ["S3"]
        assert _where(c, X) == {"S1": "PURGED", "S2": "PURGED", "S3": "ARCHIVE", "S4": "HOT", "S5": "HOT"}
        # S3 ages past Y days: the next move deletes it from the archive and reorganises
        c.execute(text(f"UPDATE [{X}_ARCHIVE] SET APPROVED_AT = DATEADD(day, -30, GETDATE())"))
        c.commit()
    again = ha.move_to_archive(eng, tables=[X], run_type="RUN_NOW", user="alice")["tables"][X]
    assert (again["moved_rows"], again["purged_rows"], again["sessions_purged"]) == (0, 300, 1)
    with eng.connect() as c:
        assert _keys(c, X + "_ARCHIVE") == [] and _where(c, X)["S3"] == "PURGED"
        log = hp.run_log(c, X)
        assert [(r["RUN_TYPE"], r["STATUS"]) for r in log] == [("RUN_NOW", "DONE"), ("RUN_NOW", "DONE"), ("PREVIEW", "DONE")]
        assert log[1]["ROWS_MOVED"] == 300 and log[1]["ROWS_PURGED"] == 600


def test_move_skips_off_and_unswitched_tables(eng):
    res = ha.move_to_archive(eng, tables=[X], run_type="RUN_NOW")
    assert res["tables"][X]["skip"] == "turned off"
    with eng.connect() as c:
        hp.update_policy(c, X, {"IS_ON": True}, "alice")
    res = ha.move_to_archive(eng, tables=[X], run_type="RUN_NOW")
    assert res["tables"][X]["skip"].startswith("not switched")
    with eng.connect() as c:
        assert _keys(c, X) == sorted(DAYS)
        assert [r["STATUS"] for r in hp.run_log(c, X)] == ["SKIPPED", "SKIPPED"]


def test_y_zero_deletes_runs_past_x(eng):
    with eng.connect() as c:
        _switched(c, X)
        hp.update_policy(c, X, {"IS_ON": True, "HOT_KEEP_SESSIONS": 1, "ARCHIVE_KEEP_DAYS": 0}, "alice")
    info = ha.move_to_archive(eng, tables=[X], run_type="RUN_NOW")["tables"][X]
    assert (info["moved_rows"], info["purged_rows"], info["sessions_purged"]) == (0, 1200, 4)
    with eng.connect() as c:
        assert _keys(c, X) == ["S5"] and _keys(c, X + "_ARCHIVE") == []


def test_group_keeps_one_run_list_and_revert_checks_every_table(eng):
    with eng.connect() as c:
        # second approve table: X = 4, holds only S3 and S5 (no rows for S1, S2, S4)
        _make_hist(c, X2, ["S3", "S5"])
        c.commit()
        hp.add_policy(c, {"TABLE_NAME": X2, "TABLE_GROUP": hp.APPROVE_GROUP, "HOT_KEEP_SESSIONS": 4,
                          "ARCHIVE_KEEP_DAYS": 90, "SORT_ORDER": 1}, "tester")
        _switched(c, X)
        _switched(c, X2)
        hp.update_policy(c, X, {"IS_ON": True}, "alice")
        hp.update_policy(c, X2, {"IS_ON": True}, "alice")
        hp.upsert_sessions(c, X, hp.table_sessions(c, hp.policy(c, X)), "HOT")
        c.commit()
        # one list for the group: the newest 4 runs are S5, S4, S3, S2 although X2 lacks S4 and S2
        assert hp.keep_list(c, hp.policy(c, X2)) == ["S5", "S4", "S3", "S2"]
    ha.move_to_archive(eng, run_type="RUN_NOW")
    with eng.connect() as c:
        assert _keys(c, X2) == ["S3", "S5"]                                # both among the newest 4
        assert _keys(c, X) == ["S4", "S5"] and _keys(c, X + "_ARCHIVE") == ["S3"]
        # S3 is hot in X2 (checked first: SORT_ORDER 1) but only archived in X → revert refused
        assert ha.session_archived(c, "S3") is True
        assert ha.session_archived(c, "S5") is False
        assert ha.revert_window(c) == 2
        msg = ha.revert_blocked_message(c, "S3")
        assert "S3" in msg and "last 2 approved run" in msg


def test_approve_and_revert_keep_the_register(eng):
    with eng.connect() as c:
        _make_hist(c, X2, ["S5"])
        c.commit()
        hp.add_policy(c, {"TABLE_NAME": X2, "TABLE_GROUP": hp.APPROVE_GROUP, "HOT_KEEP_SESSIONS": 4,
                          "ARCHIVE_KEEP_DAYS": 90}, "tester")
    hp.register_approved("S4")                                             # X has S4, X2 has none
    with eng.connect() as c:
        from sqlalchemy import text
        rows = {r[0]: (r[1], r[2]) for r in c.execute(text(
            f"SELECT TABLE_NAME, LOCATION, ROW_COUNT FROM [{CTRL['REGISTER']}] WHERE SESSION_KEY = 'S4'"))}
        assert rows == {X: ("HOT", 300), X2: ("HOT", 0)}                   # the run counts in X2's list too
        hp.mark_reverted(c, "S4")
        c.commit()
        assert {r[0] for r in c.execute(text(
            f"SELECT LOCATION FROM [{CTRL['REGISTER']}] WHERE SESSION_KEY = 'S4'"))} == {"REVERTED"}
        assert "S4" not in hp.keep_list(c, hp.policy(c, X), 10)            # reverted runs leave the list


def test_purge_only_table(eng):
    from sqlalchemy import text
    today = date.today()
    with eng.connect() as c:
        c.execute(text(f"CREATE TABLE [{STK}] (DATE NVARCHAR(10), ST_CD NVARCHAR(10), QTY INT)"))
        for d, n in ((today - timedelta(days=20), 250), (today - timedelta(days=5), 30)):
            c.execute(text(f"""INSERT INTO [{STK}] (DATE, ST_CD, QTY)
                               SELECT :d, CONCAT('S', n), n FROM (SELECT TOP (:n) ROW_NUMBER() OVER (ORDER BY (SELECT 1)) n
                               FROM sys.all_objects) x"""), {"d": d.isoformat(), "n": n})
        c.execute(text(f"INSERT INTO [{STK}] VALUES ('bad', 'S1', 1), ('2099-01-01', 'S1', 1)"))
        c.commit()
        hp.add_policy(c, {"TABLE_NAME": STK, "MODE": "PURGE_ONLY", "KEY_COL": "DATE",
                          "ARCHIVE_KEEP_DAYS": 10}, "tester")
        hp.update_policy(c, STK, {"IS_ON": True}, "alice")
    dry = ha.move_to_archive(eng, dry_run=True, tables=[STK])["tables"][STK]
    assert dry["purge_rows"] == 250 and dry["cutoff"] == (today - timedelta(days=10)).isoformat()
    info = ha.move_to_archive(eng, tables=[STK], run_type="RUN_NOW")["tables"][STK]
    assert (info["status"], info["purged_rows"]) == ("DONE", 250)
    with eng.connect() as c:
        left = {r[0]: r[1] for r in c.execute(text(f"SELECT DATE, COUNT(*) FROM [{STK}] GROUP BY DATE"))}
        assert left == {(today - timedelta(days=5)).isoformat(): 30, "bad": 1, "2099-01-01": 1}


def test_one_mover_at_a_time(eng):
    from sqlalchemy import text
    with eng.connect() as other:
        other.execute(text("EXEC sp_getapplock @Resource = 'ars_hist_archive', @LockMode = 'Exclusive', "
                           "@LockOwner = 'Session'"))
        res = ha.move_to_archive(eng, tables=[X], run_type="RUN_NOW")
        assert "already running" in res["error"] and res["tables"] == {}
        other.execute(text("EXEC sp_releaseapplock @Resource = 'ars_hist_archive', @LockOwner = 'Session'"))
