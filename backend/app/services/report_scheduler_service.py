"""
Report Scheduler Service
========================
Background daemon that fires report runs three ways:
  1. schedule — time-based (daily / weekly / every N hours)
  2. event    — a process completed (listing approve, pend-alc approve, MSA calc)
  3. manual   — run_now() from the API

Mirrors the tempdb_cleaner singleton/thread pattern in tempdb_cleanup_service.py.

Concurrency model:
  * One daemon thread ticks every `interval` seconds and claims DUE schedule
    reports with an ATOMIC `UPDATE ... WHERE NEXT_RUN_AT <= now` — so even with
    4 uvicorn workers (4 threads) only one wins each schedule per tick.
  * A ThreadPoolExecutor(max_parallel) runs the claimed reports. Excess runs
    queue for a free slot (FIFO) — this throttles heavy stored procs.
  * A report already running is SKIPPED (logged as a 'skipped' run) rather than
    stacked, so a slow proc never piles up.

Event firing is background: emit_event() submits matching reports to the same
pool and returns immediately, so approving a listing is never blocked.

Times are India Standard Time (app.core.ist_time.now_ist — fixed UTC+05:30, the
same wall clock as SQL Server SYSDATETIME() on HOPC866), so schedule times, run
start/end, and session codes all match the IST clock the user sees. Schedules
are read as IST even if the app server's own clock is set to another zone.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.core import process_role
from app.core.config import get_settings
from app.core.ist_time import now_ist
from app.database.session import get_data_engine
from app.services import job_queue
from app.services.report_engine import (
    REPORTS_TABLE, RUNS_TABLE, run_report, make_session_code,
)

settings = get_settings()

# Reports execute in a SEPARATE OS process (app.services.report_worker) so heavy
# generation never holds the API worker's GIL. These locate the worker's cwd and
# where its stdout/stderr log lands.
_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_WORKER_LOG_DIR = os.path.join(_BACKEND_ROOT, "logs", "report_workers")


def _safe(name: str) -> str:
    """Sanitise a session code for use as a log filename."""
    return "".join(c if (c.isalnum() or c in "._-") else "_" for c in str(name))[:120] or "run"


# Launch worker processes DETACHED from the parent's console. Without this, a
# terminal CTRL_C/CTRL_BREAK aimed at the API process (e.g. the shell that
# started uvicorn closing) propagates to the worker and kills it mid-run
# (observed: worker exited 0xC000013A = CONTROL_C_EXIT). A new process group +
# no-window console makes the worker's lifetime independent of the parent's
# console. proc.terminate() still works for cancel (it's a direct TerminateProcess).
_WORKER_POPEN_KWARGS: Dict[str, Any] = {}
if os.name == "nt":
    _WORKER_POPEN_KWARGS["creationflags"] = (
        subprocess.CREATE_NEW_PROCESS_GROUP
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )
else:  # POSIX: detach from the controlling terminal's session/signal group
    _WORKER_POPEN_KWARGS["start_new_session"] = True

EVENT_LISTING_APPROVED = "listing.approved"
EVENT_PENDALC_APPROVED = "pendalc.approved"
EVENT_MSA_COMPLETED = "msa.completed"
KNOWN_EVENTS = {EVENT_LISTING_APPROVED, EVENT_PENDALC_APPROVED,
                EVENT_MSA_COMPLETED}


# ── Self-healing DDL ────────────────────────────────────────────────────────
def ensure_report_tables() -> None:
    """Create ARS_REPORTS + ARS_REPORT_RUNS if missing. Idempotent."""
    engine = get_data_engine()
    with engine.begin() as conn:
        conn.execute(text(f"""
            IF OBJECT_ID('dbo.{REPORTS_TABLE}','U') IS NULL
            CREATE TABLE dbo.{REPORTS_TABLE} (
                REPORT_ID        INT IDENTITY(1,1) PRIMARY KEY,
                NAME             NVARCHAR(200)  NOT NULL,
                DESCRIPTION      NVARCHAR(500)  NULL,
                STEPS            NVARCHAR(MAX)  NOT NULL,
                OUTPUT_TYPE      NVARCHAR(20)   NOT NULL DEFAULT 'folder',
                BASE_DIR         NVARCHAR(400)  NULL,
                FILE_FORMAT      NVARCHAR(10)   NOT NULL DEFAULT 'csv',
                SNOWFLAKE_CONFIG NVARCHAR(MAX)  NULL,
                SPLIT_CONFIG     NVARCHAR(MAX)  NULL,
                EMAIL_CONFIG     NVARCHAR(MAX)  NULL,
                WHATSAPP_CONFIG  NVARCHAR(MAX)  NULL,
                SMS_CONFIG       NVARCHAR(MAX)  NULL,
                FOLDER_PER_RUN   BIT            NOT NULL DEFAULT 1,
                TRIGGER_TYPE     NVARCHAR(20)   NOT NULL DEFAULT 'manual',
                SCHEDULE_CONFIG  NVARCHAR(MAX)  NULL,
                TRIGGER_EVENT    NVARCHAR(50)   NULL,
                ENABLED          BIT            NOT NULL DEFAULT 1,
                NEXT_RUN_AT      DATETIME       NULL,
                LAST_RUN_AT      DATETIME       NULL,
                LAST_STATUS      NVARCHAR(20)   NULL,
                CREATED_BY       NVARCHAR(100)  NULL,
                CREATED_AT       DATETIME       NOT NULL DEFAULT SYSDATETIME(),
                UPDATED_AT       DATETIME       NOT NULL DEFAULT SYSDATETIME()
            )
        """))
        # Self-heal: add columns to tables created before they existed.
        conn.execute(text(f"""
            IF COL_LENGTH('dbo.{REPORTS_TABLE}','SPLIT_CONFIG') IS NULL
            ALTER TABLE dbo.{REPORTS_TABLE} ADD SPLIT_CONFIG NVARCHAR(MAX) NULL
        """))
        conn.execute(text(f"""
            IF COL_LENGTH('dbo.{REPORTS_TABLE}','EMAIL_CONFIG') IS NULL
            ALTER TABLE dbo.{REPORTS_TABLE} ADD EMAIL_CONFIG NVARCHAR(MAX) NULL
        """))
        conn.execute(text(f"""
            IF COL_LENGTH('dbo.{REPORTS_TABLE}','FOLDER_PER_RUN') IS NULL
            ALTER TABLE dbo.{REPORTS_TABLE} ADD FOLDER_PER_RUN BIT NOT NULL DEFAULT 1
        """))
        conn.execute(text(f"""
            IF COL_LENGTH('dbo.{REPORTS_TABLE}','WHATSAPP_CONFIG') IS NULL
            ALTER TABLE dbo.{REPORTS_TABLE} ADD WHATSAPP_CONFIG NVARCHAR(MAX) NULL
        """))
        conn.execute(text(f"""
            IF COL_LENGTH('dbo.{REPORTS_TABLE}','SMS_CONFIG') IS NULL
            ALTER TABLE dbo.{REPORTS_TABLE} ADD SMS_CONFIG NVARCHAR(MAX) NULL
        """))
        conn.execute(text(f"""
            IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_{REPORTS_TABLE}_due')
            CREATE INDEX IX_{REPORTS_TABLE}_due
                ON dbo.{REPORTS_TABLE} (TRIGGER_TYPE, ENABLED, NEXT_RUN_AT)
        """))
        conn.execute(text(f"""
            IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_{REPORTS_TABLE}_event')
            CREATE INDEX IX_{REPORTS_TABLE}_event
                ON dbo.{REPORTS_TABLE} (TRIGGER_EVENT, ENABLED)
        """))
        conn.execute(text(f"""
            IF OBJECT_ID('dbo.{RUNS_TABLE}','U') IS NULL
            CREATE TABLE dbo.{RUNS_TABLE} (
                RUN_ID         BIGINT IDENTITY(1,1) PRIMARY KEY,
                REPORT_ID      INT            NOT NULL,
                SESSION_CODE   NVARCHAR(80)   NOT NULL,
                TRIGGER_SOURCE NVARCHAR(40)   NOT NULL,
                STATUS         NVARCHAR(20)   NOT NULL DEFAULT 'pending',
                EXPORT_DIR     NVARCHAR(500)  NULL,
                FILES          NVARCHAR(MAX)  NULL,
                ERRORS         NVARCHAR(MAX)  NULL,
                ROW_COUNT      INT            NULL,
                STARTED_AT     DATETIME       NULL,
                COMPLETED_AT   DATETIME       NULL,
                DURATION_MS    INT            NULL,
                CREATED_AT     DATETIME       NOT NULL DEFAULT SYSDATETIME(),
                CREATED_BY     NVARCHAR(100)  NULL
            )
        """))
        conn.execute(text(f"""
            IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_{RUNS_TABLE}_report')
            CREATE INDEX IX_{RUNS_TABLE}_report
                ON dbo.{RUNS_TABLE} (REPORT_ID, CREATED_AT DESC)
        """))


def _parse_times(cfg: Dict[str, Any]) -> List[tuple]:
    """Return a list of (hour, minute) — supports multiple times per day.

    Accepts cfg['times'] = ['07:00','15:00'] or a single cfg['time'].
    """
    raw = cfg.get("times")
    if not raw:
        raw = [cfg.get("time", "07:00")]
    out = []
    for t in raw:
        try:
            hh, mm = (int(x) for x in str(t).split(":")[:2])
            out.append((hh % 24, mm % 60))
        except Exception:
            continue
    return out or [(7, 0)]


def _month_day(year: int, month0: int, day: int) -> datetime:
    """Date for `day` of the month `month0` months after (year, month0 base),
    clamping day to the month length (e.g. 31 → 30/28)."""
    import calendar
    total = month0
    y = year + total // 12
    m = total % 12 + 1
    d = min(max(1, day), calendar.monthrange(y, m)[1])
    return datetime(y, m, d)


def reconcile_orphaned_runs() -> int:
    """Mark any run still 'running' as failed — it was interrupted by a restart.

    A run is only ever 'running' while its process is executing it; if the
    server restarts mid-run, that row is orphaned and would otherwise show
    'running' forever. Called once at scheduler startup. Returns the count.
    """
    engine = get_data_engine()
    with engine.begin() as conn:
        res = conn.execute(text(f"""
            UPDATE {RUNS_TABLE}
            SET STATUS='failed',
                ERRORS='[{{"step":"server","error":"run interrupted — server restarted"}}]',
                COMPLETED_AT=SYSDATETIME()
            WHERE STATUS='running'
        """))
        # A report whose LAST_STATUS got stuck at 'running' is stale too.
        conn.execute(text(f"""
            UPDATE {REPORTS_TABLE} SET LAST_STATUS='failed'
            WHERE LAST_STATUS='running'
        """))
    n = res.rowcount or 0
    if n:
        logger.warning(f"[report-sched] reconciled {n} orphaned 'running' run(s) → failed")
    return n


def recompute_all_schedules() -> int:
    """Re-base every enabled schedule's NEXT_RUN_AT using the current IST clock.
    Run once at startup so schedule times are interpreted as IST (not UTC) —
    prevents a stale UTC-based next-run time from misfiring after the timezone
    change. Returns how many schedules were re-based."""
    engine = get_data_engine()
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT REPORT_ID, SCHEDULE_CONFIG FROM {REPORTS_TABLE}
            WHERE TRIGGER_TYPE='schedule' AND ENABLED=1
        """)).fetchall()
    n = 0
    for rid, sched_json in rows:
        try:
            cfg = json.loads(sched_json or "{}")
        except Exception:
            cfg = {}
        try:
            nr = compute_next_run(cfg)
            with engine.begin() as conn:
                conn.execute(text(f"""
                    UPDATE {REPORTS_TABLE} SET NEXT_RUN_AT = :nr WHERE REPORT_ID = :rid
                """), {"nr": nr, "rid": rid})
            n += 1
        except Exception as e:
            logger.warning(f"[report-sched] recompute schedule {rid} failed: {e}")
    if n:
        logger.info(f"[report-sched] re-based {n} schedule(s) to local time")
    return n


def _plain_errors(errors: Optional[str], status: str) -> str:
    """ARS_REPORT_RUNS.ERRORS (JSON: [{step, name, error}]) as one line people can read."""
    try:
        said = "; ".join(f"{e['name']}: {e['error']}" if e.get("name") else str(e["error"]) for e in json.loads(errors or "[]"))
    except (ValueError, TypeError, KeyError, AttributeError):
        said = str(errors or "")
    said = said or f"The report ended as {status}."
    return (said[0].upper() + said[1:])[:1000]


def compute_next_run(cfg: Dict[str, Any],
                     now: Optional[datetime] = None) -> Optional[datetime]:
    """Next fire time (IST wall time, naive) from a schedule config dict.

    freq: once | daily | weekly | monthly | every_n_hours.
      once    -> cfg['datetime'] (ISO); returns None once it's in the past
                 (so a one-time report never repeats).
      daily   -> cfg['times'] (one or many HH:MM per day).
      weekly  -> cfg['weekday'] (0=Mon) + cfg['times'].
      monthly -> cfg['day'] (1-31, clamped) + cfg['times'].
      every_n_hours -> cfg['every_n_hours'].
    Returns the earliest upcoming time strictly after `now`, or None.
    """
    now = now or now_ist()
    freq = str(cfg.get("freq", "daily")).lower()

    if freq == "once":
        dt_str = cfg.get("datetime")
        if not dt_str:
            return None
        try:
            dt = datetime.fromisoformat(str(dt_str))
        except Exception:
            return None
        return dt if dt > now else None

    # Branch STRICTLY on freq. The report form saves EVERY field (so a "daily"
    # schedule still carries a leftover every_n_hours/start/end), so we must not
    # let the mere presence of every_n_hours hijack a daily/weekly/monthly job.
    if freq in ("hourly", "every_n_hours"):
        n = max(1, int(cfg.get("every_n_hours", 1)))
        start, end = cfg.get("start"), cfg.get("end")
        if not start or not end:
            # No window → fire continuously every N hours.
            return now + timedelta(hours=n)
        # Windowed: only between start..end each day, stepping N hours from start.
        def _hm(s, dflt):
            try:
                hh, mm = (int(x) for x in str(s).split(":")[:2])
                return hh % 24, mm % 60
            except Exception:
                return dflt
        sh, sm = _hm(start, (0, 0))
        eh, em = _hm(end, (23, 59))
        win: List[datetime] = []
        for d in (0, 1):
            day = now + timedelta(days=d)
            t = day.replace(hour=sh, minute=sm, second=0, microsecond=0)
            end_dt = day.replace(hour=eh, minute=em, second=0, microsecond=0)
            guard = 0
            while t <= end_dt and guard < 1000:
                win.append(t)
                t += timedelta(hours=n)
                guard += 1
        upcoming = sorted(c for c in win if c > now)
        return upcoming[0] if upcoming else now + timedelta(hours=n)

    times = _parse_times(cfg)
    candidates: List[datetime] = []

    if freq == "weekly":
        # Support multiple weekdays: cfg['weekdays']=[0,1,2,3,4] (0=Mon). Falls
        # back to a single cfg['weekday'] for older configs.
        wds = cfg.get("weekdays")
        if not wds:
            wds = [int(cfg.get("weekday", 0))]
        wds = sorted({int(w) % 7 for w in wds})
        for wk in (0, 1):
            for wd in wds:
                base = now + timedelta(days=(wd - now.weekday()) % 7 + wk * 7)
                for hh, mm in times:
                    candidates.append(base.replace(hour=hh, minute=mm,
                                                   second=0, microsecond=0))
    elif freq == "monthly":
        # Support multiple dates: cfg['days']=[1,15]. Falls back to cfg['day'].
        days = cfg.get("days")
        if not days:
            days = [int(cfg.get("day", 1))]
        days = sorted({int(d) for d in days})
        month0 = now.month - 1
        for mo in (0, 1, 2):
            for day in days:
                base = _month_day(now.year, month0 + mo, day)
                for hh, mm in times:
                    candidates.append(base.replace(hour=hh, minute=mm,
                                                   second=0, microsecond=0))
    else:  # daily (default)
        for d in (0, 1):
            base = now + timedelta(days=d)
            for hh, mm in times:
                candidates.append(base.replace(hour=hh, minute=mm,
                                               second=0, microsecond=0))

    future = sorted(c for c in candidates if c > now)
    return future[0] if future else now + timedelta(days=1)


class ReportSchedulerService:
    def __init__(self, interval_seconds: int = 30, max_parallel: int = 2) -> None:
        self._interval = interval_seconds
        self._max_parallel = max_parallel
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._executor: Optional[ThreadPoolExecutor] = None
        self._active: set = set()          # report_ids currently running
        self._queued: int = 0              # submitted, waiting for a worker slot
        self._active_lock = threading.Lock()
        self._procs: Dict[int, subprocess.Popen] = {}  # report_id -> worker process
        self._last_tick: Optional[datetime] = None
        self._started = False
        self._timed = True

    # ── Lifecycle ───────────────────────────────────────────────────────────
    def start(self, timed: bool = True) -> None:
        """timed=False (SCHEDULERS_ENABLED off): worker pool only, for Run now
        and events. No timed loop, and no start-up clean-up — that would mark
        runs another server is executing as failed."""
        with self._lock:
            if self._started:
                return
            try:
                ensure_report_tables()
                if timed:
                    reconcile_orphaned_runs()
                    recompute_all_schedules()   # re-base NEXT_RUN_AT to local time
            except Exception as e:
                logger.warning(f"[report-sched] ensure tables failed: {e}")
            self._executor = ThreadPoolExecutor(
                max_workers=self._max_parallel, thread_name_prefix="ReportRun")
            self._started = True
            self._timed = timed
            if timed:
                self._running = True
                self._thread = threading.Thread(
                    target=self._loop, name="ReportScheduler", daemon=True)
                self._thread.start()
        logger.info(f"[report-sched] started — timed={timed}, interval={self._interval}s, "
                    f"max_parallel={self._max_parallel}")

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._started = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=10.0)
        if self._executor:
            self._executor.shutdown(wait=False)
        # Leave running worker PROCESSES alone — they're independent of this
        # process and will finalize their own run rows. reconcile_orphaned_runs()
        # on next startup cleans up any that die with the machine.
        logger.info("[report-sched] stopped")

    def set_timed(self, timed: bool) -> None:
        """Turn the timed loop on or off live (Settings → Snowflake). The worker
        pool stays, so Run now keeps working. No orphaned-run clean-up here:
        another server may be running those reports."""
        if not self._started:
            self.start(timed=False)
        old = None
        with self._lock:
            if timed and not self._running:
                self._running = True
                # A loop still finishing its last tick picks up again by itself.
                if not (self._thread and self._thread.is_alive()):
                    self._thread = threading.Thread(
                        target=self._loop, name="ReportScheduler", daemon=True)
                    self._thread.start()
            elif not timed and self._running:
                self._running = False
                old = self._thread
            self._timed = timed
        if old and old.is_alive():
            old.join(timeout=10.0)
        logger.info(f"[report-sched] timed={'on' if timed else 'off'}")

    # ── Public triggers ──────────────────────────────────────────────────────
    def run_now(self, report_id: int, user: Optional[str] = None,
                param_overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Queue a manual run. Returns immediately; status shows in run history.

        `param_overrides` lets the caller tweak stored-proc / query parameters for
        THIS run only, without editing the saved report. Shape (both accepted):
          * flat   {"WERKS": "HB05", "MAJ_CAT": "M_JEANS,L_JEANS"} — applied to
            every step that already declares that parameter.
          * by-step {"0": {"WERKS": "HB05"}, "1": {...}} — keyed by step index.
        The saved definition is never mutated; only the in-memory copy handed to
        the worker for this one run.
        """
        report = self._load_report(report_id)
        if not report:
            return {"queued": False, "error": "report not found"}
        if param_overrides:
            # Validate now so a bad shape fails fast with a clear message, but do
            # NOT merge into the snapshot: the worker re-reads the report from the
            # DB and applies the overrides there, so an edit made between queueing
            # and starting is still honoured.
            try:
                self._apply_param_overrides(report, param_overrides)
            except Exception as e:
                return {"queued": False, "error": f"bad parameters: {e}"}
        session_code = make_session_code()
        self._submit(report, "manual", session_code, user,
                     param_overrides=param_overrides)
        return {"queued": True, "session_code": session_code}

    @staticmethod
    def _apply_param_overrides(report: Dict[str, Any],
                               overrides: Dict[str, Any]) -> Dict[str, Any]:
        """Return a COPY of `report` with step params merged from `overrides`.

        A per-step override (keyed by numeric step index) wins over a flat one and
        is scoped to that step. A flat override only touches parameters a step
        already declares (so it never invents 'sql' on a query step or leaks
        WERKS onto a proc that has no such param). Empty-string clears to NULL.
        """
        report = dict(report)
        raw = report.get("STEPS")
        steps = raw if isinstance(raw, list) else json.loads(raw or "[]")
        # split flat vs by-index
        by_index: Dict[int, Dict[str, Any]] = {}
        flat: Dict[str, Any] = {}
        for k, v in overrides.items():
            if isinstance(v, dict):
                try:
                    by_index[int(k)] = v
                except (ValueError, TypeError):
                    continue
            else:
                flat[str(k)] = v
        new_steps = []
        for idx, s in enumerate(steps):
            s = dict(s)
            params = dict(s.get("params") or {})
            merged = dict(flat)
            merged.update(by_index.get(idx, {}))
            for pk, pv in merged.items():
                # flat keys only touch params the step already declares; a
                # by-index override may introduce a new param for that step.
                if pk in params or idx in by_index:
                    params[pk] = None if (pv is None or pv == "") else pv
            s["params"] = params
            new_steps.append(s)
        report["STEPS"] = json.dumps(new_steps)
        return report

    def emit_event(self, event_name: str, session_id: Optional[str] = None,
                   user: Optional[str] = None) -> int:
        """Fire all enabled reports subscribed to this event. Background.

        Returns the number of reports queued. Never raises (safe to call from
        an approve endpoint's hot path).
        """
        try:
            reports = self._load_event_reports(event_name)
        except Exception as e:
            logger.warning(f"[report-sched] emit_event({event_name}) lookup failed: {e}")
            return 0
        queued = 0
        for report in reports:
            # Use the triggering session id as the folder name so the report is
            # tied to the exact process run that fired it.
            session_code = session_id or make_session_code()
            self._submit(report, f"event:{event_name}", session_code, user)
            queued += 1
        if queued:
            logger.info(f"[report-sched] event {event_name} queued {queued} report(s)")
        return queued

    @property
    def status(self) -> Dict[str, Any]:
        """For the Report page: this process's timer and runs; with the second process on, the jobs process's timer
        and the queue's rows."""
        own = self.own_status()
        if not process_role.hands_over():
            return own
        running, waiting = job_queue.open_refs("REPORT_RUN")
        return {**job_queue.timer_status("report", own), "active_report_ids": running,
                "running_count": len(running), "queued_count": len(waiting)}

    def own_status(self) -> Dict[str, Any]:
        with self._active_lock:
            active = list(self._active)
            queued = self._queued
        return {
            "running": self._running,
            "timed": self._timed,
            "interval_seconds": self._interval,
            "max_parallel": self._max_parallel,
            "active_report_ids": active,
            "running_count": len(active),
            "queued_count": queued,
            "last_tick": self._last_tick.isoformat() if self._last_tick else None,
        }

    # ── Internals ─────────────────────────────────────────────────────────────
    def _loop(self) -> None:
        self._sleep_interruptible(self._interval)  # let startup settle
        while self._running:
            try:
                self._tick()
            except Exception as e:
                logger.warning(f"[report-sched] tick error: {e}")
            self._sleep_interruptible(self._interval)

    def _sleep_interruptible(self, seconds: int) -> None:
        elapsed = 0
        while self._running and elapsed < seconds:
            time.sleep(min(5, seconds - elapsed))
            elapsed += 5

    def _tick(self) -> None:
        self._last_tick = datetime.now()
        for report in self._claim_due_schedules():
            self._submit(report, "schedule", make_session_code(), report.get("CREATED_BY"))

    def _claim_due_schedules(self) -> List[Dict[str, Any]]:
        """Atomically claim due schedule reports and advance their NEXT_RUN_AT.

        Claiming = an UPDATE guarded on NEXT_RUN_AT <= now, so concurrent
        workers can't double-claim. Returns the reports this worker won.
        """
        engine = get_data_engine()
        claimed: List[Dict[str, Any]] = []
        # Compare against the APP clock (same clock that computes NEXT_RUN_AT and
        # stamps session codes) so a schedule fires on the wall-clock time the
        # user set, independent of any DB-server clock skew.
        now = now_ist()
        with engine.connect() as conn:
            candidates = conn.execute(text(f"""
                SELECT REPORT_ID, SCHEDULE_CONFIG FROM {REPORTS_TABLE}
                WHERE TRIGGER_TYPE='schedule' AND ENABLED=1
                  AND NEXT_RUN_AT IS NOT NULL
                  AND NEXT_RUN_AT <= :now
            """), {"now": now}).fetchall()

        for rid, sched_json in candidates:
            try:
                cfg = json.loads(sched_json or "{}")
            except Exception:
                cfg = {}
            next_run = compute_next_run(cfg, now=now)
            with engine.begin() as conn:
                res = conn.execute(text(f"""
                    UPDATE {REPORTS_TABLE}
                    SET NEXT_RUN_AT = :nr, UPDATED_AT = :now
                    WHERE REPORT_ID = :rid
                      AND TRIGGER_TYPE='schedule' AND ENABLED=1
                      AND NEXT_RUN_AT <= :now
                """), {"nr": next_run, "rid": rid, "now": now})
            if res.rowcount == 1:
                report = self._load_report(rid)
                if report:
                    claimed.append(report)
        return claimed

    def _submit(self, report: Dict[str, Any], trigger_source: str,
                session_code: str, user: Optional[str],
                param_overrides: Optional[Dict[str, Any]] = None) -> None:
        if process_role.hands_over():
            job_queue.add("REPORT_RUN", {"report_id": int(report["REPORT_ID"]), "trigger_source": trigger_source,
                                         "session_code": session_code, "user": user, "param_overrides": param_overrides},
                          int(report["REPORT_ID"]), report.get("NAME") or f"Report {report['REPORT_ID']}", user)
            return
        if not self._executor:
            # Scheduler not started (e.g. unit test) — run inline.
            self._run_guarded(report, trigger_source, session_code, user,
                              param_overrides)
            return
        with self._active_lock:
            self._queued += 1
        self._executor.submit(
            self._run_guarded, report, trigger_source, session_code, user,
            param_overrides)

    # ── the jobs process ────────────────────────────────────────────────────
    def run_queued(self, report_id: int, trigger_source: str, session_code: str, user: Optional[str],
                   param_overrides: Optional[Dict[str, Any]] = None) -> tuple:
        """Run a report handed over by the queue, in this thread. Returns (the run's status, what went wrong)."""
        report = self._load_report(report_id)
        if not report:
            return "failed", "The report was deleted before it started."
        self._run_guarded(report, trigger_source, session_code, user, param_overrides)
        with get_data_engine().connect() as conn:
            r = conn.execute(text(f"""
                SELECT TOP (1) STATUS, ERRORS FROM {RUNS_TABLE}
                WHERE REPORT_ID=:rid AND SESSION_CODE=:sc ORDER BY RUN_ID DESC
            """), {"rid": report_id, "sc": session_code}).fetchone()
        if not r:
            return "failed", "The report left no run."
        return r[0], "" if r[0] == "completed" else _plain_errors(r[1], r[0])

    def close_lost(self, report_id: int, session_code: str) -> None:
        """The jobs process stopped during this run: its row does not stay on 'running'."""
        with get_data_engine().begin() as conn:
            conn.execute(text(f"""
                UPDATE {RUNS_TABLE} SET STATUS='failed', COMPLETED_AT=SYSDATETIME(),
                    ERRORS='[{{"step":"server","error":"run interrupted — the jobs process stopped"}}]'
                WHERE REPORT_ID=:rid AND SESSION_CODE=:sc AND STATUS='running'
            """), {"rid": report_id, "sc": session_code})
            conn.execute(text(f"UPDATE {REPORTS_TABLE} SET LAST_STATUS='failed' "
                              "WHERE REPORT_ID=:rid AND LAST_STATUS='running'"), {"rid": report_id})

    def _run_guarded(self, report: Dict[str, Any], trigger_source: str,
                     session_code: str, user: Optional[str],
                     param_overrides: Optional[Dict[str, Any]] = None) -> None:
        rid = int(report["REPORT_ID"])
        with self._active_lock:
            if self._queued > 0:
                self._queued -= 1   # left the queue, a worker picked it up
            if rid in self._active:
                self._record_skip(rid, session_code, trigger_source, user)
                logger.info(f"[report-sched] report {rid} already running — skipped")
                return
            self._active.add(rid)

        payload_path: Optional[str] = None
        logf = None
        try:
            # Execute the report in a SEPARATE process so its heavy CPU work
            # (pandas / CSV writing) never holds the API worker's GIL — the web
            # UI stays responsive while the report generates.
            payload = {"report": report, "trigger_source": trigger_source,
                       "session_code": session_code, "user": user,
                       "param_overrides": param_overrides}
            fd, payload_path = tempfile.mkstemp(prefix="arsrpt_", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, default=str)

            os.makedirs(_WORKER_LOG_DIR, exist_ok=True)
            log_path = os.path.join(
                _WORKER_LOG_DIR, f"{_safe(session_code)}.log")
            logf = open(log_path, "w", encoding="utf-8")

            proc = subprocess.Popen(
                [sys.executable, "-m", "app.services.report_worker", payload_path],
                cwd=_BACKEND_ROOT, env=os.environ.copy(),
                stdout=logf, stderr=subprocess.STDOUT,
                **_WORKER_POPEN_KWARGS,   # detach from parent console (survive CTRL_C)
            )
            with self._active_lock:
                self._procs[rid] = proc
            logger.info(f"[report-sched] report {rid} -> worker pid={proc.pid} "
                        f"(session={session_code}, log={log_path})")

            rc = proc.wait()          # blocks THIS supervisor thread only (GIL free)
            if rc != 0:
                # Worker died before finalizing (crash / OOM / terminated). Its
                # run row (if any) is stuck 'running' — reconcile it unless a
                # cancel already marked it. rc<0 (POSIX signal) or the Windows
                # terminate code both land here.
                self._reconcile_dead_worker(rid, session_code, rc)
        except Exception as e:
            logger.error(f"[report-sched] report {rid} worker launch failed: {e}")
            self._reconcile_dead_worker(rid, session_code, -1)
        finally:
            if logf:
                try:
                    logf.close()
                except Exception:
                    pass
            with self._active_lock:
                self._procs.pop(rid, None)
                self._active.discard(rid)
            if payload_path:
                try:
                    os.remove(payload_path)
                except OSError:
                    pass

    def cancel_running(self, report_id: int) -> bool:
        """Terminate the worker process for a report and mark its run cancelled.
        Returns True if a live worker was found and signalled."""
        if process_role.hands_over():               # the worker belongs to the jobs process: it is told
            return job_queue.cancel("REPORT_RUN", report_id, "a user") is not None
        return self.cancel_here(report_id)

    def cancel_here(self, report_id: int) -> bool:
        with self._active_lock:
            proc = self._procs.get(report_id)
        # Mark the run cancelled FIRST so the reconcile-on-exit path doesn't flip
        # it to 'failed' when the worker dies from our terminate().
        try:
            engine = get_data_engine()
            with engine.begin() as conn:
                conn.execute(text(f"""
                    UPDATE {RUNS_TABLE}
                    SET STATUS='cancelled',
                        ERRORS='[{{"step":"cancel","error":"cancelled by user"}}]',
                        COMPLETED_AT=SYSDATETIME()
                    WHERE REPORT_ID=:rid AND STATUS='running'
                """), {"rid": report_id})
        except Exception as e:
            logger.warning(f"[report-sched] cancel mark failed for {report_id}: {e}")
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                logger.info(f"[report-sched] terminated worker pid={proc.pid} for report {report_id}")
                return True
            except Exception as e:
                logger.warning(f"[report-sched] terminate failed for {report_id}: {e}")
        return False

    def _reconcile_dead_worker(self, report_id: int, session_code: str, rc: int) -> None:
        """A worker exited non-zero without finalizing its run row. Mark that
        run 'failed' (unless a cancel already set it 'cancelled')."""
        try:
            engine = get_data_engine()
            with engine.begin() as conn:
                res = conn.execute(text(f"""
                    UPDATE {RUNS_TABLE}
                    SET STATUS='failed',
                        ERRORS='[{{"step":"worker","error":"worker process exited abnormally (code {rc})"}}]',
                        COMPLETED_AT=SYSDATETIME()
                    WHERE REPORT_ID=:rid AND SESSION_CODE=:sc AND STATUS='running'
                """), {"rid": report_id, "sc": session_code})
                if res.rowcount == 0:
                    # The worker may have died before it inserted the run row.
                    exists = conn.execute(text(f"""
                        SELECT COUNT(*) FROM {RUNS_TABLE}
                        WHERE REPORT_ID=:rid AND SESSION_CODE=:sc
                    """), {"rid": report_id, "sc": session_code}).scalar()
                    if not exists:
                        conn.execute(text(f"""
                            INSERT INTO {RUNS_TABLE}
                                (REPORT_ID, SESSION_CODE, TRIGGER_SOURCE, STATUS,
                                 ERRORS, STARTED_AT, COMPLETED_AT)
                            VALUES (:rid, :sc, 'manual', 'failed',
                                    :err, SYSDATETIME(), SYSDATETIME())
                        """), {"rid": report_id, "sc": session_code,
                               "err": f'[{{"step":"worker","error":"worker failed to start (code {rc})"}}]'})
            logger.warning(f"[report-sched] report {report_id} worker exited {rc} — run marked failed")
        except Exception as e:
            logger.error(f"[report-sched] reconcile of dead worker {report_id} failed: {e}")

    def active_report_ids(self) -> List[int]:
        """Report ids with a live worker process (source for running_report_ids)."""
        if process_role.hands_over():
            return job_queue.open_refs("REPORT_RUN")[0]
        with self._active_lock:
            return sorted(rid for rid, p in self._procs.items() if p.poll() is None)

    def _record_skip(self, report_id: int, session_code: str,
                     trigger_source: str, user: Optional[str]) -> None:
        try:
            engine = get_data_engine()
            with engine.begin() as conn:
                conn.execute(text(f"""
                    INSERT INTO {RUNS_TABLE}
                        (REPORT_ID, SESSION_CODE, TRIGGER_SOURCE, STATUS,
                         ERRORS, STARTED_AT, COMPLETED_AT, CREATED_BY)
                    VALUES (:rid, :sc, :ts, 'skipped',
                            :err, SYSDATETIME(), SYSDATETIME(), :cb)
                """), {"rid": report_id, "sc": session_code, "ts": trigger_source,
                       "err": '[{"error": "previous run still active"}]', "cb": user})
        except Exception as e:
            logger.warning(f"[report-sched] record_skip failed: {e}")

    def _load_report(self, report_id: int) -> Optional[Dict[str, Any]]:
        engine = get_data_engine()
        with engine.connect() as conn:
            row = conn.execute(text(f"""
                SELECT REPORT_ID, NAME, STEPS, OUTPUT_TYPE, BASE_DIR,
                       FILE_FORMAT, SNOWFLAKE_CONFIG, SPLIT_CONFIG, EMAIL_CONFIG,
                       WHATSAPP_CONFIG, SMS_CONFIG, SQLTABLE_CONFIG,
                       FOLDER_PER_RUN, CREATED_BY
                FROM {REPORTS_TABLE} WHERE REPORT_ID = :rid
            """), {"rid": report_id}).mappings().fetchone()
        return dict(row) if row else None

    def _load_event_reports(self, event_name: str) -> List[Dict[str, Any]]:
        engine = get_data_engine()
        with engine.connect() as conn:
            rows = conn.execute(text(f"""
                SELECT REPORT_ID, NAME, STEPS, OUTPUT_TYPE, BASE_DIR,
                       FILE_FORMAT, SNOWFLAKE_CONFIG, SPLIT_CONFIG, EMAIL_CONFIG,
                       WHATSAPP_CONFIG, SMS_CONFIG, SQLTABLE_CONFIG,
                       FOLDER_PER_RUN, CREATED_BY
                FROM {REPORTS_TABLE}
                WHERE TRIGGER_TYPE='event' AND ENABLED=1 AND TRIGGER_EVENT=:ev
            """), {"ev": event_name}).mappings().fetchall()
        return [dict(r) for r in rows]


# ── Module-level singleton + convenience wrapper ────────────────────────────
report_scheduler = ReportSchedulerService(
    interval_seconds=getattr(settings, "REPORT_SCHED_INTERVAL_SEC", 30),
    max_parallel=getattr(settings, "REPORT_MAX_PARALLEL", 2),
)


def emit_event(event_name: str, session_id: Optional[str] = None,
               user: Optional[str] = None) -> int:
    """Fire report event from anywhere (e.g. an approve endpoint). Safe/no-raise."""
    return report_scheduler.emit_event(event_name, session_id, user)
