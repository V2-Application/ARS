"""The second process (JOBS_PROCESS, 2026-12-15) without a database: who does what, what is handed over, and that with
the switch off nothing goes near the queue. The queue on a real SQL Server: test_job_queue_sqlserver.py."""
import os
import subprocess
import sys
import threading
from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi import HTTPException

from app.core import process_role, server_env
from app.services import background_duties as bd
from app.services import cont_plan_notify as cpn
from app.services import job_queue as jq
from app.services import job_worker as jw
from app.services.approvals import mail as amail
from app.services.get_data_scheduler import get_data_scheduler
from app.services.report_scheduler_service import report_scheduler
from app.services.sap_scheduler_service import sap_scheduler
from tests.test_background_duties import calls  # noqa: F401 — every duty replaced by a recorder

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def env(monkeypatch, tmp_path):
    f = tmp_path / ".env"
    f.write_text("DB_NAME=x\n", encoding="utf-8")
    monkeypatch.setattr(server_env, "ENV_FILE", str(f))
    monkeypatch.delenv(process_role.SWITCH_KEY, raising=False)
    return f


@pytest.fixture
def role(monkeypatch):
    return lambda r: monkeypatch.setattr(process_role, "_role", r)


@pytest.fixture
def added(monkeypatch):
    rows = []
    monkeypatch.setattr(jq, "add", lambda kind, payload, ref=None, title="", user=None:
                        rows.append((kind, payload, ref, title, user)) or len(rows))
    return rows


@pytest.fixture
def no_queue(monkeypatch):
    """Any use of the queue is an error."""
    def boom(*a, **k):
        raise AssertionError("the queue was used with the switch off")
    for n in ("add", "server_state", "open_refs", "cancel", "timer_status", "save_pages_url", "ensure_tables"):
        monkeypatch.setattr(jq, n, boom)


# ── roles ────────────────────────────────────────────────────────────────────
def test_default_is_one_process_and_the_switch_counts_at_the_start_only(env):
    assert process_role.wanted() is False and process_role.decide() == "all" and not process_role.hands_over()
    server_env.write_values({"JOBS_PROCESS": "true"})
    assert process_role.wanted() is True and process_role.role() == "all"        # still: until the next restart
    assert process_role.decide() == "pages" and process_role.hands_over()
    assert "DB_NAME=x" in env.read_text(encoding="utf-8")


def test_server_key_is_pc_and_folder():
    k = process_role.server_key()
    assert k.startswith(server_env.host_name() + "|") and "backend" not in k.split("\\")[-1]


# ── switched off: exactly as before ──────────────────────────────────────────
def test_switched_off_nothing_touches_the_queue(no_queue, monkeypatch):
    ran = []
    monkeypatch.setattr(get_data_scheduler, "_execute", lambda rid: ran.append(("gd", rid)))
    monkeypatch.setattr(report_scheduler, "_run_guarded", lambda *a, **k: ran.append(("report", a[0]["REPORT_ID"])))
    monkeypatch.setattr(report_scheduler, "_executor", None)
    monkeypatch.setattr(sap_scheduler, "_executor", None)
    monkeypatch.setattr(sap_scheduler, "_run_guarded", lambda p: ran.append(("sap", p["PULL_ID"])))
    from app.services import sap_pull_service
    monkeypatch.setattr(sap_pull_service, "run_now", lambda pid, user=None: {"success": True, "pull": pid})
    get_data_scheduler.submit(7)
    for t in threading.enumerate():
        if t.name == "GetDataRun-7":
            t.join(5)
    report_scheduler._submit({"REPORT_ID": 3}, "manual", "s", "u")
    sap_scheduler._submit({"PULL_ID": 5})
    assert ran == [("gd", 7), ("report", 3), ("sap", 5)]
    assert sap_scheduler.pull_now(9, "u") == {"success": True, "pull": 9}
    for s in (get_data_scheduler, report_scheduler, sap_scheduler):
        assert "running" in s.status
    assert report_scheduler.active_report_ids() == []
    assert amail.hand_over("approvals", [{"REQ_ID": 1}], "x", "SIZE_A") is False
    cpn.remember_origin("http://host:3000/x")
    sent = []
    amail.queue("t", None, [{"REQ_ID": 1, "EVENT": "NEW"}], lambda e, ev: sent.append(ev["REQ_ID"]), via="approvals", module="SIZE_A")
    for t in threading.enumerate():
        if t.name == "t":
            t.join(5)
    assert sent == [1]


# ── switched on: one row each ────────────────────────────────────────────────
@pytest.mark.parametrize("r", ["pages", "jobs"])
def test_each_kind_of_work_becomes_one_row(role, added, monkeypatch, r):
    from app.services import get_data_sync_service as gds
    role(r)
    monkeypatch.setattr(gds, "get_run", lambda rid: {"JOB_NAME": "MSA_STOCK", "TRIGGERED_BY": "santosh"})
    monkeypatch.setattr(get_data_scheduler, "_execute", lambda rid: pytest.fail("ran here"))
    monkeypatch.setattr(report_scheduler, "_run_guarded", lambda *a, **k: pytest.fail("ran here"))
    get_data_scheduler.submit(11)
    report_scheduler._submit({"REPORT_ID": 3, "NAME": "Fill rate"}, "event", "S1", "u", {"ST_CD": "HB05"})
    sap_scheduler._submit({"PULL_ID": 5, "NAME": "ET_STOCK", "CREATED_BY": "u"})
    assert added[0] == ("GD_RUN", {"run_id": 11}, 11, "MSA_STOCK", "santosh")
    assert added[1][0] == "REPORT_RUN" and added[1][1]["param_overrides"] == {"ST_CD": "HB05"} and added[1][2] == 3
    assert added[2] == ("SAP_PULL", {"pull_id": 5, "trigger_source": "schedule", "user": "u"}, 5, "ET_STOCK", "u")


def test_one_row_per_mail_event(role, added):
    role("pages")
    evs = [{"REQ_ID": 4, "EVENT": "SUBMITTED", "BY": "a"}, {"REQ_ID": 5, "EVENT": "APPROVED", "BY": "b"}]
    amail.queue("approvals-size_a", None, evs, lambda *a: pytest.fail("sent here"), via="approvals", module="SIZE_A")
    assert [(a[0], a[1]["via"], a[1]["module"], a[2], a[4]) for a in added] == [
        ("MAIL", "approvals", "SIZE_A", 4, "a"), ("MAIL", "approvals", "SIZE_A", 5, "b")]


def test_a_mail_is_never_lost_when_the_queue_fails(role, monkeypatch):
    role("pages")
    n = []

    def add(*a, **k):
        if n:
            raise RuntimeError("database gone")
        n.append(a)
    monkeypatch.setattr(jq, "add", add)
    evs, sent = [{"REQ_ID": 4, "EVENT": "X"}, {"REQ_ID": 5, "EVENT": "X"}], []
    amail.queue("q", None, evs, lambda e, ev: sent.append(ev["REQ_ID"]), via="grid_hier")
    for t in threading.enumerate():
        if t.name == "q":
            t.join(5)
    assert len(n) == 1 and sent == [5]          # the first is in the queue, only the second goes from here


def test_a_mail_that_breaks_says_why(monkeypatch):
    noted = []
    monkeypatch.setattr(amail, "_sender", lambda p: (lambda eng, ev: 1 / 0, lambda eng, ev, why: noted.append(why)))
    import app.database.session as s
    monkeypatch.setattr(s, "get_data_engine", lambda: None)
    st, msg, _ = jw.RUN["MAIL"]({"PAYLOAD": {"via": "grid_hier", "event": {"REQ_ID": 1, "EVENT": "X"}}})
    assert st == "FAILED" and "division" in msg and noted == [msg]


@pytest.mark.parametrize("refuse, want", [(0, None), (1, "1 mail was not sent: no answer"), (3, "3 mails were not sent: no answer")])
def test_mails_the_server_refused_make_the_job_failed(refuse, want, monkeypatch):
    """The list said Done, and had no Send again, when the mail server had refused every mail (preview test, 2026-12-15)."""
    from app.services import cont_plan_notify as cpn, report_delivery
    from app.services.approvals import mail as amail
    from app.api.v1.endpoints import settings as st
    left = [refuse]

    class Smtp:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass

        def send_message(self, *a, **k):
            if left[0]:
                left[0] -= 1
                raise OSError("no answer")
    monkeypatch.setattr(cpn.smtplib, "SMTP", Smtp)
    monkeypatch.setattr(report_delivery, "_smtp_config", lambda: {"host": "x", "port": 25})
    monkeypatch.setattr(st, "load_app_settings", lambda: {"email": {"notifications_enabled": True}})

    def one(engine, ev):
        for who in "abc":
            amail.deliver([who], [], "s", "b")
    monkeypatch.setattr(amail, "_sender", lambda p: (one, lambda *a: pytest.fail("the request has its lines already")))
    p = {"via": "x", "event": {"EVENT": "SUBMIT", "REQ_ID": 7}}
    assert amail.send_queued(p) == want
    assert cpn.UNSENT.why is None                       # nobody asks outside a job
    assert cpn.deliver(["a"], [], "s", "b")[0] == "SENT"


@pytest.mark.parametrize("errors, status, want", [
    ('[{"step": "cancel", "error": "cancelled by user"}]', "cancelled", "Cancelled by user"),
    ('[{"step": 1, "type": "query", "name": "grid", "error": "bad column"}, {"step": 2, "name": "x", "error": "y"}]', "failed",
     "Grid: bad column; x: y"),
    (None, "failed", "The report ended as failed."), ("[]", "partial", "The report ended as partial."), ("plain", "failed", "Plain")])
def test_a_report_s_errors_are_shown_as_text(errors, status, want):
    from app.services.report_scheduler_service import _plain_errors
    assert _plain_errors(errors, status) == want


def test_sap_run_now_waits_for_the_answer_or_says_it_waits(role, added, monkeypatch):
    from app.services import sap_pull_service
    role("pages")
    monkeypatch.setattr(sap_pull_service, "get_pull", lambda pid: {"NAME": "STOCK"})
    monkeypatch.setattr(jq, "server_state", lambda max_age=5: {"alive": True})
    monkeypatch.setattr(jq, "wait", lambda jid, s: {"STATUS": "DONE", "RESULT": jq.pack({"success": True, "rows": 12}), "MESSAGE": ""})
    assert sap_scheduler.pull_now(5, "u") == {"success": True, "rows": 12}
    monkeypatch.setattr(jq, "server_state", lambda max_age=5: {"alive": False})
    r = sap_scheduler.pull_now(5, "u")
    assert r["queued"] and "not running" in r["message"]


# ── the timers ───────────────────────────────────────────────────────────────
def test_the_duties_are_split_between_the_two(calls, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bd, "_part", "all")
    pages = bd.start_duties(True, part="pages")
    assert pages == ["tempdb_cleaner", "session_sweeper", "history_archiver", "grid_hierarchy_scheduler",
                     "msa_option_status_warmer"]
    assert not [c for c in calls if c[0] in ("report", "sap", "get_data")]
    calls.clear()
    jobs = bd.start_duties(True, part="jobs")
    assert jobs == ["report_scheduler", "sap_scheduler", "get_data_scheduler"]
    assert [c[0] for c in calls] == ["report", "sap", "get_data"]      # no MSA job is failed by this process
    assert set(pages) | set(jobs) == set(bd.start_duties(True))


def test_the_jobs_process_never_fails_msa_jobs_when_it_ends(calls, monkeypatch):  # noqa: F811
    monkeypatch.setattr(bd, "_part", "jobs")
    bd.stop_duties(True)
    assert not [c for c in calls if c[0] == "msa_fail"]


def test_the_pages_show_the_other_process_s_timer(role, monkeypatch):
    role("pages")
    st = {"alive": True, "state": {"get_data": {"running": True, "active_runs": [5], "interval_seconds": 30}}}
    monkeypatch.setattr(jq, "server_state", lambda max_age=5: st)
    assert get_data_scheduler.status["running"] is True and get_data_scheduler.status["active_runs"] == [5]
    st["alive"] = False
    assert get_data_scheduler.status["running"] is False


# ── payload ──────────────────────────────────────────────────────────────────
def test_payload_keeps_dates_and_decimals():
    v = {"a": datetime(2026, 12, 15, 10, 5), "b": date(2026, 12, 1), "c": Decimal("692.81"), "d": {"x": [1, None, "é"]}}
    assert jq.unpack(jq.pack(v)) == v


# ── the worker's own rules ───────────────────────────────────────────────────
def test_worker_never_takes_more_than_the_lanes_hold(monkeypatch):
    gate, taken = threading.Event(), []
    jobs = [{"JOB_ID": i, "KIND": "SAP_PULL", "TITLE": "", "ATTEMPTS": 1, "PAYLOAD": {}} for i in range(3)]

    def pick(kinds, me):
        for j in jobs:
            if j["KIND"] in kinds:
                jobs.remove(j)
                return j
    ended = []
    monkeypatch.setattr(jq, "pick", pick)
    monkeypatch.setattr(jq, "finish", lambda jid, st, msg="", res=None: ended.append((jid, st)))
    monkeypatch.setitem(jw.RUN, "SAP_PULL", lambda j: (taken.append(j["JOB_ID"]), gate.wait(5), ("DONE", "", None))[2])
    w = jw.JobWorker()
    assert w.tick() == 1 and w.tick() == 0              # one SAP pull at a time
    gate.set()
    for _ in range(100):
        if ended:
            break
        threading.Event().wait(0.05)
    assert ended == [(0, "DONE")] and w.tick() == 1


def test_a_crashed_handler_is_a_failed_job(monkeypatch):
    ended = []
    monkeypatch.setattr(jq, "finish", lambda jid, st, msg="", res=None: ended.append((st, msg)))
    monkeypatch.setitem(jw.RUN, "MAIL", lambda j: 1 / 0)
    jw.JobWorker()._run({"JOB_ID": 1, "KIND": "MAIL", "TITLE": "", "ATTEMPTS": 1, "PAYLOAD": {}})
    assert ended[0][0] == "FAILED" and "ZeroDivisionError" in ended[0][1]


# ── the program ──────────────────────────────────────────────────────────────
def _jobs_main(*args, **extra):
    e = {**os.environ, **extra}
    return subprocess.run([sys.executable, "jobs_main.py", *args], cwd=BACKEND, env=e, capture_output=True, text=True, timeout=120)


def test_switched_off_the_program_ends_at_once():
    r = _jobs_main(JOBS_PROCESS="false")
    assert r.returncode == 0 and "switched off" in r.stdout
    assert _jobs_main("--switch", JOBS_PROCESS="false").returncode == 0
    assert _jobs_main("--switch", JOBS_PROCESS="true").returncode == 10


def test_only_one_jobs_process_per_folder():
    import jobs_main
    assert jobs_main.running() is False
    lock = jobs_main.only_one()
    try:
        assert jobs_main.running() is True
        assert _jobs_main("--needed", JOBS_PROCESS="true").returncode == 0      # one is running: none is needed
        r = _jobs_main(JOBS_PROCESS="true")
        assert r.returncode == 3 and "already running" in r.stdout
    finally:
        lock.close()
    assert _jobs_main("--needed", JOBS_PROCESS="true").returncode == 10


# ── the endpoints ────────────────────────────────────────────────────────────
class U:
    username = "santosh"
    role_codes = ["SUPER_ADMIN"]


def test_switch_endpoint_writes_env_and_waits_for_the_restart(env, role, monkeypatch):
    from app.api.v1.endpoints import server_jobs as ep
    made = []
    monkeypatch.setattr(jq, "ensure_tables", lambda: made.append(1))
    r = ep.switch(ep.SwitchReq(on=True), U())
    assert made and "JOBS_PROCESS=true" in env.read_text(encoding="utf-8") and "next restart" in r.message
    assert r.data["two"] is False and r.data["wanted"] is True and r.data["restart_needed"] is True and r.data["jobs"] is None
    r = ep.switch(ep.SwitchReq(on=False), U())
    assert "JOBS_PROCESS=false" in env.read_text(encoding="utf-8") and r.data["restart_needed"] is False


def test_switch_is_not_saved_when_the_tables_fail(env, monkeypatch):
    from app.api.v1.endpoints import server_jobs as ep

    def boom():
        raise RuntimeError("no right to create a table")
    monkeypatch.setattr(jq, "ensure_tables", boom)
    with pytest.raises(HTTPException) as e:
        ep.switch(ep.SwitchReq(on=True), U())
    assert e.value.status_code == 500 and "JOBS_PROCESS" not in env.read_text(encoding="utf-8")


def test_status_off_asks_no_database(no_queue, env):
    from app.api.v1.endpoints import server_jobs as ep
    d = ep.status(U()).data
    assert d["two"] is False and d["jobs"] is None and d["restart_needed"] is False


def test_send_again_needs_the_second_process_and_a_failed_mail(role, monkeypatch):
    from app.api.v1.endpoints import server_jobs as ep
    with pytest.raises(HTTPException) as e:
        ep.send_again(1, U())
    assert e.value.status_code == 409
    role("pages")
    monkeypatch.setattr(jq, "send_again", lambda jid: jid == 2)
    with pytest.raises(HTTPException):
        ep.send_again(1, U())
    assert ep.send_again(2, U()).success


def test_only_admins_see_it_and_only_a_super_admin_switches():
    from app.api.v1.endpoints import server_jobs as ep

    class R:
        def __init__(self, *c):
            self.role_codes = list(c)
    for dep, ok, no in ((ep.ADMINS, ("ADMIN",), ("PLANNER",)), (ep.SA, ("SUPER_ADMIN",), ("ADMIN",))):
        assert dep(R(*ok))
        with pytest.raises(HTTPException) as e:
            dep(R(*no))
        assert e.value.status_code == 403
