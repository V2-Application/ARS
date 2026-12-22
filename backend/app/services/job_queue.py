"""
The job queue between the two ARS processes (2026-12-15; core/process_role.py says which process this is).

The API process adds a row (add), the jobs process picks it up within about 2 seconds (services/job_worker.py).
ARS_JOB_QUEUE (Rep_Data), one row per job:
  SERVER_KEY   the installation it belongs to (PC | folder): only that one's jobs process takes it
  KIND         GD_RUN · REPORT_RUN · SAP_PULL · MAIL
  REF_ID       the run / report / pull / request number the job is about
  STATUS       QUEUED → RUNNING → DONE / FAILED / CANCELLED
  ATTEMPTS     how often it was started
ARS_JOB_SERVER: one row per installation — the jobs process's sign of life every 10 seconds and what its timers do,
for the pages. Both tables are made when the switch is saved or the jobs process starts, never by a server that has
the switch off. Times are IST (SYSDATETIME()).
"""
import json
import threading
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.core import process_role
from app.database.session import get_data_engine

QUEUE = "ARS_JOB_QUEUE"
SERVER = "ARS_JOB_SERVER"
KINDS = ("GD_RUN", "REPORT_RUN", "SAP_PULL", "MAIL")
KIND_LABEL = {"GD_RUN": "Get Data load", "REPORT_RUN": "Report", "SAP_PULL": "SAP pull", "MAIL": "Approval mail"}
ALIVE_SECONDS = 60          # no sign of life for longer = the jobs process is not running
KEEP_DAYS = 30              # finished rows are kept this long
MAIL_NOTE_DAYS = 7          # failed mails of this many days are told to the admins

DDL = f"""
IF OBJECT_ID('dbo.{QUEUE}') IS NULL
CREATE TABLE dbo.{QUEUE} (
    JOB_ID       BIGINT IDENTITY(1,1) NOT NULL CONSTRAINT PK_{QUEUE} PRIMARY KEY,
    SERVER_KEY   NVARCHAR(200) NOT NULL,
    KIND         VARCHAR(20)   NOT NULL,
    REF_ID       BIGINT        NULL,
    TITLE        NVARCHAR(300) NULL,
    PAYLOAD      NVARCHAR(MAX) NULL,
    STATUS       VARCHAR(10)   NOT NULL CONSTRAINT DF_{QUEUE}_STATUS DEFAULT 'QUEUED',
    ATTEMPTS     INT           NOT NULL CONSTRAINT DF_{QUEUE}_ATTEMPTS DEFAULT 0,
    CREATED_BY   NVARCHAR(100) NULL,
    CREATED_AT   DATETIME2(0)  NOT NULL CONSTRAINT DF_{QUEUE}_CREATED DEFAULT SYSDATETIME(),
    STARTED_AT   DATETIME2(0)  NULL,
    HEARTBEAT_AT DATETIME2(0)  NULL,
    ENDED_AT     DATETIME2(0)  NULL,
    PICKED_BY    NVARCHAR(100) NULL,
    CANCEL_BY    NVARCHAR(100) NULL,
    CANCEL_AT    DATETIME2(0)  NULL,
    MESSAGE      NVARCHAR(MAX) NULL,
    RESULT       NVARCHAR(MAX) NULL,
    INDEX IX_{QUEUE}_PICK (SERVER_KEY, STATUS, KIND, JOB_ID)
);
IF OBJECT_ID('dbo.{SERVER}') IS NULL
CREATE TABLE dbo.{SERVER} (
    SERVER_KEY   NVARCHAR(200) NOT NULL CONSTRAINT PK_{SERVER} PRIMARY KEY,
    HOST         NVARCHAR(100) NULL,
    PID          INT           NULL,
    STARTED_AT   DATETIME2(0)  NULL,
    HEARTBEAT_AT DATETIME2(0)  NULL,
    STATE        NVARCHAR(MAX) NULL,
    PAGES_URL    NVARCHAR(300) NULL
);
"""

_has_tables = False


# ── payload: JSON that keeps dates and decimals ──────────────────────────────
def _enc(v: Any) -> Any:
    if isinstance(v, datetime):
        return {"__dt__": v.isoformat()}
    if isinstance(v, date):
        return {"__d__": v.isoformat()}
    if isinstance(v, Decimal):
        return {"__dec__": str(v)}
    if isinstance(v, (set, frozenset)):
        return sorted(v, key=str)
    return str(v)


def _dec(d: Dict[str, Any]) -> Any:
    if len(d) == 1:
        if "__dt__" in d:
            return datetime.fromisoformat(d["__dt__"])
        if "__d__" in d:
            return date.fromisoformat(d["__d__"])
        if "__dec__" in d:
            return Decimal(d["__dec__"])
    return d


def pack(v: Any) -> str:
    return json.dumps(v, default=_enc, ensure_ascii=False)


def unpack(s: Optional[str]) -> Any:
    return json.loads(s, object_hook=_dec) if s else {}


# ── tables ───────────────────────────────────────────────────────────────────
def ensure_tables(engine=None) -> None:
    global _has_tables
    with (engine or get_data_engine()).begin() as c:
        c.execute(text(DDL))
    _has_tables = True


def has_tables() -> bool:
    """The queue exists on this database (made by any server). Remembered once true."""
    global _has_tables
    if not _has_tables:
        with get_data_engine().connect() as c:
            _has_tables = c.execute(text(f"SELECT OBJECT_ID('dbo.{QUEUE}')")).scalar() is not None
    return _has_tables


# ── the API process's side ───────────────────────────────────────────────────
def add(kind: str, payload: Dict[str, Any], ref: Optional[int] = None, title: str = "",
        user: Optional[str] = None) -> int:
    """Hand a job over. Returns its number."""
    if kind not in KINDS:
        raise ValueError(f"unknown job kind {kind!r}")
    with get_data_engine().begin() as c:
        jid = int(c.execute(text(f"""
            INSERT INTO dbo.{QUEUE} (SERVER_KEY, KIND, REF_ID, TITLE, PAYLOAD, CREATED_BY)
            OUTPUT INSERTED.JOB_ID VALUES (:k, :kind, :ref, :t, :p, :u)
        """), {"k": process_role.server_key(), "kind": kind, "ref": ref, "t": (title or "")[:300],
               "p": pack(payload), "u": (user or "")[:100] or None}).scalar())
    logger.info(f"[jobs] #{jid} {kind} {ref or ''} '{title}' handed to the jobs process")
    return jid


def get(job_id: int) -> Optional[Dict[str, Any]]:
    with get_data_engine().connect() as c:
        r = c.execute(text(f"SELECT * FROM dbo.{QUEUE} WITH (NOLOCK) WHERE JOB_ID = :id"),
                      {"id": job_id}).mappings().fetchone()
    return dict(r) if r else None


def wait(job_id: int, seconds: float, every: float = 1.0) -> Optional[Dict[str, Any]]:
    """The job once it ended, else None after this many seconds (it goes on in the jobs process)."""
    end = time.monotonic() + seconds
    while True:
        r = get(job_id)
        if r and r["STATUS"] in ("DONE", "FAILED", "CANCELLED"):
            return r
        if time.monotonic() >= end:
            return None
        time.sleep(every)


def cancel(kind: str, ref: int, user: Optional[str]) -> Optional[str]:
    """Stop the job of this kind about `ref`: one still waiting ends here ('waiting'), a running one is told to the
    jobs process ('running'). None = there is none."""
    with get_data_engine().begin() as c:
        p = {"k": process_role.server_key(), "kind": kind, "ref": ref, "u": (user or "a user")[:100]}
        if c.execute(text(f"""
            UPDATE dbo.{QUEUE} SET STATUS = 'CANCELLED', ENDED_AT = SYSDATETIME(), CANCEL_BY = :u,
                   CANCEL_AT = SYSDATETIME(), MESSAGE = CONCAT('Stopped by ', :u, ' before it started.')
            OUTPUT INSERTED.JOB_ID
            WHERE SERVER_KEY = :k AND KIND = :kind AND REF_ID = :ref AND STATUS = 'QUEUED'"""), p).fetchall():
            return "waiting"
        if c.execute(text(f"""
            UPDATE dbo.{QUEUE} SET CANCEL_BY = :u, CANCEL_AT = SYSDATETIME() OUTPUT INSERTED.JOB_ID
            WHERE SERVER_KEY = :k AND KIND = :kind AND REF_ID = :ref AND STATUS = 'RUNNING'"""), p).fetchall():
            return "running"
    return None


def cancel_waiting_run(run_id: int, user: Optional[str]) -> bool:
    """A Get Data run stopped while it still waits in the queue — on whichever server it waits."""
    if not has_tables():
        return False
    with get_data_engine().begin() as c:
        return bool(c.execute(text(f"""
            UPDATE dbo.{QUEUE} SET STATUS = 'CANCELLED', ENDED_AT = SYSDATETIME(), CANCEL_BY = :u,
                   CANCEL_AT = SYSDATETIME(), MESSAGE = CONCAT('Stopped by ', :u, ' before it started.')
            OUTPUT INSERTED.JOB_ID WHERE KIND = 'GD_RUN' AND REF_ID = :r AND STATUS = 'QUEUED'
        """), {"u": (user or "a user")[:100], "r": run_id}).fetchall())


def waiting_refs(kind: str) -> List[int]:
    """The run numbers still waiting in the queue, of every server."""
    if not has_tables():
        return []
    with get_data_engine().connect() as c:
        return [int(r[0]) for r in c.execute(text(
            f"SELECT REF_ID FROM dbo.{QUEUE} WITH (NOLOCK) WHERE KIND = :k AND STATUS = 'QUEUED' AND REF_ID IS NOT NULL"),
            {"k": kind}).fetchall()]


def open_refs(kind: str) -> Tuple[List[int], List[int]]:
    """(running, waiting) reference numbers of this server."""
    with get_data_engine().connect() as c:
        rows = c.execute(text(f"""
            SELECT STATUS, REF_ID FROM dbo.{QUEUE} WITH (NOLOCK)
            WHERE SERVER_KEY = :k AND KIND = :kind AND STATUS IN ('QUEUED', 'RUNNING')"""),
            {"k": process_role.server_key(), "kind": kind}).fetchall()
    return (sorted({int(r[1]) for r in rows if r[0] == "RUNNING" and r[1] is not None}),
            sorted(int(r[1]) for r in rows if r[0] == "QUEUED" and r[1] is not None))


def send_again(job_id: int) -> bool:
    """A failed mail back into the queue (only on a person's click: some readers may get it twice)."""
    with get_data_engine().begin() as c:
        return bool(c.execute(text(f"""
            UPDATE dbo.{QUEUE} SET STATUS = 'QUEUED', STARTED_AT = NULL, ENDED_AT = NULL, HEARTBEAT_AT = NULL,
                   PICKED_BY = NULL, MESSAGE = NULL
            OUTPUT INSERTED.JOB_ID
            WHERE JOB_ID = :id AND SERVER_KEY = :k AND KIND = 'MAIL' AND STATUS = 'FAILED'
        """), {"id": job_id, "k": process_role.server_key()}).fetchall())


def list_jobs(days: int = 7, limit: int = 5000) -> List[Dict[str, Any]]:
    """This server's jobs of the last `days` days, newest first; waiting and running ones always."""
    with get_data_engine().connect() as c:
        rows = c.execute(text(f"""
            SELECT TOP (:n) JOB_ID, KIND, REF_ID, TITLE, STATUS, ATTEMPTS, CREATED_BY, CREATED_AT, STARTED_AT, ENDED_AT,
                   DATEDIFF(SECOND, STARTED_AT, ISNULL(ENDED_AT, SYSDATETIME())) AS SECONDS, MESSAGE
            FROM dbo.{QUEUE} WITH (NOLOCK)
            WHERE SERVER_KEY = :k AND (STATUS IN ('QUEUED', 'RUNNING') OR CREATED_AT > DATEADD(DAY, -:d, SYSDATETIME()))
            ORDER BY JOB_ID DESC"""), {"n": limit, "k": process_role.server_key(), "d": days}).mappings().fetchall()
    return [dict(r) for r in rows]


# ── the jobs process as the pages see it ─────────────────────────────────────
_seen: Dict[str, Any] = {"at": 0.0, "value": None}
_seen_lock = threading.Lock()


def server_state(max_age: float = 5.0) -> Dict[str, Any]:
    """{alive, pid, started_at, seen_at, seen_seconds, state, waiting, running, oldest_wait_seconds, failed_mails} of
    this server's jobs process. Kept for a few seconds: several pages ask."""
    with _seen_lock:
        if _seen["value"] is not None and time.monotonic() - _seen["at"] < max_age:
            return _seen["value"]
    k = {"k": process_role.server_key()}
    with get_data_engine().connect() as c:
        s = c.execute(text(f"""
            SELECT PID, STARTED_AT, HEARTBEAT_AT, DATEDIFF(SECOND, HEARTBEAT_AT, SYSDATETIME()) AS AGE, STATE
            FROM dbo.{SERVER} WITH (NOLOCK) WHERE SERVER_KEY = :k"""), k).mappings().fetchone()
        q = c.execute(text(f"""
            SELECT SUM(CASE WHEN STATUS = 'QUEUED' THEN 1 ELSE 0 END) AS W,
                   SUM(CASE WHEN STATUS = 'RUNNING' THEN 1 ELSE 0 END) AS R,
                   MAX(CASE WHEN STATUS = 'QUEUED' THEN DATEDIFF(SECOND, CREATED_AT, SYSDATETIME()) END) AS OLDEST,
                   SUM(CASE WHEN STATUS = 'FAILED' AND KIND = 'MAIL'
                             AND ENDED_AT > DATEADD(DAY, -{MAIL_NOTE_DAYS}, SYSDATETIME()) THEN 1 ELSE 0 END) AS FM
            FROM dbo.{QUEUE} WITH (NOLOCK) WHERE SERVER_KEY = :k AND STATUS IN ('QUEUED', 'RUNNING', 'FAILED')
        """), k).mappings().fetchone()
    out = {"alive": bool(s and s["AGE"] is not None and s["AGE"] <= ALIVE_SECONDS),
           "pid": s["PID"] if s else None, "started_at": s["STARTED_AT"] if s else None,
           "seen_at": s["HEARTBEAT_AT"] if s else None, "seen_seconds": s["AGE"] if s else None,
           "state": unpack(s["STATE"]) if s else {}, "waiting": int(q["W"] or 0), "running": int(q["R"] or 0),
           "oldest_wait_seconds": q["OLDEST"], "failed_mails": int(q["FM"] or 0)}
    with _seen_lock:
        _seen.update(at=time.monotonic(), value=out)
    return out


def timer_status(name: str, own: Dict[str, Any]) -> Dict[str, Any]:
    """What a scheduler's status endpoint answers in the API process: the jobs process's timer (get_data / report /
    sap). `own` (this process's, never started) gives the shape while there is no sign of life."""
    try:
        s = server_state()
    except Exception as e:
        logger.warning(f"[jobs] state not read: {e}")
        return {**own, "running": False}
    st = (s["state"] or {}).get(name)
    return {**own, **st, "running": bool(st.get("running")) and s["alive"]} if st else {**own, "running": False}


_url: Dict[str, Any] = {"saved": None, "at": 0.0}


def save_pages_url(url: str) -> None:
    """The address people open ARS on, for the links in mails the jobs process writes. At most once a minute."""
    if not url or url == _url["saved"] or time.monotonic() - _url["at"] < 60:
        return
    _url["at"] = time.monotonic()
    try:
        with get_data_engine().begin() as c:
            if c.execute(text(f"UPDATE dbo.{SERVER} SET PAGES_URL = :u OUTPUT INSERTED.SERVER_KEY WHERE SERVER_KEY = :k"),
                         {"u": url[:300], "k": process_role.server_key()}).fetchall():
                _url["saved"] = url             # no row yet (the jobs process never ran): tried again in a minute
    except Exception as e:
        logger.debug(f"[jobs] page address not saved: {e}")


# ── the jobs process's side ──────────────────────────────────────────────────
def pick(kinds: Iterable[str], me: str) -> Optional[Dict[str, Any]]:
    """Take this server's oldest waiting job of these kinds. READPAST: a row someone else holds is passed over, so
    two pickers never take the same one."""
    names = [k for k in kinds if k in KINDS]
    if not names:
        return None
    with get_data_engine().begin() as c:
        r = c.execute(text(f"""
            WITH q AS (SELECT TOP (1) * FROM dbo.{QUEUE} WITH (ROWLOCK, UPDLOCK, READPAST)
                       WHERE SERVER_KEY = :k AND STATUS = 'QUEUED' AND KIND IN ({", ".join(f"'{n}'" for n in names)})
                       ORDER BY JOB_ID)
            UPDATE q SET STATUS = 'RUNNING', ATTEMPTS = ATTEMPTS + 1, PICKED_BY = :me,
                         STARTED_AT = SYSDATETIME(), HEARTBEAT_AT = SYSDATETIME(), ENDED_AT = NULL
            OUTPUT INSERTED.JOB_ID, INSERTED.KIND, INSERTED.REF_ID, INSERTED.TITLE, INSERTED.PAYLOAD,
                   INSERTED.ATTEMPTS, INSERTED.CREATED_BY
        """), {"k": process_role.server_key(), "me": me[:100]}).mappings().fetchone()
    return {**dict(r), "PAYLOAD": unpack(r["PAYLOAD"])} if r else None


def finish(job_id: int, status: str, message: str = "", result: Any = None) -> None:
    with get_data_engine().begin() as c:
        c.execute(text(f"""
            UPDATE dbo.{QUEUE} SET STATUS = :s, ENDED_AT = SYSDATETIME(), HEARTBEAT_AT = SYSDATETIME(),
                   MESSAGE = :m, RESULT = :r WHERE JOB_ID = :id AND STATUS = 'RUNNING'
        """), {"s": status, "m": (message or "")[:4000] or None, "r": pack(result) if result is not None else None,
               "id": job_id})


def requeue(job_id: int, ref: Optional[int], payload: Dict[str, Any], message: str) -> None:
    with get_data_engine().begin() as c:
        c.execute(text(f"""
            UPDATE dbo.{QUEUE} SET STATUS = 'QUEUED', REF_ID = :ref, PAYLOAD = :p, MESSAGE = :m, PICKED_BY = NULL,
                   STARTED_AT = NULL, HEARTBEAT_AT = NULL WHERE JOB_ID = :id AND STATUS = 'RUNNING'
        """), {"ref": ref, "p": pack(payload), "m": message[:4000], "id": job_id})


def left_running() -> List[Dict[str, Any]]:
    """This server's rows on RUNNING — at the jobs process's start: what the one before it did not finish."""
    with get_data_engine().connect() as c:
        rows = c.execute(text(f"""
            SELECT JOB_ID, KIND, REF_ID, TITLE, PAYLOAD, ATTEMPTS, CREATED_BY FROM dbo.{QUEUE}
            WHERE SERVER_KEY = :k AND STATUS = 'RUNNING' ORDER BY JOB_ID"""),
            {"k": process_role.server_key()}).mappings().fetchall()
    return [{**dict(r), "PAYLOAD": unpack(r["PAYLOAD"])} for r in rows]


def beat(active: Iterable[int], pid: int, started: datetime, state: Dict[str, Any]) -> Tuple[List[int], str]:
    """Sign of life: the server row and the running jobs' rows. Returns (jobs someone asked to stop, the address the
    pages are opened on)."""
    ids = [int(i) for i in active]
    from app.core.server_env import host_name
    with get_data_engine().begin() as c:
        p = {"k": process_role.server_key(), "h": host_name(), "pid": pid, "s": started, "st": pack(state)}
        url = c.execute(text(f"""
            UPDATE dbo.{SERVER} SET HOST = :h, PID = :pid, STARTED_AT = :s, HEARTBEAT_AT = SYSDATETIME(), STATE = :st
            OUTPUT INSERTED.PAGES_URL WHERE SERVER_KEY = :k"""), p).fetchone()
        if url is None:
            c.execute(text(f"""
                INSERT INTO dbo.{SERVER} (SERVER_KEY, HOST, PID, STARTED_AT, HEARTBEAT_AT, STATE)
                VALUES (:k, :h, :pid, :s, SYSDATETIME(), :st)"""), p)
        if not ids:
            return [], (url[0] if url else "") or ""
        rows = c.execute(text(f"""
            UPDATE dbo.{QUEUE} SET HEARTBEAT_AT = SYSDATETIME() OUTPUT INSERTED.JOB_ID, INSERTED.CANCEL_AT
            WHERE STATUS = 'RUNNING' AND JOB_ID IN ({", ".join(str(i) for i in ids)})""")).fetchall()
    return [int(r[0]) for r in rows if r[1] is not None], (url[0] if url else "") or ""


def gone(pid: int) -> None:
    """The jobs process ends in order: the pages see it at once, not after ALIVE_SECONDS."""
    with get_data_engine().begin() as c:
        c.execute(text(f"UPDATE dbo.{SERVER} SET HEARTBEAT_AT = DATEADD(MINUTE, -10, SYSDATETIME()) "
                       "WHERE SERVER_KEY = :k AND PID = :p"), {"k": process_role.server_key(), "p": pid})


def clean_up() -> int:
    """Finished rows older than KEEP_DAYS."""
    with get_data_engine().begin() as c:
        return len(c.execute(text(f"""
            DELETE TOP (5000) FROM dbo.{QUEUE} OUTPUT DELETED.JOB_ID
            WHERE SERVER_KEY = :k AND STATUS IN ('DONE', 'FAILED', 'CANCELLED')
              AND ENDED_AT < DATEADD(DAY, -{KEEP_DAYS}, SYSDATETIME())"""), {"k": process_role.server_key()}).fetchall())
