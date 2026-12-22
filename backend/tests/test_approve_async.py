"""Approve in the background (Business Rule ALC_APPROVE_ASYNC): the request
returns a job id at once; the job reports each step, keeps start / end time,
and runs the same follow-ups (report events, review build) as the request path."""
import pytest

from app.api.v1.endpoints import listing as L
from app.api.v1.endpoints import pend_alc as PA
from app.services import parked_history as ph


class User:
    username = "planner1"


@pytest.fixture
def jobs(monkeypatch):
    log = []
    monkeypatch.setattr(PA, "_job_update", lambda job_id, **kw: log.append(kw))
    monkeypatch.setattr(PA, "_new_job", lambda kind, label="", started_by=None: f"job-{kind}")
    after = []
    monkeypatch.setattr(L, "_after_approve", lambda sid, user, res: after.append((sid, user)))
    # R-08 status check: these runs may be approved (tests/test_block_failed_approve.py covers refusals)
    monkeypatch.setattr(ph, "approve_refusal", lambda sid: None)
    return log, after


def test_rule_on_returns_job_and_starts_thread(monkeypatch, jobs):
    monkeypatch.setattr(L, "rule_flag", lambda key, default=True: key == "ALC_APPROVE_ASYNC")
    started = []

    class FakeThread:
        def __init__(self, target, args, **kw):
            started.append((target, args))

        def start(self):
            pass
    import threading
    monkeypatch.setattr(threading, "Thread", FakeThread)
    out = L.approve_parked_run("S1", current_user=User())
    assert out == {"success": True, "async": True, "job_id": "job-approve", "session_id": "S1"}
    assert started == [(L._approve_job, ("job-approve", "S1", "planner1"))]


def test_rule_off_approves_in_the_request(monkeypatch, jobs):
    monkeypatch.setattr(L, "rule_flag", lambda key, default=True: False)
    monkeypatch.setattr(ph, "approve_parked", lambda sid, user, progress=None: {"approved_rows": 5, "error": None})
    out = L.approve_parked_run("S1", current_user=User())
    assert out["approved_rows"] == 5 and "job_id" not in out
    assert jobs[1] == [("S1", "planner1")]


def test_job_reports_steps_and_times(monkeypatch, jobs):
    log, after = jobs

    def fake_approve(sid, user, progress=None):
        progress("moving listing_working to history: 50,000 rows")
        return {"approved_rows": 50000, "by_table": {"alloc": 1}, "already_approved": False, "error": None}
    monkeypatch.setattr(ph, "approve_parked", fake_approve)
    L._approve_job("j1", "S1", "planner1")
    assert log[0]["status"] == "running"
    assert log[1] == {"progress": "moving listing_working to history: 50,000 rows"}
    done = log[-1]
    assert done["status"] == "completed"
    assert done["result"]["approved_rows"] == 50000 and done["result"]["session_id"] == "S1"
    assert {"started_at", "finished_at", "seconds"} <= set(done["result"])
    assert after == [("S1", "planner1")]


def test_job_failure_keeps_error_and_skips_follow_ups(monkeypatch, jobs):
    log, after = jobs
    monkeypatch.setattr(ph, "approve_parked",
                        lambda sid, user, progress=None: {"error": "Approve already in progress for session S1"})
    L._approve_job("j1", "S1", "planner1")
    assert log[-1]["status"] == "failed" and "already in progress" in log[-1]["error"]
    assert after == []
