"""
SAP pull scheduler — a small background daemon that fires scheduled pulls.

Mirrors the report scheduler's claim-and-run model (see report_scheduler_service):
one thread ticks every `interval` seconds, atomically claims DUE pulls
(NEXT_RUN_AT <= now) so no pull double-fires across uvicorn workers, advances
NEXT_RUN_AT, and runs each on a small ThreadPoolExecutor. A pull already running
is skipped rather than stacked.

Manual "Run now": pull_now() — in the request, as ever; with the second process on
(core/process_role.py) the jobs process runs it and the request waits for its answer.
"""
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.core import ist_time, process_role
from app.core.ist_time import STEP1
from app.core.ist_time import now_ist
from app.database.session import get_data_engine
from app.services.report_scheduler_service import compute_next_run
from app.services import job_queue
from app.services import sap_pull_service as pulls
from app.services.sap_pull_service import DEF_TABLE, RUN_TABLE


def _reconcile_orphaned_runs() -> int:
    """Any run left 'running' by a restart is marked failed. Called at startup."""
    try:
        eng = get_data_engine()
        with eng.begin() as c:
            res = c.execute(text(f"""
                UPDATE {RUN_TABLE}
                SET STATUS='failed', MESSAGE='run interrupted — server restarted',
                    COMPLETED_AT={ist_time.db_now(STEP1)}
                WHERE STATUS='running'
            """))
        n = res.rowcount or 0
        if n:
            logger.warning(f"[sap-sched] reconciled {n} orphaned run(s) → failed")
        return n
    except Exception as e:
        logger.warning(f"[sap-sched] reconcile skipped: {e}")
        return 0


PULL_WAIT_SECONDS = 600          # Run now answers with the result; after this the page is told it goes on


class SapSchedulerService:
    def __init__(self, interval_seconds: int = 30, max_parallel: int = 1) -> None:
        self._interval = interval_seconds
        self._max_parallel = max_parallel
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._executor: Optional[ThreadPoolExecutor] = None
        self._active: set = set()
        self._active_lock = threading.Lock()
        self._last_tick: Optional[datetime] = None
        self._started = False
        self._timed = True

    # ── Lifecycle ────────────────────────────────────────────────────────────
    def start(self, timed: bool = True) -> None:
        """timed=False (SCHEDULERS_ENABLED off): worker pool only, for Pull
        now. No timed loop, and no start-up clean-up — that would mark pulls
        another server is running as failed."""
        with self._lock:
            if self._started:
                return
            try:
                pulls.ensure_pull_tables()
                if timed:
                    _reconcile_orphaned_runs()
            except Exception as e:
                logger.warning(f"[sap-sched] ensure tables failed: {e}")
            self._executor = ThreadPoolExecutor(
                max_workers=self._max_parallel, thread_name_prefix="SapPull")
            self._started = True
            self._timed = timed
            if timed:
                self._running = True
                self._thread = threading.Thread(
                    target=self._loop, name="SapScheduler", daemon=True)
                self._thread.start()
        logger.info(f"[sap-sched] started — timed={timed}, interval={self._interval}s, "
                    f"max_parallel={self._max_parallel}")

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._started = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=10.0)
        if self._executor:
            self._executor.shutdown(wait=False)
        logger.info("[sap-sched] stopped")

    def set_timed(self, timed: bool) -> None:
        """Turn the timed loop on or off live (Settings → Snowflake). The worker
        pool stays, so Pull now keeps working. No orphaned-run clean-up here:
        another server may be running those pulls."""
        if not self._started:
            self.start(timed=False)
        old = None
        with self._lock:
            if timed and not self._running:
                self._running = True
                # A loop still finishing its last tick picks up again by itself.
                if not (self._thread and self._thread.is_alive()):
                    self._thread = threading.Thread(
                        target=self._loop, name="SapScheduler", daemon=True)
                    self._thread.start()
            elif not timed and self._running:
                self._running = False
                old = self._thread
            self._timed = timed
        if old and old.is_alive():
            old.join(timeout=10.0)
        logger.info(f"[sap-sched] timed={'on' if timed else 'off'}")

    @property
    def status(self) -> Dict[str, Any]:
        own = self.own_status()
        if not process_role.hands_over():
            return own
        return {**job_queue.timer_status("sap", own), "active_pull_ids": job_queue.open_refs("SAP_PULL")[0]}

    def own_status(self) -> Dict[str, Any]:
        with self._active_lock:
            active = list(self._active)
        return {
            "running": self._running,
            "timed": self._timed,
            "interval_seconds": self._interval,
            "max_parallel": self._max_parallel,
            "active_pull_ids": active,
            "last_tick": self._last_tick.isoformat() if self._last_tick else None,
        }

    # ── Internals ────────────────────────────────────────────────────────────
    def _loop(self) -> None:
        self._sleep_interruptible(self._interval)
        while self._running:
            try:
                self._tick()
            except Exception as e:
                logger.warning(f"[sap-sched] tick error: {e}")
            self._sleep_interruptible(self._interval)

    def _sleep_interruptible(self, seconds: int) -> None:
        elapsed = 0
        while self._running and elapsed < seconds:
            time.sleep(min(5, seconds - elapsed))
            elapsed += 5

    def _tick(self) -> None:
        self._last_tick = datetime.now()
        for pull in self._claim_due():
            self._submit(pull)

    def _claim_due(self) -> List[Dict[str, Any]]:
        eng = get_data_engine()
        claimed: List[Dict[str, Any]] = []
        # Use ONE app clock for the due-check, compute_next_run, and the advance
        # guard. Mixing the DB's UTC clock with compute's app clock
        # caused a schedule to re-fire every 30s tick for the duration of any
        # clock skew between the two boxes (the "runs 8 times" bug). Schedules
        # are IST wall time (the UI says "Time (IST)").
        now = now_ist()
        with eng.connect() as conn:
            candidates = conn.execute(text(f"""
                SELECT PULL_ID, SCHEDULE_CONFIG FROM {DEF_TABLE}
                WHERE TRIGGER_TYPE='schedule' AND ENABLED=1
                  AND NEXT_RUN_AT IS NOT NULL AND NEXT_RUN_AT <= :now
            """), {"now": now}).fetchall()
        for pid, sched_json in candidates:
            try:
                cfg = json.loads(sched_json or "{}")
            except Exception:
                cfg = {}
            next_run = compute_next_run(cfg, now=now)
            with eng.begin() as conn:
                res = conn.execute(text(f"""
                    UPDATE {DEF_TABLE}
                    SET NEXT_RUN_AT=:nr, UPDATED_AT={ist_time.db_now(STEP1)}
                    WHERE PULL_ID=:pid AND TRIGGER_TYPE='schedule' AND ENABLED=1
                      AND NEXT_RUN_AT <= :now
                """), {"nr": next_run, "pid": pid, "now": now})
            if res.rowcount == 1:
                row = pulls.get_pull(pid)
                if row:
                    claimed.append(row)
        return claimed

    # ── Run now ──────────────────────────────────────────────────────────────
    def pull_now(self, pull_id: int, user: Optional[str]) -> Dict[str, Any]:
        if not process_role.hands_over():
            return pulls.run_now(pull_id, user=user)
        name = (pulls.get_pull(pull_id) or {}).get("NAME") or f"Pull {pull_id}"
        jid = job_queue.add("SAP_PULL", {"pull_id": int(pull_id), "trigger_source": "manual", "user": user},
                            pull_id, name, user)
        alive = job_queue.server_state()["alive"]
        r = job_queue.wait(jid, PULL_WAIT_SECONDS) if alive else None
        if r and r["RESULT"]:
            return job_queue.unpack(r["RESULT"])
        if r:
            return {"success": False, "error": r["MESSAGE"] or "The pull failed."}
        return {"success": True, "queued": True,
                "message": f"'{name}' is still running. Its result will be in the run list." if alive else
                           f"The jobs process is not running now. '{name}' waits and starts as soon as it is back."}

    def run_queued(self, pull_id: int, trigger_source: str, user: Optional[str]) -> Dict[str, Any]:
        """A pull handed over by the queue, in this thread (the jobs process)."""
        with self._active_lock:
            self._active.add(pull_id)
        try:
            return pulls.run_pull(pull_id, trigger_source, user)
        finally:
            with self._active_lock:
                self._active.discard(pull_id)

    def close_lost(self, pull_id: int) -> None:
        """The jobs process stopped during this pull: its run does not stay on 'running'."""
        with get_data_engine().begin() as c:
            c.execute(text(f"""
                UPDATE {RUN_TABLE} SET STATUS='failed', COMPLETED_AT={ist_time.db_now(STEP1)},
                    MESSAGE='run interrupted — the jobs process stopped'
                WHERE PULL_ID=:p AND STATUS='running'"""), {"p": pull_id})

    def _submit(self, pull: Dict[str, Any]) -> None:
        if process_role.hands_over():
            job_queue.add("SAP_PULL", {"pull_id": int(pull["PULL_ID"]), "trigger_source": "schedule",
                                       "user": pull.get("CREATED_BY")},
                          int(pull["PULL_ID"]), pull.get("NAME") or "", pull.get("CREATED_BY"))
            return
        if not self._executor:
            self._run_guarded(pull)
            return
        self._executor.submit(self._run_guarded, pull)

    def _run_guarded(self, pull: Dict[str, Any]) -> None:
        pid = int(pull["PULL_ID"])
        with self._active_lock:
            if pid in self._active:
                logger.info(f"[sap-sched] pull {pid} already running — skipped")
                return
            self._active.add(pid)
        try:
            pulls.run_pull(pull, "schedule", pull.get("CREATED_BY"))
        except Exception as e:
            logger.error(f"[sap-sched] pull {pid} crashed: {e}")
        finally:
            with self._active_lock:
                self._active.discard(pid)


# Module-level singleton.
sap_scheduler = SapSchedulerService()
