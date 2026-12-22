"""
The job queue between the two ARS processes on a REAL SQL Server (services/job_queue.py, job_worker.py; 2026-12-15).

Opt-in: ARS_TEST_MSSQL = ODBC connection string of a scratch/dev instance (never prod), connected to tempdb, e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_job_queue_sqlserver.py -v

The tables are global temp tables (##...), gone at the end.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime

import pytest
from sqlalchemy import create_engine, text

from app.core import process_role
from app.core.ist_time import now_ist
from app.services import get_data_sync_service as svc
from app.services import job_queue as jq
from app.services import job_worker as jw

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")

REAL_HAS_TABLES = jq.has_tables
Q, S, JOB, RUN = "##t_jobq", "##t_jobsrv", "##t_gdjob", "##t_gdrun"


@pytest.fixture()
def eng(monkeypatch):
    e = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(DSN), pool_size=12)
    keep = pyodbc.connect(DSN, autocommit=True)                 # the tables live as long as this session
    for t in (Q, S, JOB, RUN):
        keep.execute(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}")
    ddl = jq.DDL
    for real, tmp in ((jq.QUEUE, Q), (jq.SERVER, S)):
        ddl = ddl.replace(f"dbo.{real}", tmp).replace(f"OBJECT_ID('{tmp}')", f"OBJECT_ID('tempdb..{tmp}')").replace(real, tmp[2:])
    keep.execute(ddl)
    keep.execute(f"""CREATE TABLE {JOB} (JOB_ID INT, JOB_NAME NVARCHAR(200), SOURCE_TYPE NVARCHAR(20), SOURCE_OBJECT NVARCHAR(300),
        TARGET_TABLE NVARCHAR(128), LOAD_MODE NVARCHAR(20), LOCK_RUN_ID BIGINT, LOCK_HEARTBEAT DATETIME2(0),
        LAST_RUN_ID BIGINT, LAST_RUN_AT DATETIME2(0), LAST_STATUS NVARCHAR(20), LAST_ROWS BIGINT, LAST_MESSAGE NVARCHAR(1000))""")
    keep.execute(f"""CREATE TABLE {RUN} (RUN_ID BIGINT IDENTITY(100,1), JOB_ID INT, JOB_NAME NVARCHAR(200), SOURCE_TYPE NVARCHAR(20),
        SOURCE_OBJECT NVARCHAR(300), TARGET_TABLE NVARCHAR(128), LOAD_MODE NVARCHAR(20), RUN_TYPE NVARCHAR(10),
        TRIGGERED_BY NVARCHAR(128), ATTEMPT INT, FULL_RELOAD BIT, STATUS NVARCHAR(20), STEP NVARCHAR(200),
        STARTED_AT DATETIME2(0), HEARTBEAT_AT DATETIME2(0), COMPLETED_AT DATETIME2(0), MESSAGE NVARCHAR(4000),
        STOP_REQUESTED_AT DATETIME2(0), STOP_REQUESTED_BY NVARCHAR(128))""")
    keep.execute(f"INSERT INTO {JOB} (JOB_ID, JOB_NAME, TARGET_TABLE, LOAD_MODE) VALUES (38,'MSA_STOCK','ET_MSA','replace'), "
                 f"(41,'STORE_STOCK','ET_STORE_STOCK','append')")
    monkeypatch.setattr(jq, "get_data_engine", lambda: e)
    monkeypatch.setattr(jq, "QUEUE", Q)
    monkeypatch.setattr(jq, "SERVER", S)
    monkeypatch.setattr(jq, "has_tables", lambda: True)
    monkeypatch.setitem(jq._seen, "value", None)
    monkeypatch.setattr(process_role, "_role", "pages")
    monkeypatch.setattr(svc, "get_data_engine", lambda: e)
    monkeypatch.setattr(svc, "ensure_tables", lambda: None)
    monkeypatch.setattr(svc, "JOB_TABLE", JOB)
    monkeypatch.setattr(svc, "RUN_TABLE", RUN)
    mails = []
    monkeypatch.setattr(svc, "_mail", lambda fn, *a: mails.append((fn.__name__, a)))
    monkeypatch.setattr(svc, "get_job", lambda jid, raw=False: one(e, f"SELECT * FROM {JOB} WHERE JOB_ID={int(jid)}"))
    monkeypatch.setattr(svc, "get_run", lambda rid: one(e, f"SELECT * FROM {RUN} WHERE RUN_ID={int(rid)}"))
    e.mails = mails
    yield e
    e.dispose()
    keep.close()


def one(e, sql):
    with e.connect() as c:
        r = c.execute(text(sql)).mappings().fetchone()
    return dict(r) if r else None


def do(e, sql):
    with e.begin() as c:
        c.execute(text(sql))


def job(e, jid):
    return one(e, f"SELECT * FROM {Q} WHERE JOB_ID={jid}")


def test_a_job_goes_from_waiting_to_done_with_ist_times(eng):
    jid = jq.add("MAIL", {"event": {"REQ_ID": 4, "AT": datetime(2026, 12, 15, 9, 30)}}, 4, "CONT% REQ-4 SUBMITTED", "santosh")
    r = job(eng, jid)
    assert (r["STATUS"], r["ATTEMPTS"], r["REF_ID"], r["CREATED_BY"]) == ("QUEUED", 0, 4, "santosh")
    assert abs((now_ist().replace(tzinfo=None) - r["CREATED_AT"]).total_seconds()) < 120         # IST, not UTC
    p = jq.pick(["MAIL"], "1")
    assert p["JOB_ID"] == jid and p["ATTEMPTS"] == 1 and p["PAYLOAD"]["event"]["AT"] == datetime(2026, 12, 15, 9, 30)
    assert jq.pick(["MAIL"], "1") is None
    jq.finish(jid, "DONE", "", {"rows": 3})
    r = jq.wait(jid, 1)
    assert r["STATUS"] == "DONE" and jq.unpack(r["RESULT"]) == {"rows": 3} and r["ENDED_AT"]


def test_two_pickers_never_take_the_same_job(eng):
    n, got, lock = 60, [], threading.Lock()
    for i in range(n):
        jq.add("GD_RUN", {"run_id": i}, i, f"run {i}")

    def picker():
        while True:
            j = jq.pick(["GD_RUN"], "x")
            if not j:
                return
            with lock:
                got.append(j["REF_ID"])
    ts = [threading.Thread(target=picker) for _ in range(6)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert sorted(got) == list(range(n))


def test_another_server_s_jobs_are_left_alone(eng, monkeypatch):
    jid = jq.add("GD_RUN", {"run_id": 1}, 1, "prod")
    monkeypatch.setattr(process_role, "server_key", lambda: "HOPC575|d:\\dev")
    assert jq.pick(jq.KINDS, "dev") is None and jq.left_running() == [] and jq.list_jobs() == []
    assert jq.cancel("GD_RUN", 1, "u") is None and jq.server_state(0)["waiting"] == 0
    assert jq.waiting_refs("GD_RUN") == [1]            # but its waiting run is known to be alive everywhere
    assert job(eng, jid)["STATUS"] == "QUEUED"


def test_stop_waiting_and_running(eng):
    a, b = jq.add("REPORT_RUN", {}, 3, "r"), jq.add("REPORT_RUN", {}, 4, "r")
    assert jq.cancel("REPORT_RUN", 4, "santosh") == "waiting" and job(eng, b)["STATUS"] == "CANCELLED"
    jq.pick(["REPORT_RUN"], "1")
    assert jq.open_refs("REPORT_RUN") == ([3], [])
    assert jq.cancel("REPORT_RUN", 3, "santosh") == "running"
    stop, _ = jq.beat([a], 77, now_ist(), {"timed": True})
    assert stop == [a] and jq.cancel("REPORT_RUN", 9, "santosh") is None


def test_sign_of_life_and_what_the_pages_see(eng):
    assert jq.server_state(0)["alive"] is False                          # it never ran
    jq.save_pages_url("http://arsv3")                                    # no row yet: not lost, tried again later
    assert jq._url["saved"] is None
    jq.beat([], 77, now_ist(), {"timed": True, "get_data": {"running": True, "active_runs": [5]}})
    jq._url["at"] = -1e9
    jq.save_pages_url("http://arsv3")
    assert jq.beat([], 77, now_ist(), {"get_data": {"running": True}})[1] == "http://arsv3"
    s = jq.server_state(0)
    assert s["alive"] and s["pid"] == 77 and s["seen_seconds"] <= 5
    assert jq.timer_status("get_data", {"running": False, "x": 1}) == {"running": True, "x": 1}
    do(eng, f"UPDATE {S} SET HEARTBEAT_AT = DATEADD(SECOND, -90, SYSDATETIME())")
    assert jq.server_state(0)["alive"] is False
    jq.beat([], 78, now_ist(), {})
    jq.gone(78)
    assert jq.server_state(0)["alive"] is False
    jq._url.update(saved=None, at=0.0)


def _left(eng, jid_job=38, step="Loading", tries=1):
    """A load that was running when the jobs process stopped."""
    rid = svc.start_run(jid_job, "AUTO", "scheduler")
    q = jq.add("GD_RUN", {"run_id": rid}, rid, "MSA_STOCK", "scheduler")
    jq.pick(["GD_RUN"], "old")
    do(eng, f"UPDATE {Q} SET ATTEMPTS={tries} WHERE JOB_ID={q}; UPDATE {RUN} SET STEP='{step}' WHERE RUN_ID={rid}")
    return rid, q


def test_a_cut_off_load_starts_again_up_to_three_tries(eng):
    rid, q = _left(eng)
    runs = [rid]
    for n in (2, 3):
        assert jw.recover() == {"again": 1, "failed": 0, "closed": 0}
        r = job(eng, q)
        assert r["STATUS"] == "QUEUED" and r["REF_ID"] not in runs and f"try {n} of 3" in r["MESSAGE"]
        old, new = svc.get_run(runs[-1]), svc.get_run(r["REF_ID"])
        assert old["STATUS"] == "failed" and old["COMPLETED_AT"] and new["STATUS"] == "running"
        assert svc.get_job(38)["LOCK_RUN_ID"] == new["RUN_ID"]
        runs.append(new["RUN_ID"])
        p = jq.pick(["GD_RUN"], "new")
        assert p["ATTEMPTS"] == n and p["PAYLOAD"]["run_id"] == new["RUN_ID"]
    assert eng.mails == []                                                  # it goes on: nobody is told it failed
    assert jw.recover() == {"again": 0, "failed": 1, "closed": 0}
    assert job(eng, q)["STATUS"] == "FAILED" and "3 times" in svc.get_run(runs[-1])["MESSAGE"]
    assert svc.get_job(38)["LOCK_RUN_ID"] is None and svc.get_job(38)["LAST_STATUS"] == "failed"
    assert eng.mails == [("run_failed", (runs[-1], None))]


def test_rows_being_appended_are_never_added_twice(eng):
    rid, q = _left(eng, 41, "Appending rows")
    assert jw.recover()["failed"] == 1
    assert "add them twice" in job(eng, q)["MESSAGE"] and svc.get_run(rid)["STATUS"] == "failed"
    assert one(eng, f"SELECT COUNT(*) AS N FROM {RUN}")["N"] == 1


def test_a_load_asked_to_stop_is_not_started_again(eng):
    rid, q = _left(eng)
    do(eng, f"UPDATE {RUN} SET STOP_REQUESTED_AT=SYSDATETIME(), STOP_REQUESTED_BY='santosh'")
    jw.recover()
    assert svc.get_run(rid)["STATUS"] == "stopped" and job(eng, q)["STATUS"] == "CANCELLED"


def test_a_load_that_ended_just_before_is_done(eng):
    rid, q = _left(eng)
    do(eng, f"UPDATE {RUN} SET STATUS='success'")
    assert jw.recover() == {"again": 0, "failed": 0, "closed": 1} and job(eng, q)["STATUS"] == "DONE"


def test_a_waiting_load_is_not_stale_and_can_be_stopped(eng, monkeypatch):
    rid = svc.start_run(38, "MANUAL", "santosh")
    q = jq.add("GD_RUN", {"run_id": rid}, rid, "MSA_STOCK")
    # the jobs process was down for two hours
    do(eng, f"UPDATE {RUN} SET HEARTBEAT_AT=DATEADD(HOUR,-2,HEARTBEAT_AT); UPDATE {JOB} SET LOCK_HEARTBEAT=DATEADD(HOUR,-2,LOCK_HEARTBEAT)")
    assert svc.reconcile_stale() == 0 and svc.get_run(rid)["STATUS"] == "running"
    with pytest.raises(svc.AlreadyRunning):
        svc.start_run(38, "MANUAL", "other")
    svc.stop_run(rid, "santosh")
    r = svc.get_run(rid)
    assert r["STATUS"] == "stopped" and "before it started" in r["MESSAGE"] and job(eng, q)["STATUS"] == "CANCELLED"
    assert svc.get_job(38)["LOCK_RUN_ID"] is None and jq.pick(["GD_RUN"], "1") is None


def test_a_mail_cut_off_is_only_sent_again_by_a_person(eng, monkeypatch):
    from app.services.approvals import mail as amail
    noted, sent = [], []
    monkeypatch.setattr(amail, "lost_queued", lambda p, why: noted.append(p["event"]["REQ_ID"]))
    monkeypatch.setattr(amail, "send_queued", lambda p: sent.append(p["event"]["REQ_ID"]))
    q = jq.add("MAIL", {"via": "cont_plan", "event": {"REQ_ID": 8, "EVENT": "SUBMITTED"}}, 8, "CONT% REQ-8 SUBMITTED")
    jq.pick(["MAIL"], "old")
    assert jw.recover()["failed"] == 1 and noted == [8]
    assert job(eng, q)["STATUS"] == "FAILED" and jq.pick(["MAIL"], "new") is None and sent == []
    assert jq.server_state(0)["failed_mails"] == 1
    assert jq.send_again(q) is True and jq.send_again(q) is False          # a second click does nothing
    w = jw.JobWorker()
    assert w.tick() == 1
    for _ in range(100):
        if job(eng, q)["STATUS"] == "DONE":
            break
        threading.Event().wait(0.05)
    assert sent == [8] and job(eng, q)["ATTEMPTS"] == 2 and jq.server_state(0)["failed_mails"] == 0


def test_switched_off_again_the_waiting_jobs_are_done_in_the_one_process(eng, monkeypatch):
    process_role._role = "all"
    monkeypatch.setattr(jw, "POLL_SECONDS", 0.1)
    assert jw.take_back() is None                       # nothing open: no thread
    done = []
    monkeypatch.setitem(jw.RUN, "MAIL", lambda j: (done.append(j["REF_ID"]), ("DONE", "", None))[1])
    q = [jq.add("MAIL", {"via": "x", "event": {"REQ_ID": i}}, i, "m") for i in (1, 2)]
    t = jw.take_back()
    t.join(20)
    assert not t.is_alive() and sorted(done) == [1, 2] and {job(eng, i)["STATUS"] for i in q} == {"DONE"}


def test_old_finished_rows_go_and_open_ones_stay(eng):
    a, b = jq.add("MAIL", {}, 1, "old"), jq.add("MAIL", {}, 2, "open")
    do(eng, f"UPDATE {Q} SET STATUS='DONE', ENDED_AT=DATEADD(DAY,-31,SYSDATETIME()) WHERE JOB_ID={a}; "
            f"UPDATE {Q} SET CREATED_AT=DATEADD(DAY,-31,SYSDATETIME()) WHERE JOB_ID={b}")
    assert jq.clean_up() == 1 and job(eng, a) is None and [r["JOB_ID"] for r in jq.list_jobs()] == [b]


def test_the_tables_are_really_looked_for(eng, monkeypatch):
    """has_tables itself: no such table in this database."""
    monkeypatch.setattr(jq, "QUEUE", "ARS_JOB_QUEUE")
    monkeypatch.setattr(jq, "_has_tables", False)
    assert REAL_HAS_TABLES() is False
