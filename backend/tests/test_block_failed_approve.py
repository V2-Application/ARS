"""R-08 / blueprint Fix 2 — a run that failed, or did not park cleanly, cannot be approved.

Only a session with STATUS = SUCCESS and PARKED_STATUS = PARKED is approved. Any other is
refused with HTTP 409 on every path: POST /listing/parked-runs/{id}/approve (request path),
the same endpoint with ALC_APPROVE_ASYNC on (background job), and
parked_history.approve_parked itself. The Parked Runs list carries the same reason
(`approve_block`) so the page turns Approve off and shows it on hover.

Every database call goes to an in-memory fake (FakeEngine) — no live table is read or written.
Example of a refused run: 20261210_160737_349 before its recovery (lost the database link in
Stage D, STATUS FAILED, snapshot still PARKED). That session is SUCCESS since 2026-12-10, so the
tests use made-up session ids.
"""
from datetime import datetime

import pytest
from fastapi import HTTPException

from app.api.v1.endpoints import listing as L
from app.api.v1.endpoints import pend_alc as PA
from app.services import history_policy
from app.services import parked_history as ph

FAILED_SID = "20991210_160737_001"
OK_SID = "20991211_101500_002"
LINK_LOST = ("rule engine (per_opt) raised: ('08S01', '[Microsoft][ODBC Driver 18 for SQL Server]"
             "TCP Provider: ... (10060) Communication link failure')")
REFUSED_STAGE_D = "This run failed at Part 8 (allocation). It cannot be approved. Resume or rerun it."


# ---------------------------------------------------------------------------
# In-memory database
# ---------------------------------------------------------------------------
class FakeResult:
    def __init__(self, scalar=None, row=None, rows=None, rowcount=0):
        self._scalar, self._row, self._rows, self.rowcount = scalar, row, rows, rowcount

    def scalar(self):
        return self._scalar

    def fetchone(self):
        return self._row

    def fetchall(self):
        return list(self._rows or [])


class FakeDB:
    """sessions: SESSION_ID → (STATUS, PARKED_STATUS, ERROR_MSG); approved: ids with an
    active APPROVE op; parked_rows: what list_parked_runs' query returns."""

    def __init__(self):
        self.sessions = {}
        self.approved = set()
        self.parked_rows = []
        self.sql = []
        self.fail_reads = False


class FakeConn:
    def __init__(self, db):
        self.db = db

    def execute(self, stmt, params=None):
        s = str(stmt)
        p = params or {}
        self.db.sql.append(s)
        if self.db.fail_reads:
            raise RuntimeError("08S01 Communication link failure")
        if "sp_getapplock" in s:
            return FakeResult(scalar=0)
        if "OP_TYPE = 'APPROVE'" in s:
            hit = p.get("sid") in self.db.approved
            if "CREATED_BY" in s:                      # approve_parked 1b once-only guard
                return FakeResult(row=("planner0", datetime(2026, 12, 10, 19, 30)) if hit else None)
            return FakeResult(scalar=1 if hit else None)  # approve_refusal
        if "SELECT STATUS, PARKED_STATUS, ERROR_MSG" in s:
            return FakeResult(row=self.db.sessions.get(p.get("sid")))
        if "WITH alloc_p" in s:
            return FakeResult(rows=self.db.parked_rows)
        return FakeResult(scalar=0)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeEngine:
    def __init__(self, db):
        self.db = db

    def connect(self):
        return FakeConn(self.db)


class User:
    username = "planner1"


@pytest.fixture
def db(monkeypatch):
    d = FakeDB()
    d.sessions[FAILED_SID] = ("FAILED", "PARKED", LINK_LOST)
    d.sessions[OK_SID] = ("SUCCESS", "PARKED", None)
    monkeypatch.setattr(ph, "get_data_engine", lambda: FakeEngine(d))
    return d


@pytest.fixture
def approve_steps(monkeypatch, db):
    """Every heavy step of approve_parked replaced by a recorder: a call that reaches
    them has passed the guard."""
    calls = {"promote": [], "pend": [], "op": []}
    monkeypatch.setattr(ph, "_ensure_parked_table", lambda conn, tgt: None)
    monkeypatch.setattr(ph, "_ensure_history_table", lambda conn, tgt: None)
    monkeypatch.setattr(ph, "_approve_batched", lambda: False)

    def promote(conn, tgt, sid, user):
        calls["promote"].append((tgt["label"], sid))
        return 10
    monkeypatch.setattr(ph, "_promote_one_within_conn", promote)

    def pend(conn, sid):
        calls["pend"].append(sid)
        return 4
    monkeypatch.setattr(ph, "write_pend_alc", pend)
    monkeypatch.setattr(ph, "_ensure_hold_snapshot_tables", lambda conn: None)
    monkeypatch.setattr(ph, "_apply_hold_tracking_from_history",
                        lambda conn, sid: {"step_a_rows": 0, "step_b_rows": 0})
    msa = {"msa_total": 0, "msa_var_art": 0, "msa_gen_art": 0}
    monkeypatch.setattr(ph, "apply_pend_alc_delta_by_session", lambda conn, sid, sign=1: dict(msa))
    monkeypatch.setattr(ph, "bootstrap_msa_hold_sync", lambda conn, session_id=None: dict(msa))
    monkeypatch.setattr(ph, "log_operation", lambda conn, **kw: calls["op"].append(kw))
    monkeypatch.setattr(ph, "_slot_tables", lambda *a, **k: None)
    monkeypatch.setattr(history_policy, "register_approved", lambda sid: None)
    return calls


@pytest.fixture
def jobs(monkeypatch):
    log, started = [], []
    monkeypatch.setattr(PA, "_job_update", lambda job_id, **kw: log.append(kw))
    monkeypatch.setattr(PA, "_new_job", lambda kind, label="", started_by=None:
                        started.append(kind) or f"job-{kind}")
    after = []
    monkeypatch.setattr(L, "_after_approve", lambda sid, user, res: after.append(sid))
    return log, started, after


def _no_threads(monkeypatch):
    started = []

    class FakeThread:
        def __init__(self, target, args, **kw):
            started.append((target, args))

        def start(self):
            pass
    import threading
    monkeypatch.setattr(threading, "Thread", FakeThread)
    return started


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("status, parked, err, want", [
    ("SUCCESS", "PARKED", None, None),
    ("success", " parked ", None, None),
    ("FAILED", "PARKED", LINK_LOST, REFUSED_STAGE_D),
    ("FAILED", "PARKED", "rule engine (per_opt): 3 MAJ_CAT(s) failed",
     "This run failed at Part 8 (allocation, 3 MAJ_CAT(s) failed). It cannot be approved. "
     "Resume or rerun it."),
    ("FAILED", "PARKED", "Table 'X' not found",
     "This run failed. It cannot be approved. Resume or rerun it."),
    ("FAILED", None, None, "This run failed. It cannot be approved. Resume or rerun it."),
    ("CANCELLED", None, "cancelled by planner1",
     "This run was cancelled. It cannot be approved. Rerun it."),
    ("RUNNING", None, None, "This run is still running. It cannot be approved yet."),
    ("SUCCESS", "SKIPPED_ERROR", None,
     "This run was not parked in full (park status SKIPPED_ERROR). It cannot be approved. Rerun it."),
    ("SUCCESS", "PARKED_PARTIAL", None,
     "This run was not parked in full (park status PARKED_PARTIAL). It cannot be approved. Rerun it."),
    ("SUCCESS", None, None,
     "This run was not parked in full (park status none). It cannot be approved. Rerun it."),
    (None, "PARKED", None, "This run's status is unknown. It cannot be approved. Rerun it."),
])
def test_block_reason(status, parked, err, want):
    assert ph.approve_block_reason(status, parked, err) == want


def test_block_reason_without_a_session_row():
    assert ph.approve_block_reason(None, None, found=False) == (
        "This run has no session record. It cannot be approved. Rerun it.")


def test_fail_stage():
    assert ph.fail_stage(LINK_LOST) == "Part 8 (allocation)"
    assert ph.fail_stage("rule engine (per_opt): 12 MAJ_CAT(s) failed") == \
        "Part 8 (allocation, 12 MAJ_CAT(s) failed)"
    assert ph.fail_stage("Table 'X' not found") is None
    assert ph.fail_stage(None) is None


def test_refusal_reads_the_session_row(db):
    assert ph.approve_refusal(FAILED_SID) == REFUSED_STAGE_D
    assert ph.approve_refusal(OK_SID) is None
    assert ph.approve_refusal("no-such-session").startswith("This run has no session record.")


def test_refusal_lets_an_approved_run_answer_already_approved(db):
    # a repeat approve of an approved run is not refused: approve_parked's once-only
    # guard answers it with already_approved
    db.approved.add(FAILED_SID)
    assert ph.approve_refusal(FAILED_SID) is None


# ---------------------------------------------------------------------------
# Path 1 — parked_history.approve_parked
# ---------------------------------------------------------------------------
def test_approve_parked_refuses_a_failed_run(db, approve_steps):
    out = ph.approve_parked(FAILED_SID, user="planner1")
    assert out["blocked"] is True and out["error"] == REFUSED_STAGE_D
    assert out["approved_rows"] == 0 and out["already_approved"] is False
    assert approve_steps == {"promote": [], "pend": [], "op": []}   # nothing moved or logged
    assert any("sp_releaseapplock" in s for s in db.sql)            # lock given back


def test_approve_parked_still_approves_success_parked(db, approve_steps):
    out = ph.approve_parked(OK_SID, user="planner1")
    n = len(ph._SNAPSHOT_TARGETS)
    assert out["error"] is None and out["already_approved"] is False and not out.get("blocked")
    assert [sid for _, sid in approve_steps["promote"]] == [OK_SID] * n
    assert out["by_table"]["alloc"] == 10 and out["approved_rows"] == 10 * n + 4
    assert approve_steps["pend"] == [OK_SID]
    assert approve_steps["op"][0]["op_type"] == "APPROVE"


def test_approve_parked_repeat_of_an_approved_run_is_not_refused(db, approve_steps):
    db.approved.add(OK_SID)
    out = ph.approve_parked(OK_SID, user="planner1")
    assert out["already_approved"] is True and out["error"] is None and not out.get("blocked")
    assert approve_steps["promote"] == []


def test_approve_parked_fails_closed_when_status_cannot_be_read(db, approve_steps, monkeypatch):
    def broken(sid):
        raise RuntimeError("08S01 Communication link failure")
    monkeypatch.setattr(ph, "approve_refusal", broken)
    out = ph.approve_parked(OK_SID, user="planner1")
    assert out["error"] and "08S01" in out["error"]
    assert approve_steps["promote"] == []


# ---------------------------------------------------------------------------
# Path 2 — POST /listing/parked-runs/{id}/approve, request path
# ---------------------------------------------------------------------------
def test_endpoint_refuses_a_failed_run_with_409(db, jobs, monkeypatch):
    monkeypatch.setattr(L, "rule_flag", lambda key, default=True: False)
    called = []
    monkeypatch.setattr(ph, "approve_parked", lambda sid, user, progress=None: called.append(sid))
    with pytest.raises(HTTPException) as e:
        L.approve_parked_run(FAILED_SID, current_user=User())
    assert e.value.status_code == 409 and e.value.detail == REFUSED_STAGE_D
    assert called == []


def test_endpoint_still_approves_success_parked(db, jobs, monkeypatch):
    monkeypatch.setattr(L, "rule_flag", lambda key, default=True: False)
    monkeypatch.setattr(ph, "approve_parked", lambda sid, user, progress=None:
                        {"approved_rows": 7, "by_table": {"alloc": 7},
                         "already_approved": False, "error": None})
    out = L.approve_parked_run(OK_SID, current_user=User())
    assert out["success"] is True and out["approved_rows"] == 7
    assert jobs[2] == [OK_SID]


def test_endpoint_end_to_end_with_the_real_approve(db, jobs, approve_steps, monkeypatch):
    monkeypatch.setattr(L, "rule_flag", lambda key, default=True: False)
    with pytest.raises(HTTPException) as e:
        L.approve_parked_run(FAILED_SID, current_user=User())
    assert e.value.status_code == 409
    out = L.approve_parked_run(OK_SID, current_user=User())
    assert out["success"] is True and out["error"] is None
    assert {sid for _, sid in approve_steps["promote"]} == {OK_SID}


def test_endpoint_409_when_the_service_refuses_after_the_check(db, jobs, monkeypatch):
    # the run changed between the endpoint's check and the approve's own check
    monkeypatch.setattr(L, "rule_flag", lambda key, default=True: False)
    monkeypatch.setattr(ph, "approve_parked", lambda sid, user, progress=None:
                        {"approved_rows": 0, "by_table": {}, "already_approved": False,
                         "blocked": True, "error": "This run failed. It cannot be approved. "
                                                   "Resume or rerun it."})
    with pytest.raises(HTTPException) as e:
        L.approve_parked_run(OK_SID, current_user=User())
    assert e.value.status_code == 409 and e.value.detail.startswith("This run failed.")
    assert jobs[2] == []


def test_endpoint_503_when_status_cannot_be_read(db, jobs, monkeypatch):
    monkeypatch.setattr(L, "rule_flag", lambda key, default=True: False)
    db.fail_reads = True
    with pytest.raises(HTTPException) as e:
        L.approve_parked_run(OK_SID, current_user=User())
    assert e.value.status_code == 503


# ---------------------------------------------------------------------------
# Path 3 — the same endpoint with ALC_APPROVE_ASYNC on (background job)
# ---------------------------------------------------------------------------
def test_async_refuses_a_failed_run_with_409_and_starts_no_job(db, jobs, monkeypatch):
    monkeypatch.setattr(L, "rule_flag", lambda key, default=True: key == "ALC_APPROVE_ASYNC")
    threads = _no_threads(monkeypatch)
    with pytest.raises(HTTPException) as e:
        L.approve_parked_run(FAILED_SID, current_user=User())
    assert e.value.status_code == 409 and e.value.detail == REFUSED_STAGE_D
    assert jobs[1] == [] and threads == []


def test_async_still_starts_a_job_for_success_parked(db, jobs, monkeypatch):
    monkeypatch.setattr(L, "rule_flag", lambda key, default=True: key == "ALC_APPROVE_ASYNC")
    threads = _no_threads(monkeypatch)
    out = L.approve_parked_run(OK_SID, current_user=User())
    assert out == {"success": True, "async": True, "job_id": "job-approve", "session_id": OK_SID}
    assert threads == [(L._approve_job, ("job-approve", OK_SID, "planner1"))]


def test_background_job_of_a_failed_run_fails_with_the_reason(db, jobs, approve_steps):
    log, _, after = jobs
    L._approve_job("j1", FAILED_SID, "planner1")
    assert log[-1]["status"] == "failed" and log[-1]["error"] == REFUSED_STAGE_D
    assert after == [] and approve_steps["promote"] == []


def test_background_job_still_approves_success_parked(db, jobs, approve_steps):
    log, _, after = jobs
    L._approve_job("j1", OK_SID, "planner1")
    assert log[-1]["status"] == "completed" and after == [OK_SID]


# ---------------------------------------------------------------------------
# Parked Runs list — the reason the page shows on hover
# ---------------------------------------------------------------------------
def test_parked_runs_list_carries_the_reason(db, monkeypatch):
    monkeypatch.setattr(ph, "_ensure_parked_table", lambda conn, tgt: None)
    at = datetime(2026, 12, 10, 17, 40)

    def row(sid, run_status, sess_parked, err, has_row=True):
        return (sid, "PARKED", at, 349156, 7298079, at, at, "planner1", run_status,
                0, 0.0, 0.0, "FRESH", sid if has_row else None, sess_parked, err)
    db.parked_rows = [row(FAILED_SID, "FAILED", "PARKED", LINK_LOST),
                      row(OK_SID, "SUCCESS", "PARKED", None),
                      row("old-run", None, None, None, has_row=False)]
    runs = {r["session_id"]: r for r in ph.list_parked_runs()}
    assert runs[FAILED_SID]["approve_block"] == REFUSED_STAGE_D
    assert runs[FAILED_SID]["fail_stage"] == "Part 8 (allocation)"
    assert runs[FAILED_SID]["parked_status"] == "PARKED"
    assert runs[OK_SID]["approve_block"] is None and runs[OK_SID]["fail_stage"] is None
    assert runs["old-run"]["approve_block"].startswith("This run has no session record.")
