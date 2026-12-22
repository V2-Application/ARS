"""
Background duties — what every ARS server used to do at start and stop.

  * the timed schedulers: Get Data, SAP pulls, Report Generation and the
    Grid Hierarchy period job,
  * the MSA Option Status warm-up (reads the latest Listing & Alloc run as
    soon as it appears),
  * the tempdb cleaner (SHRINKFILE; FREEPROCCACHE above 20 GB),
  * the start-up clean-up that marks every 'running' report run, SAP pull
    and MSA storage job as failed, and the same MSA step at shutdown.

Several ARS servers share one database (prod, developer PCs). The first server
to claim a scheduled job runs it, so a PC without the Snowflake key failed
prod's Get Data loads, and any PC restarting its backend marked prod's running
jobs failed. Only the prod server should do these.

Switch: SCHEDULERS_ENABLED in this server's backend/.env (default true), set
from Settings → Snowflake ("Run scheduled jobs on this server") or by hand.
With it off:
  * nothing timed starts and nothing is cleaned up at start or stop;
  * Report and SAP keep their worker pool, so Run now and after-approve
    reports still run on the server that got the request (never inline on the
    request thread);
  * Get Data Run now runs as before (it starts its own thread).

Second process (JOBS_PROCESS, core/process_role.py, 2026-12-15): with it on, the timers of what moved — Report
Generation, SAP pulls, Get Data — run in the jobs process (part "jobs") with their own start-up clean-up, and
everything else stays in the API process (part "pages"). Switched off there is one part, "all", as before.

No restart needed: a watcher re-reads .env every few seconds and turns the
timed schedulers on or off live (apply()). A live switch never runs the
start-up clean-up — that would mark jobs another server is running as failed.
"""
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from loguru import logger

from app.core import server_env

WATCH_SECONDS = 15

_apply_lock = threading.Lock()
_state: Dict[str, Any] = {"applied": None, "changed_at": None, "why": None}
_part = "all"                # all | pages | jobs — what this process runs of the duties


def _mine(part: str) -> bool:
    return _part in ("all", part)


def host_name() -> str:
    return server_env.host_name()


def env_enabled() -> bool:
    """What this server's .env (or process environment) says now; default on."""
    return server_env.read_bool(server_env.SCHEDULERS_KEY, True)


def applied() -> Optional[bool]:
    """Whether this process runs the timed duties now (None before start-up)."""
    return _state["applied"]


def fail_running_msa_jobs(message: str) -> int:
    """Mark MSA storage jobs left 'running' as failed. Prod only."""
    from app.database.session import SessionLocal
    from app.models.audit import MSAStorageJob
    db = SessionLocal()
    try:
        jobs = db.query(MSAStorageJob).filter(MSAStorageJob.status == 'running').all()
        for job in jobs:
            job.status = 'failed'
            job.error_message = message
            job.completed_at = datetime.utcnow()
        if jobs:
            db.commit()
        return len(jobs)
    finally:
        db.close()


def _mark(enabled: bool, why: str) -> None:
    _state.update(applied=enabled, changed_at=datetime.utcnow(), why=why)


def start_duties(enabled: bool, part: str = "all") -> List[str]:
    """Start what this server (this part of it) should run. Returns the names started."""
    global _part
    _part = part
    started: List[str] = []
    if not enabled:
        logger.warning(
            f"Background duties OFF on this server ({host_name()}): timed schedulers, "
            "tempdb cleaner and start-up job clean-up are skipped (SCHEDULERS_ENABLED=false). "
            "Run now and after-approve reports still run here.")
    elif _mine("pages"):
        try:
            n = fail_running_msa_jobs('Job interrupted - server was stopped while job was running')
            if n:
                logger.warning(f"Found {n} hanging jobs from previous server run, marked as failed")
        except Exception as e:
            logger.warning(f"Could not clean up hanging jobs: {e}")

        try:
            from app.services.tempdb_cleanup_service import tempdb_cleaner
            tempdb_cleaner.start()
            started.append("tempdb_cleaner")
            logger.info("✅ TempDB cleanup service started")
        except Exception as e:
            logger.warning(f"TempDB cleanup service failed to start: {e}")

    if _mine("jobs"):
        started += _start_report_and_sap(enabled)
    _mark(enabled, "start-up")
    if not enabled:
        return started
    if _mine("jobs"):
        started += _start_get_data()
    if _mine("pages"):
        started += _start_page_timers()
    return started


def _start_report_and_sap(enabled: bool) -> List[str]:
    started: List[str] = []
    # Report Generation (time-based + event-triggered reports). Off: worker pool only.
    try:
        from app.services.report_scheduler_service import report_scheduler
        report_scheduler.start(timed=enabled)
        started.append("report_scheduler" if enabled else "report_workers")
        logger.info("✅ Report scheduler started" if enabled else "Report workers ready (no timed reports)")
    except Exception as e:
        logger.warning(f"Report scheduler failed to start: {e}")

    # SAP pulls (time-based SAP → SQL data pulls). Off: worker pool only.
    try:
        from app.services.sap_scheduler_service import sap_scheduler
        sap_scheduler.start(timed=enabled)
        started.append("sap_scheduler" if enabled else "sap_workers")
        logger.info("✅ SAP pull scheduler started" if enabled else "SAP pull workers ready (no timed pulls)")
    except Exception as e:
        logger.warning(f"SAP pull scheduler failed to start: {e}")
    return started


def _start_get_data() -> List[str]:
    started: List[str] = []
    # Get Data (Snowflake → local SQL sync jobs, IST schedules)
    try:
        from app.services.get_data_scheduler import get_data_scheduler
        get_data_scheduler.start()
        started.append("get_data_scheduler")
        logger.info("✅ Get Data scheduler started")
    except Exception as e:
        logger.warning(f"Get Data scheduler failed to start: {e}")
    return started


def _start_page_timers() -> List[str]:
    started: List[str] = []
    # Idle sign-out backstop: close sessions not seen for 2 h (SEC_IDLE_LOGOUT)
    try:
        from app.services.session_policy import session_sweeper
        session_sweeper.start()
        started.append("session_sweeper")
    except Exception as e:
        logger.warning(f"Session sweeper failed to start: {e}")

    # History archive: nightly history → archive move (HIST_ARCHIVE_ON + each table's row)
    try:
        from app.services.history_archive import history_archiver
        history_archiver.start()
        started.append("history_archiver")
    except Exception as e:
        logger.warning(f"History archiver failed to start: {e}")

    # Grid Hierarchy period job (dated changes: start on From date, old value
    # back after To date) — every 5 min
    try:
        from app.services.grid_hierarchy_report import grid_hierarchy_scheduler
        grid_hierarchy_scheduler.start()
        started.append("grid_hierarchy_scheduler")
        logger.info("✅ Grid Hierarchy period job started")
    except Exception as e:
        logger.warning(f"Grid Hierarchy period job failed to start: {e}")

    # Reports › MSA Option Status: read the latest Listing & Alloc run as soon as it appears
    # (one-row check every 2 min), so its first viewer does not wait ~30 s
    try:
        from app.services.msa_option_status import warmer
        warmer.start()
        started.append("msa_option_status_warmer")
        logger.info("✅ MSA Option Status warm-up started")
    except Exception as e:
        logger.warning(f"MSA Option Status warm-up failed to start: {e}")

    return started


def stop_duties(enabled: Optional[bool] = None) -> None:
    """Stop everything start_duties() / apply() may have started. Stopping a
    scheduler that never started is a no-op. The shutdown MSA clean-up runs
    only when this server runs the duties (`enabled`, default: as applied)."""
    if enabled is None:
        enabled = bool(applied())
    for mod, name in (
        ("app.services.grid_hierarchy_report", "grid_hierarchy_scheduler"),
        ("app.services.msa_option_status", "warmer"),
        ("app.services.tempdb_cleanup_service", "tempdb_cleaner"),
        ("app.services.report_scheduler_service", "report_scheduler"),
        ("app.services.sap_scheduler_service", "sap_scheduler"),
        ("app.services.get_data_scheduler", "get_data_scheduler"),
        ("app.services.session_policy", "session_sweeper"),
        ("app.services.history_archive", "history_archiver"),
    ):
        try:
            getattr(__import__(mod, fromlist=[name]), name).stop()
        except Exception:
            pass

    if not enabled or not _mine("pages"):
        return
    # Mark any currently running job as interrupted
    try:
        n = fail_running_msa_jobs('Job interrupted - server shutdown')
        if n:
            logger.warning(f"Found {n} running jobs at shutdown, marked as failed")
    except Exception as e:
        logger.warning(f"Could not mark running jobs as failed: {e}")


# ── Live switch (Settings → Snowflake, or a hand edit of .env) ──────────────
def _each(step: str, fn) -> None:
    try:
        fn()
    except Exception as e:
        logger.warning(f"[duties] {step} failed: {e}")


def _start_timed() -> None:
    from app.services.get_data_scheduler import get_data_scheduler
    from app.services.grid_hierarchy_report import grid_hierarchy_scheduler
    from app.services.report_scheduler_service import report_scheduler
    from app.services.sap_scheduler_service import sap_scheduler
    from app.services.tempdb_cleanup_service import tempdb_cleaner
    if _mine("jobs"):
        _each("report timed on", lambda: report_scheduler.set_timed(True))
        _each("SAP timed on", lambda: sap_scheduler.set_timed(True))
        _each("Get Data scheduler start", get_data_scheduler.start)
    if not _mine("pages"):
        return
    _each("tempdb cleaner start", tempdb_cleaner.start)
    _each("Grid Hierarchy period job start", grid_hierarchy_scheduler.start)
    from app.services.msa_option_status import warmer
    _each("MSA Option Status warm-up start", warmer.start)
    from app.services.session_policy import session_sweeper
    _each("session sweeper start", session_sweeper.start)
    from app.services.history_archive import history_archiver
    _each("history archiver start", history_archiver.start)


def _stop_timed() -> None:
    """Stop the timed loops only. Runs already going finish on their own; the
    Report / SAP worker pools stay for Run now."""
    from app.services.get_data_scheduler import get_data_scheduler
    from app.services.grid_hierarchy_report import grid_hierarchy_scheduler
    from app.services.report_scheduler_service import report_scheduler
    from app.services.sap_scheduler_service import sap_scheduler
    from app.services.tempdb_cleanup_service import tempdb_cleaner
    if _mine("jobs"):
        _each("Get Data scheduler stop", get_data_scheduler.stop)
        _each("report timed off", lambda: report_scheduler.set_timed(False))
        _each("SAP timed off", lambda: sap_scheduler.set_timed(False))
    if not _mine("pages"):
        return
    _each("Grid Hierarchy period job stop", grid_hierarchy_scheduler.stop)
    from app.services.msa_option_status import warmer
    _each("MSA Option Status warm-up stop", warmer.stop)
    from app.services.session_policy import session_sweeper
    _each("session sweeper stop", session_sweeper.stop)
    from app.services.history_archive import history_archiver
    _each("history archiver stop", history_archiver.stop)
    _each("tempdb cleaner stop", tempdb_cleaner.stop)


def apply(enabled: bool, why: str) -> bool:
    """Turn this server's timed duties on or off without a restart. Returns
    True when something changed. Never runs the start-up / shutdown job
    clean-up."""
    with _apply_lock:
        if applied() is None or applied() == enabled:
            return False
        (_start_timed if enabled else _stop_timed)()
        _mark(enabled, why)
    logger.warning(f"Background duties {'ON' if enabled else 'OFF'} on this server "
                   f"({host_name()}) — {why}")
    return True


class _EnvWatcher:
    """Re-reads SCHEDULERS_ENABLED from .env every WATCH_SECONDS and applies a
    change. Runs in every uvicorn worker, so all of them follow the file."""

    def __init__(self) -> None:
        self._running = False
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="DutiesEnvWatch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)

    def check(self) -> bool:
        want = env_enabled()
        if applied() is not None and want != applied():
            return apply(want, "SCHEDULERS_ENABLED changed in .env")
        return False

    def _loop(self) -> None:
        while self._running:
            end = time.time() + WATCH_SECONDS
            while self._running and time.time() < end:
                time.sleep(1)
            if not self._running:
                break
            try:
                self.check()
            except Exception as e:
                logger.warning(f"[duties] .env check failed: {e}")


env_watcher = _EnvWatcher()

