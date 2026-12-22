"""
BIN2BIN ALC — the one-job-at-a-time slot shared by input builds and runs, and
small helpers every bba_* service uses.

Several backend processes can share the database (the main API, a dev server),
and each only sees its own threads. So a job is "running" when ANY process's
row says RUNNING (or PAUSED); a row is taken as orphaned (its process died)
once it is older than any real job takes, and is then marked FAILED on read.
"""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy import text

from app.database.session import data_engine
from app.services import bba_schema as S

BUILD_STALE_MIN = 30        # a build takes seconds to a few minutes
RUN_STALE_MIN = 60          # a run takes well under a minute at GRT scale
KIND_WORDS = {"SCOPE": "Store list build", "INV": "Bin inventory build", "REQ": "Requirement build",
              "PACK": "Validate & freeze", "RUN": "Session"}


# ── helpers ─────────────────────────────────────────────────────────────────
def jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def rows(conn, sql: str, params: Optional[dict] = None) -> List[Dict[str, Any]]:
    res = conn.execute(text(sql), params or {})
    return [{k: jsonable(v) for k, v in r._mapping.items()} for r in res]


def one(conn, sql: str, params: Optional[dict] = None) -> Optional[Dict[str, Any]]:
    out = rows(conn, sql, params)
    return out[0] if out else None


def dumps(v: Any) -> str:
    return json.dumps(v, default=jsonable, separators=(",", ":"))


def loads(s: Optional[str], fallback: Any = None) -> Any:
    if not s:
        return fallback
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return fallback


def drop_temps(conn, *names: str) -> None:
    """Drop session temp tables. A pooled connection keeps its session, and a
    temp table made in a committed transaction outlives it — so every builder
    drops its own before it starts and after it ends."""
    for n in names:
        conn.execute(text(f"IF OBJECT_ID('tempdb..{n}') IS NOT NULL DROP TABLE {n}"))


class _Now:
    """A column value meaning SYSDATETIME() — the DB server's clock."""


NOW = _Now()


def set_clause(cols: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """`SET a = :a, b = SYSDATETIME()` and the params, for an UPDATE."""
    sets = ", ".join(f"{k} = SYSDATETIME()" if v is NOW else f"{k} = :{k}" for k, v in cols.items())
    return sets, {k: v for k, v in cols.items() if v is not NOW}


def update_build(build_id: int, **cols) -> None:
    """Progress / status on the build row, in its own short transaction."""
    sets, params = set_clause(cols)
    with data_engine.begin() as conn:
        conn.execute(text(f"UPDATE {S.q(S.BUILD)} SET {sets} WHERE BUILD_ID = :id"), {**params, "id": build_id})


def update_session(session_id: int, **cols) -> None:
    sets, params = set_clause(cols)
    with data_engine.begin() as conn:
        conn.execute(text(f"UPDATE {S.q(S.SESSION)} SET {sets} WHERE SESSION_ID = :id"), {**params, "id": session_id})


# ── the job slot ────────────────────────────────────────────────────────────
_job: Dict[str, Any] = {"kind": None, "id": None, "thread": None, "control": None}
_job_lock = threading.Lock()        # guards _job
_admission = threading.Lock()       # held from "is the slot free?" until the thread is registered


def _local_running() -> Optional[Dict[str, Any]]:
    with _job_lock:
        t = _job["thread"]
        if t is not None and t.is_alive():
            return {"kind": _job["kind"], "id": _job["id"]}
    return None


def running() -> Optional[Dict[str, Any]]:
    """{kind: SCOPE | INV | REQ | PACK | RUN, id} of the live job — in this
    process or, from its row, in another one — or None."""
    live = _local_running()
    if live:
        return live
    try:
        with data_engine.connect() as conn:
            r = conn.execute(text(f"""
                SELECT TOP 1 KIND, BUILD_ID FROM {S.q(S.BUILD)}
                 WHERE STATUS = 'RUNNING' AND DATEDIFF(MINUTE, STARTED_AT, SYSDATETIME()) < {BUILD_STALE_MIN}
                 ORDER BY BUILD_ID DESC""")).fetchone()
            if r:
                return {"kind": r[0], "id": r[1]}
            r = conn.execute(text(f"""
                SELECT TOP 1 SESSION_ID FROM {S.q(S.SESSION)}
                 WHERE STATUS IN ('RUNNING', 'PAUSED') AND DATEDIFF(MINUTE, CREATED_AT, SYSDATETIME()) < {RUN_STALE_MIN}
                 ORDER BY SESSION_ID DESC""")).fetchone()
            if r:
                return {"kind": "RUN", "id": r[0]}
    except Exception:  # noqa: BLE001 — tables not created yet
        pass
    return None


def is_live(kind: str, job_id: Any) -> bool:
    """Is this job's thread alive in THIS process?"""
    with _job_lock:
        t = _job["thread"]
        return (_job["kind"] == kind and str(_job["id"]) == str(job_id) and t is not None and t.is_alive())


@contextmanager
def job_slot():
    """Claim the module's job slot or fail with the job that holds it — in any
    process. The caller writes its RUNNING row and calls start_job before
    leaving the block."""
    with _admission:
        live = running()
        if live:
            raise RuntimeError(f"{KIND_WORDS.get(live['kind'], 'A job')} {live['id']} is still running. "
                               "Wait for it to finish.")
        yield


def start_job(kind: str, job_id: Any, target: Callable, args: tuple, control: Any) -> None:
    t = threading.Thread(target=target, args=args, name=f"bba-{kind.lower()}-{job_id}", daemon=True)
    with _job_lock:
        _job.update(kind=kind, id=job_id, thread=t, control=control)
    t.start()


def control_of(kind: str, job_id: Any) -> Optional[Any]:
    """The live job's control object (cancel / stop / pause events), if it runs here."""
    with _job_lock:
        t = _job["thread"]
        if _job["kind"] == kind and str(_job["id"]) == str(job_id) and t is not None and t.is_alive():
            return _job["control"]
    return None


def heal_interrupted() -> None:
    """Rows that say RUNNING / PAUSED, have no thread here, and are older than
    any real job takes (server restart, killed process) → FAILED 'Interrupted'.
    A younger row may belong to another backend process, so it is left alone."""
    with data_engine.begin() as conn:
        for r in conn.execute(text(f"""
                SELECT BUILD_ID, KIND FROM {S.q(S.BUILD)}
                 WHERE STATUS = 'RUNNING' AND DATEDIFF(MINUTE, STARTED_AT, SYSDATETIME()) >= {BUILD_STALE_MIN}""")).fetchall():
            if not is_live(r[1], r[0]):
                conn.execute(text(f"UPDATE {S.q(S.BUILD)} SET STATUS = 'FAILED', ERROR = 'Interrupted — the server "
                                  "stopped before the build finished. Build again.', FINISHED_AT = SYSDATETIME() "
                                  "WHERE BUILD_ID = :id"), {"id": r[0]})
        for r in conn.execute(text(f"""
                SELECT SESSION_ID FROM {S.q(S.SESSION)}
                 WHERE STATUS IN ('RUNNING', 'PAUSED') AND DATEDIFF(MINUTE, CREATED_AT, SYSDATETIME()) >= {RUN_STALE_MIN}""")).fetchall():
            if not is_live("RUN", r[0]):
                conn.execute(text(f"UPDATE {S.q(S.SESSION)} SET STATUS = 'FAILED', ERROR = 'Interrupted — the server "
                                  "stopped before the run finished. Run again; the pack is unchanged.', "
                                  "FINISHED_AT = SYSDATETIME() WHERE SESSION_ID = :id"), {"id": r[0]})
