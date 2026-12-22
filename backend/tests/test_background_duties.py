"""SCHEDULERS_ENABLED: only the prod server runs the timed schedulers, the tempdb
cleaner and the start/stop job clean-up. Other servers keep worker pools so
Run now and after-approve reports still run there, off the request thread."""
import threading

import pytest

from app.services import background_duties as bd
from app.services import report_scheduler_service as rs
from app.services import sap_scheduler_service as ss


@pytest.fixture
def calls(monkeypatch):
    """Replace every duty with a recorder."""
    from app.services.get_data_scheduler import get_data_scheduler
    from app.services.grid_hierarchy_report import grid_hierarchy_scheduler
    from app.services.history_archive import history_archiver
    from app.services.msa_option_status import warmer
    from app.services.session_policy import session_sweeper
    from app.services.tempdb_cleanup_service import tempdb_cleaner
    log = []
    monkeypatch.setattr(bd, "fail_running_msa_jobs", lambda msg: log.append(("msa_fail", msg)) or 0)
    for name, obj in (("tempdb", tempdb_cleaner), ("get_data", get_data_scheduler),
                      ("grid", grid_hierarchy_scheduler), ("mos_warm", warmer),
                      ("sessions", session_sweeper), ("archive", history_archiver)):
        monkeypatch.setattr(obj, "start", lambda n=name: log.append((n, "start")))
        monkeypatch.setattr(obj, "stop", lambda n=name: log.append((n, "stop")))
    for name, obj in (("report", rs.report_scheduler), ("sap", ss.sap_scheduler)):
        monkeypatch.setattr(obj, "start", lambda timed=True, n=name: log.append((n, "start", timed)))
        monkeypatch.setattr(obj, "stop", lambda n=name: log.append((n, "stop")))
    return log


def test_prod_starts_everything(calls):
    started = bd.start_duties(True)
    assert started == ["tempdb_cleaner", "report_scheduler", "sap_scheduler",
                       "get_data_scheduler", "session_sweeper", "history_archiver",
                       "grid_hierarchy_scheduler", "msa_option_status_warmer"]
    assert ("mos_warm", "start") in calls
    assert ("report", "start", True) in calls and ("sap", "start", True) in calls
    assert calls[0][0] == "msa_fail"


def test_other_server_keeps_only_worker_pools(calls):
    started = bd.start_duties(False)
    assert started == ["report_workers", "sap_workers"]
    assert calls == [("report", "start", False), ("sap", "start", False)]


def test_stop_off_never_fails_running_jobs(calls):
    bd.stop_duties(False)
    assert not [c for c in calls if c[0] == "msa_fail"]
    assert {c[0] for c in calls} == {"grid", "tempdb", "report", "sap", "get_data", "mos_warm", "sessions", "archive"}


def test_stop_prod_marks_running_msa_jobs(calls):
    bd.stop_duties(True)
    assert calls[-1] == ("msa_fail", "Job interrupted - server shutdown")


def _quiet_tables(monkeypatch, module, *names):
    hits = []
    for n in names:
        monkeypatch.setattr(module, n, lambda *a, n=n, **k: hits.append(n))
    return hits


def test_report_workers_only_skip_cleanup_and_loop(monkeypatch):
    hits = _quiet_tables(monkeypatch, rs, "ensure_report_tables",
                         "reconcile_orphaned_runs", "recompute_all_schedules")
    sched = rs.ReportSchedulerService(interval_seconds=1)
    sched.start(timed=False)
    try:
        assert hits == ["ensure_report_tables"]
        assert sched._thread is None and sched._executor is not None
        assert sched.status["running"] is False and sched.status["timed"] is False
        # Run now / events go to a worker thread, never inline on the caller.
        ran = threading.Event()
        where = {}
        monkeypatch.setattr(sched, "_run_guarded",
                            lambda *a, **k: (where.update(t=threading.current_thread().name), ran.set()))
        sched._submit({"REPORT_ID": 1}, "manual", "x", "u")
        assert ran.wait(5)
        assert where["t"].startswith("ReportRun")
    finally:
        sched.stop()


def test_report_timed_start_cleans_up_and_restarts_after_stop(monkeypatch):
    hits = _quiet_tables(monkeypatch, rs, "ensure_report_tables",
                         "reconcile_orphaned_runs", "recompute_all_schedules")
    sched = rs.ReportSchedulerService(interval_seconds=1)
    sched.start()
    sched.stop()
    sched.start(timed=False)
    try:
        assert hits == ["ensure_report_tables", "reconcile_orphaned_runs", "recompute_all_schedules",
                        "ensure_report_tables"]
        assert sched.status["timed"] is False
    finally:
        sched.stop()


def test_sap_workers_only_skip_cleanup_and_loop(monkeypatch):
    hits = _quiet_tables(monkeypatch, ss, "_reconcile_orphaned_runs")
    monkeypatch.setattr(ss.pulls, "ensure_pull_tables", lambda: hits.append("ensure_pull_tables"))
    sched = ss.SapSchedulerService()
    sched.start(timed=False)
    try:
        assert hits == ["ensure_pull_tables"]
        assert sched._thread is None and sched._executor is not None
        assert sched.status["timed"] is False
    finally:
        sched.stop()


def test_live_switch_starts_and_stops_the_warmup(calls, monkeypatch):
    """Settings → Snowflake 'Run scheduled jobs on this server' (apply) turns the MSA Option
    Status warm-up on and off with the other timed duties."""
    for name, obj in (("report", rs.report_scheduler), ("sap", ss.sap_scheduler)):
        monkeypatch.setattr(obj, "set_timed", lambda on, n=name: calls.append((n, "timed", on)))
    bd._start_timed()
    assert ("mos_warm", "start") in calls
    assert ("sessions", "start") in calls and ("archive", "start") in calls
    bd._stop_timed()
    assert ("mos_warm", "stop") in calls
    assert ("sessions", "stop") in calls and ("archive", "stop") in calls
