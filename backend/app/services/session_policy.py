"""
Session policy — idle sign-out and session upkeep (Business Rule SEC_IDLE_LOGOUT).

With the rule OFF (default) nothing here changes behaviour: tokens keep the
.env lifetimes (8 h / 7 days), the browser never signs anyone out, no session
row is closed by the server. With it ON:

  * the browser signs a user out after SEC_IDLE_MINUTES (30) without mouse,
    key, click or scroll in any ARS tab, after a SEC_IDLE_WARN_MINUTES (2)
    warning — never while an action is still waiting for the server or a job
    the user started is running (running_jobs);
  * tokens are short: 60 min access (renewed silently while the user works),
    12 h refresh;
  * the request check notes when a session was last seen (at most every
    5 min), and the prod server closes sessions not seen for
    SEC_SESSION_BACKSTOP_HOURS (2) unless that user has a job running
    (sweep_stale_sessions, run every 15 min by background_duties).

Signing out never stops a job: jobs run on the server.
"""
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.services.business_rules import rule_flag, rule_value

IDLE_RULE = "SEC_IDLE_LOGOUT"
LAST_SEEN_EVERY = timedelta(minutes=5)   # write last_seen at most this often per session
VERDICT_TTL_S = 30                        # cache of "is this session active" per token id


def idle_logout_on() -> bool:
    return rule_flag(IDLE_RULE, default=False)


def policy() -> Dict[str, Any]:
    """What the browser needs (served on /auth/me)."""
    on = idle_logout_on()
    return {
        "idle_logout": on,
        "idle_minutes": int(rule_value("SEC_IDLE_MINUTES", 30) or 30),
        "warn_minutes": int(rule_value("SEC_IDLE_WARN_MINUTES", 2) or 2),
    }


def token_lifetimes(settings) -> Tuple[timedelta, timedelta]:
    """(access, refresh) lifetimes: 60 min / 12 h with idle sign-out on,
    else the .env values."""
    if idle_logout_on():
        return timedelta(minutes=60), timedelta(hours=12)
    return (timedelta(minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES),
            timedelta(days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS))


# ── Per-request session check ───────────────────────────────────────────────
_verdicts: Dict[str, Tuple[Optional[bool], float]] = {}
_verdict_lock = threading.Lock()


def forget(jti: Optional[str]) -> None:
    """Drop a token id from the cache (sign-out, revoke)."""
    if jti:
        with _verdict_lock:
            _verdicts.pop(jti, None)


def session_active(db, jti: str) -> Optional[bool]:
    """True / False from rbac_user_sessions, None when the token has no row.
    Rule off: one indexed read per request, as before. Rule on: the answer is
    kept for VERDICT_TTL_S seconds (a revoked session dies within 30 s), and
    last_seen is written when older than LAST_SEEN_EVERY."""
    from app.models.rbac import UserSession
    if not idle_logout_on():
        return db.query(UserSession.is_active).filter(UserSession.jti == jti).scalar()
    now = time.monotonic()
    with _verdict_lock:
        hit = _verdicts.get(jti)
        if hit and now - hit[1] < VERDICT_TTL_S:
            return hit[0]
    row = db.query(UserSession).filter(UserSession.jti == jti).first()
    active = None if row is None else bool(row.is_active)
    if row is not None and active:
        seen = row.last_seen.replace(tzinfo=None) if row.last_seen else None
        if seen is None or datetime.utcnow() - seen > LAST_SEEN_EVERY:
            try:
                row.last_seen = datetime.utcnow()
                db.commit()
            except Exception:
                db.rollback()
    with _verdict_lock:
        _verdicts[jti] = (active, now)
        if len(_verdicts) > 5000:
            _verdicts.clear()
    return active


# ── Jobs a user started that are still running ─────────────────────────────
_DATA_CHECKS = [
    # (kind, SQL returning label rows for :u; 12 h window ignores rows left
    #  'running' by a crash)
    ("Get Data load",
     "SELECT TOP 5 CONCAT('run ', RUN_ID) FROM GD_RUN WITH (NOLOCK) "
     "WHERE TRIGGERED_BY = :u AND STATUS = 'running' "
     "AND STARTED_AT > DATEADD(hour, -12, SYSUTCDATETIME())"),
    ("Report",
     "SELECT TOP 5 CONCAT('report ', REPORT_ID) FROM ARS_REPORT_RUNS WITH (NOLOCK) "
     "WHERE CREATED_BY = :u AND STATUS = 'running' "
     "AND STARTED_AT > DATEADD(hour, -12, GETDATE())"),
    ("Listing run",
     "SELECT TOP 5 SESSION_ID FROM ARS_LISTING_SESSIONS WITH (NOLOCK) "
     "WHERE USER_NAME = :u AND STATUS = 'RUNNING' "
     "AND STARTED_AT > DATEADD(hour, -12, GETDATE())"),
    ("Approve / DO update / revert / BDC",
     "SELECT TOP 5 CONCAT(kind, ' ', job_id) FROM ARS_ASYNC_JOBS WITH (NOLOCK) "
     "WHERE started_by = :u AND status IN ('pending', 'running') "
     "AND created_at > DATEADD(hour, -12, GETDATE())"),
]


def running_jobs(db, username: str) -> List[Dict[str, str]]:
    """Jobs `username` started that are still running, across job kinds.
    A table that can't be read is skipped (never blocks the answer)."""
    from app.models.audit import ExportJob, MSAStorageJob, UploadJob
    out: List[Dict[str, str]] = []
    since = datetime.utcnow() - timedelta(hours=12)
    for kind, model, states in (("Upload", UploadJob, ("queued", "running", "pending")),
                                ("Export", ExportJob, ("pending", "running")),
                                ("MSA calculation", MSAStorageJob, ("pending", "running", "queued"))):
        try:
            rows = (db.query(model).filter(model.created_by == username, model.status.in_(states),
                                           model.created_at > since).limit(5).all())
            out += [{"kind": kind, "label": str(getattr(r, "job_id", "") or getattr(r, "id", ""))}
                    for r in rows]
        except Exception as e:
            db.rollback()
            logger.debug(f"[session] running {kind} check skipped: {e}")
    try:
        from app.database.session import get_data_engine
        with get_data_engine().connect() as conn:
            for kind, sql in _DATA_CHECKS:
                try:
                    out += [{"kind": kind, "label": str(r[0])}
                            for r in conn.execute(text(sql), {"u": username}).fetchall()]
                except Exception as e:
                    conn.rollback()
                    logger.debug(f"[session] running {kind} check skipped: {e}")
    except Exception as e:
        logger.debug(f"[session] data DB job check skipped: {e}")
    return out


# ── Server backstop ─────────────────────────────────────────────────────────
def sweep_stale_sessions() -> int:
    """Close active sessions not seen for SEC_SESSION_BACKSTOP_HOURS, unless
    the user has a running job. Rule off: does nothing. Returns the count."""
    if not idle_logout_on():
        return 0
    from app.database.session import SessionLocal
    from app.models.rbac import UserSession
    hours = float(rule_value("SEC_SESSION_BACKSTOP_HOURS", 2) or 2)
    cutoff = datetime.utcnow() - timedelta(hours=hours)
    db = SessionLocal()
    closed = 0
    try:
        stale = (db.query(UserSession)
                 .filter(UserSession.is_active == True, UserSession.last_seen < cutoff)  # noqa: E712
                 .limit(2000).all())
        busy: Dict[str, bool] = {}
        for s in stale:
            u = s.username or ""
            if u not in busy:
                busy[u] = bool(running_jobs(db, u))
            if busy[u]:
                continue
            s.is_active = False
            s.revoked_by = "IDLE_BACKSTOP"
            s.revoked_at = datetime.utcnow()
            forget(s.jti)
            closed += 1
        db.commit()
        if closed:
            logger.info(f"[session] backstop closed {closed} session(s) not seen for {hours:g} h")
    except Exception as e:
        db.rollback()
        logger.warning(f"[session] backstop sweep failed: {e}")
    finally:
        db.close()
    return closed


class SessionSweeper:
    """Runs sweep_stale_sessions every 15 minutes (prod only, background_duties)."""

    def __init__(self, interval_seconds: int = 900) -> None:
        self._interval = interval_seconds
        self._running = False
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="SessionSweeper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)

    def _loop(self) -> None:
        while self._running:
            end = time.time() + self._interval
            while self._running and time.time() < end:
                time.sleep(2)
            if self._running:
                try:
                    sweep_stale_sessions()
                except Exception as e:
                    logger.warning(f"[session] sweeper tick failed: {e}")


session_sweeper = SessionSweeper()
