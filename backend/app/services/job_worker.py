"""
The jobs process's work (2026-12-15; started by backend/jobs_main.py, rows of services/job_queue.py).

One loop looks every POLL_SECONDS for waiting jobs of this server and runs each in a thread of its kind's pool:
  GD_RUN      a Get Data load — get_data_scheduler (its 3 run slots stay: the others show "Waiting for a free slot")
  REPORT_RUN  a report — report_scheduler (its own OS process, as before)
  SAP_PULL    a SAP pull
  MAIL        the e-mails of one event of a request
A second thread gives the sign of life every BEAT_SECONDS and hands a Stop on.

When the jobs process stopped in the middle (recover, at its next start):
  a Get Data load is started again as a new run, up to MAX_TRIES tries in all — but not once an "append" load had
    started adding its rows (they could be in the table twice): that one ends as failed and says so;
  a mail is NOT sent again by itself (an approver could get it twice): FAILED, with "Send again" in Settings › Server;
  a report or a SAP pull ends as failed, as a restart always did; its next timed run follows.
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from loguru import logger

from app.core.config import get_settings
from app.core.ist_time import now_ist
from app.services import job_queue as jq

POLL_SECONDS = 2
BEAT_SECONDS = 10
MAX_TRIES = 3
LANES = {"GD_RUN": 20, "REPORT_RUN": int(getattr(get_settings(), "REPORT_MAX_PARALLEL", 2) or 2), "SAP_PULL": 1,
         "MAIL": 4}            # a big CONT% mail runs alone in a process of its own; small ones go on beside it

Outcome = Tuple[str, str, Any]         # (DONE / FAILED / CANCELLED, what happened, result)


# ── one job of each kind ─────────────────────────────────────────────────────
def _gd_run(job: Dict[str, Any]) -> Outcome:
    from app.services import get_data_sync_service as gds
    from app.services.get_data_scheduler import get_data_scheduler
    rid = int(job["PAYLOAD"]["run_id"])
    run = gds.get_run(rid)
    if not run or run["STATUS"] != "running":
        return "CANCELLED", f"Run #{rid} was closed before it started.", None
    r = get_data_scheduler.run_here(rid)
    st = {"success": "DONE", "stopped": "CANCELLED"}.get(r.get("status"), "FAILED")
    return st, r.get("message") or r.get("error") or "", {"run_id": rid}


def _report_run(job: Dict[str, Any]) -> Outcome:
    from app.services.report_scheduler_service import report_scheduler
    p = job["PAYLOAD"]
    st, msg = report_scheduler.run_queued(int(p["report_id"]), p["trigger_source"], p["session_code"], p.get("user"),
                                          p.get("param_overrides"))
    return {"cancelled": "CANCELLED", "failed": "FAILED"}.get(st, "DONE"), msg, None


def _sap_pull(job: Dict[str, Any]) -> Outcome:
    from app.services.sap_scheduler_service import sap_scheduler
    p = job["PAYLOAD"]
    r = sap_scheduler.run_queued(int(p["pull_id"]), p["trigger_source"], p.get("user"))
    return "DONE" if r.get("success") else "FAILED", r.get("message") or r.get("error") or "", r


def _mail(job: Dict[str, Any]) -> Outcome:
    from app.services.approvals import mail as amail
    why = amail.send_queued(job["PAYLOAD"])
    return ("FAILED", why, None) if why else ("DONE", "", None)


RUN: Dict[str, Callable[[Dict[str, Any]], Outcome]] = {
    "GD_RUN": _gd_run, "REPORT_RUN": _report_run, "SAP_PULL": _sap_pull, "MAIL": _mail}


# ── what the process before this one did not finish ──────────────────────────
def recover() -> Dict[str, int]:
    """At the start, before any job is taken. Returns {again, failed, closed}."""
    out = {"again": 0, "failed": 0, "closed": 0}
    for job in jq.left_running():
        try:
            out[_recover_one(job)] += 1
        except Exception as e:
            logger.exception(f"[jobs] #{job['JOB_ID']} {job['KIND']}: could not be tidied up")
            jq.finish(job["JOB_ID"], "FAILED", f"The jobs process stopped during this job, and tidying up failed: {e}")
            out["failed"] += 1
    if out["again"] or out["failed"]:
        logger.warning(f"[jobs] left by the jobs process before this one: {out['again']} started again, {out['failed']} closed")
    return out


def _recover_one(job: Dict[str, Any]) -> str:
    jid, kind, p, tries = job["JOB_ID"], job["KIND"], job["PAYLOAD"], int(job["ATTEMPTS"])
    if kind == "GD_RUN":
        from app.services import get_data_sync_service as gds
        new, msg = gds.restart_lost_run(int(p["run_id"]), tries, MAX_TRIES)
        if new:
            jq.requeue(jid, new, {**p, "run_id": new}, msg)
            logger.warning(f"[jobs] #{jid}: {msg}")
            return "again"
        st = (gds.get_run(int(p["run_id"])) or {}).get("STATUS")     # it may have ended just before the process did
        if st in ("success", "stopped"):
            jq.finish(jid, "DONE" if st == "success" else "CANCELLED", msg)
            return "closed"
    elif kind == "MAIL":
        from app.services.approvals import mail as amail
        msg = "The jobs process stopped while this mail was being sent. Some readers may have got it already."
        amail.lost_queued(p, msg)
    elif kind == "REPORT_RUN":
        from app.services.report_scheduler_service import report_scheduler
        msg = "The jobs process stopped while this report was running."
        report_scheduler.close_lost(int(p["report_id"]), p["session_code"])
    else:
        from app.services.sap_scheduler_service import sap_scheduler
        msg = "The jobs process stopped while this pull was running."
        sap_scheduler.close_lost(int(p["pull_id"]))
    jq.finish(jid, "FAILED", msg)
    logger.warning(f"[jobs] #{jid} {kind} '{job['TITLE']}': {msg}")
    return "failed"


# ── the loops ────────────────────────────────────────────────────────────────
class JobWorker:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._active: Dict[int, Dict[str, Any]] = {}
        self._unsaved: List[Tuple[int, Outcome]] = []       # ended while the database did not answer
        self._told: set = set()                             # a Stop already handed on
        self._lock = threading.Lock()
        self._pools = {k: ThreadPoolExecutor(n, thread_name_prefix=f"Job{k}") for k, n in LANES.items()}
        self._started: datetime = now_ist()
        self._quiet_until: Dict[str, float] = {}

    # ── the jobs ────────────────────────────────────────────────────────────
    def _free(self) -> List[str]:
        with self._lock:
            used = [j["KIND"] for j in self._active.values()]
        return [k for k, n in LANES.items() if used.count(k) < n]

    def tick(self) -> int:
        """Take every waiting job there is room for. Returns how many."""
        n = 0
        while not self._stop.is_set():
            job = jq.pick(self._free(), f"{os.getpid()}")
            if not job:
                break
            with self._lock:
                self._active[job["JOB_ID"]] = job
            self._pools[job["KIND"]].submit(self._run, job)
            n += 1
        return n

    def _run(self, job: Dict[str, Any]) -> None:
        jid, t0 = job["JOB_ID"], time.time()
        logger.info(f"[jobs] #{jid} {job['KIND']} '{job['TITLE']}' started (try {job['ATTEMPTS']})")
        try:
            out = RUN[job["KIND"]](job)
        except Exception as e:
            logger.exception(f"[jobs] #{jid} {job['KIND']} crashed")
            out = ("FAILED", f"{type(e).__name__}: {e}", None)
        logger.info(f"[jobs] #{jid} {out[0]} in {time.time() - t0:.0f} s{' — ' + out[1][:200] if out[1] else ''}")
        try:
            jq.finish(jid, *out)
        except Exception as e:                  # kept, and written with a later sign of life
            logger.warning(f"[jobs] #{jid}: its end was not saved yet ({e})")
            with self._lock:
                self._unsaved.append((jid, out))
        finally:
            with self._lock:
                self._active.pop(jid, None)
                self._told.discard(jid)

    # ── sign of life ────────────────────────────────────────────────────────
    def state(self) -> Dict[str, Any]:
        from app.services import background_duties as duties
        from app.services.get_data_scheduler import get_data_scheduler
        from app.services.report_scheduler_service import report_scheduler
        from app.services.sap_scheduler_service import sap_scheduler
        return {"timed": bool(duties.applied()), "get_data": get_data_scheduler.status,
                "report": report_scheduler.own_status(), "sap": sap_scheduler.own_status()}

    def beat(self) -> None:
        with self._lock:
            ids, unsaved = list(self._active), list(self._unsaved)
        for jid, out in unsaved:
            jq.finish(jid, *out)
            with self._lock:
                self._unsaved.remove((jid, out))
        stop, url = jq.beat(ids, os.getpid(), self._started, self.state())
        if url:
            from app.services import cont_plan_notify
            cont_plan_notify.remember_origin(url)
        for jid in stop:
            with self._lock:
                job = self._active.get(jid)
                new = job is not None and jid not in self._told
                self._told.add(jid)
            if new and job["KIND"] == "REPORT_RUN":          # a Get Data load sees its own Stop in GD_RUN
                from app.services.report_scheduler_service import report_scheduler
                report_scheduler.cancel_here(int(job["PAYLOAD"]["report_id"]))

    def _warn(self, what: str, e: Exception) -> None:
        """The database does not answer: one line a minute, not one every two seconds."""
        if time.monotonic() >= self._quiet_until.get(what, 0):
            self._quiet_until[what] = time.monotonic() + 60
            logger.warning(f"[jobs] {what} failed, tried again: {type(e).__name__}: {str(e)[:300]}")

    def _beats(self) -> None:
        cleaned = None
        while not self._stop.wait(BEAT_SECONDS):
            try:
                self.beat()
                if cleaned != now_ist().date():
                    jq.clean_up()
                    cleaned = now_ist().date()
            except Exception as e:
                self._warn("sign of life", e)

    def run(self) -> None:
        """Until stop(). The first sign of life is given before the first job is taken."""
        self.beat()
        threading.Thread(target=self._beats, name="JobBeat", daemon=True).start()
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:
                self._warn("looking for jobs", e)
            self._stop.wait(POLL_SECONDS)

    def stop(self) -> None:
        self._stop.set()

    def active(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._active.values())


# ── switched off again: what the queue still holds ───────────────────────────
def take_back() -> Optional[threading.Thread]:
    """The API process, started with the switch off: jobs of this server still in the queue are done here, so nothing
    handed over before is lost. It waits until the old jobs process is really gone. None = nothing is open."""
    if not jq.has_tables():
        return None
    s = jq.server_state(0)
    if not s["waiting"] and not s["running"]:
        return None

    def work() -> None:
        worker = JobWorker()
        try:
            while jq.server_state(0)["alive"]:
                time.sleep(15)
            recover()
            while True:
                worker.tick()
                s = jq.server_state(0)
                if not s["waiting"] and not worker.active():
                    break
                time.sleep(POLL_SECONDS)
            logger.info("[jobs] second process is off: the jobs it still had are done")
        except Exception as e:
            logger.warning(f"[jobs] jobs left in the queue were not finished: {e}")

    logger.warning(f"[jobs] second process is off, but {s['waiting']} job(s) wait and {s['running']} ran in it — done here")
    t = threading.Thread(target=work, name="JobsTakeBack", daemon=True)
    t.start()
    return t
