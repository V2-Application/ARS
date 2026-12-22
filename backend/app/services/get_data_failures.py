"""
Get Data — Failure Tracker: every failure of a sync job, why, when it resumed and by whom,
and the review that fixes it for good.

An INCIDENT = a run of consecutive failed runs of one job (stopped / skipped / running runs
are ignored), from its first failure until the job's next successful run. It is read from
GD_RUN every time — so past failures are in the tracker from day one and nothing has to be
kept in step — and is named by its first failed run (incident #376 = it began with run
#376).
  state    FAILING (no successful run since) | RESUMED (RESUMED_RUN_ID / _AT / _BY = the run
           that loaded again, when it finished, who started it: the scheduler, a retry, a
           safety run, a source change or a user's Run now)
  reason   a category read from the run message (classify): Snowflake connection, Snowflake
           query, Snowflake access / key, Count / value check, Empty source, Stopped
           responding, SQL Server, bcp / bulk load, Column / type, Table guard, Job setup,
           Other — the message itself is kept too
The review is the only thing stored (GD_FAIL_REVIEW, keyed by the first failed run, every
change logged in GD_FAIL_REVIEW_LOG): REVIEW_STATUS PENDING (to review) | IN_PROGRESS |
FIXED (root cause removed for good) | NO_ACTION (one-off, nothing to fix), ROOT_CAUSE,
ACTION (the permanent fix), OWNER. FIXED / NO_ACTION need a root cause.
Spec: frontend/public/docs/manual/get_data.md › Failure Tracker.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.core import ist_time
from app.core.ist_time import STEP1
from app.database.session import get_data_engine
from app.services.get_data_schema import (
    JOB_TABLE, REVIEW_LOG_TABLE, REVIEW_TABLE, RUN_TABLE, ensure_tables,
)
from app.services.get_data_snowflake import GetDataError

IST = timedelta(hours=5, minutes=30)
LOOKBACK_DAYS = 120          # runs read before the range start, so a streak that began earlier is whole
REVIEW_STATES = {
    "PENDING": "To review",
    "IN_PROGRESS": "Working on it",
    "FIXED": "Fixed permanently",
    "NO_ACTION": "No action needed",
}
CLOSED_REVIEW = ("FIXED", "NO_ACTION")
TEXT_MAX = 1000

# (code, label, pattern on the run message) — first match wins, so specific before general
REASONS: List[Tuple[str, str, str]] = [
    ("STALE", "Stopped responding", r"stopped responding|lock taken over|server restart or crash"),
    ("SOFTWARE", "Server software missing", r"not installed|pip install|no module named|modulenotfound|dll load failed"),
    ("SF_KEY", "Snowflake access / key",
     r"private key|key path|\.p8\b|jwt|authenticat|password was incorrect|incorrect username|"
     r"not authorized|insufficient privileges|does not exist or not authorized|390\d{3}"),
    ("SF_CONNECT", "Snowflake connection",
     r"could not connect to snowflake|snowflake connection failed|250001|251\d{3}|connection (?:reset|refused|timed out)|"
     r"name resolution|max retries exceeded|network|ssl|proxy"),
    ("SF_QUERY", "Snowflake query",
     r"snowflake.*(?:sql compilation|programmingerror|000\d{3}|00[0-9]{4})|sql compilation error|invalid identifier|"
     r"statement .* (?:timed out|canceled)|warehouse"),
    ("CHECK", "Count / value check", r"count mismatch|sum mismatch|non-null|values? (?:differ|mismatch)|verification"),
    ("EMPTY", "Empty source", r"0 rows|no rows|empty"),
    ("BULK", "bcp / bulk load", r"\bbcp\b|bulk ?copy|bulk load"),
    ("COLUMN", "Column / type",
     r"column|data type|conversion failed|truncat|arithmetic overflow|string or binary data|invalid column"),
    ("GUARD", "Table guard", r"another job|belongs to|reserved|foreign key|schema-bound|replace this existing table"),
    ("SQLSERVER", "SQL Server",
     r"pyodbc|odbc|sql server|deadlock|timeout expired|login failed|tempdb|transaction log|42000|08s01|hyt00"),
    ("SETUP", "Job setup", r"job was deleted|not found|switched off|disabled|settings → snowflake|snowflake is off"),
]
_REASON_RE = [(c, l, re.compile(p, re.I)) for c, l, p in REASONS]
REASON_LABEL = {c: l for c, l, _ in REASONS}
REASON_LABEL["OTHER"] = "Other"


def classify(message: Any) -> Tuple[str, str]:
    """(code, label) of the reason a run failed, read from its message."""
    m = str(message or "")
    for code, label, rx in _REASON_RE:
        if rx.search(m):
            return code, label
    return "OTHER", "Other"


# ── streaks (pure) ───────────────────────────────────────────────────────────
def _who(run: Dict[str, Any]) -> str:
    by = str(run.get("TRIGGERED_BY") or "").strip()
    if run.get("RUN_TYPE") == "MANUAL":
        return f"{by or 'a user'} (Run now)"
    if int(run.get("ATTEMPT") or 1) > 1:
        return f"{by or 'scheduler'} (automatic retry)"
    return f"{by or 'scheduler'} (schedule)" if by in ("", "scheduler") else f"{by} (AUTO)"


def streaks(runs: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Incidents from runs (any order). Only 'failed' and 'success' runs count."""
    by_job: Dict[int, List[Dict[str, Any]]] = {}
    for r in runs:
        if r.get("STATUS") in ("failed", "success"):
            by_job.setdefault(int(r["JOB_ID"]), []).append(r)
    out: List[Dict[str, Any]] = []
    for job_id, rs in by_job.items():
        rs.sort(key=lambda r: int(r["RUN_ID"]))
        cur: Optional[Dict[str, Any]] = None
        for r in rs:
            if r["STATUS"] == "failed":
                code, label = classify(r.get("MESSAGE"))
                if cur is None:
                    cur = {"INCIDENT": int(r["RUN_ID"]), "JOB_ID": job_id, "JOB_NAME": r.get("JOB_NAME"),
                           "TARGET_TABLE": r.get("TARGET_TABLE"), "SOURCE_OBJECT": r.get("SOURCE_OBJECT"),
                           "FIRST_RUN_ID": int(r["RUN_ID"]), "FIRST_FAILED_AT": r.get("STARTED_AT"),
                           "FIRST_MESSAGE": r.get("MESSAGE"), "FIRST_REASON": code,
                           "FIRST_TRIGGER": _who(r), "RUNS": [], "STATE": "FAILING",
                           "RESUMED_RUN_ID": None, "RESUMED_AT": None, "RESUMED_BY": None,
                           "FAIL_MAIL": r.get("MAIL_STATUS")}
                cur["RUNS"].append({"RUN_ID": int(r["RUN_ID"]), "STARTED_AT": r.get("STARTED_AT"),
                                    "RUN_TYPE": r.get("RUN_TYPE"), "TRIGGERED_BY": r.get("TRIGGERED_BY"),
                                    "ATTEMPT": r.get("ATTEMPT"), "REASON": code, "REASON_LABEL": label,
                                    "MESSAGE": r.get("MESSAGE"), "MAIL_STATUS": r.get("MAIL_STATUS"),
                                    "MAIL_NOTE": r.get("MAIL_NOTE")})
                cur.update(LAST_RUN_ID=int(r["RUN_ID"]), LAST_FAILED_AT=r.get("STARTED_AT"),
                           MESSAGE=r.get("MESSAGE"), REASON=code, REASON_LABEL=label,
                           JOB_NAME=r.get("JOB_NAME") or cur["JOB_NAME"])
            elif cur is not None:            # the first success after the failures
                cur.update(STATE="RESUMED", RESUMED_RUN_ID=int(r["RUN_ID"]),
                           RESUMED_AT=r.get("COMPLETED_AT") or r.get("STARTED_AT"), RESUMED_BY=_who(r),
                           RESUMED_ROWS=r.get("ROWS_LOADED"))
                out.append(cur)
                cur = None
        if cur is not None:
            out.append(cur)
    for i in out:
        i["FAILS"] = len(i["RUNS"])
        end = i["RESUMED_AT"]
        i["DOWN_MIN"] = (int((end - i["FIRST_FAILED_AT"]).total_seconds() // 60)
                         if isinstance(end, datetime) and isinstance(i["FIRST_FAILED_AT"], datetime) else None)
    out.sort(key=lambda i: i["INCIDENT"], reverse=True)
    return out


def _iso(v: Any) -> Any:
    """Get Data stamps as zoned IST ISO, whichever clock they were stored in."""
    return ist_time.stamp_iso(v.replace(microsecond=0), STEP1) if isinstance(v, datetime) else v


def _out(i: Dict[str, Any], review: Optional[Dict[str, Any]], runs: bool = False,
         jobs: Optional[Dict[int, bool]] = None) -> Dict[str, Any]:
    """The incident for the page. jobs = {JOB_ID: ENABLED} of the jobs that exist: a still-failing
    incident of a job that was deleted since is DELETED (it can never resume)."""
    rv = review or {}
    st = rv.get("REVIEW_STATUS") or "PENDING"
    d = {k: _iso(v) for k, v in i.items() if k != "RUNS"}
    if jobs is not None:
        d["JOB_EXISTS"] = i["JOB_ID"] in jobs
        d["JOB_ENABLED"] = bool(jobs.get(i["JOB_ID"]))
        if i["STATE"] == "FAILING" and not d["JOB_EXISTS"]:
            d["STATE"] = "DELETED"
    d.update(REVIEW_STATUS=st, REVIEW_LABEL=REVIEW_STATES.get(st, st), ROOT_CAUSE=rv.get("ROOT_CAUSE"),
             ACTION=rv.get("ACTION"), OWNER=rv.get("OWNER"), REVIEWED_BY=rv.get("UPDATED_BY"),
             REVIEWED_AT=_iso(rv.get("UPDATED_AT")), FIRST_REASON_LABEL=REASON_LABEL.get(i.get("FIRST_REASON"), "Other"),
             OPEN=d["STATE"] == "FAILING" or st not in CLOSED_REVIEW,
             RUN_IDS=", ".join(f"#{r['RUN_ID']}" for r in i["RUNS"]))
    if runs:
        d["RUNS"] = [{k: _iso(v) for k, v in r.items()} for r in i["RUNS"]]
    return d


# ── reads ────────────────────────────────────────────────────────────────────
_RUN_COLS = """RUN_ID, JOB_ID, JOB_NAME, SOURCE_OBJECT, TARGET_TABLE, RUN_TYPE, TRIGGERED_BY, ATTEMPT,
    STATUS, STARTED_AT, COMPLETED_AT, ROWS_LOADED, MESSAGE, MAIL_STATUS, MAIL_NOTE"""


def _runs(since: Optional[datetime] = None, job_id: Optional[int] = None) -> List[Dict[str, Any]]:
    where, p = ["STATUS IN ('failed', 'success')"], {}
    if since:
        where.append("STARTED_AT >= :lo"); p["lo"] = since
    if job_id:
        where.append("JOB_ID = :jid"); p["jid"] = int(job_id)
    with get_data_engine().connect() as c:
        rows = c.execute(text(f"SELECT {_RUN_COLS} FROM {RUN_TABLE} WHERE {' AND '.join(where)}"), p).mappings().fetchall()
    return [dict(r) for r in rows]


def _jobs() -> Dict[int, bool]:
    """{JOB_ID: ENABLED} of the jobs that exist now."""
    with get_data_engine().connect() as c:
        rows = c.execute(text(f"SELECT JOB_ID, ENABLED FROM {JOB_TABLE}")).fetchall()
    return {int(r[0]): bool(r[1]) for r in rows}


def _reviews(ids: List[int]) -> Dict[int, Dict[str, Any]]:
    if not ids:
        return {}
    out: Dict[int, Dict[str, Any]] = {}
    with get_data_engine().connect() as c:
        for k in range(0, len(ids), 500):
            chunk = ids[k:k + 500]
            rows = c.execute(text(f"""
                SELECT FIRST_RUN_ID, REVIEW_STATUS, ROOT_CAUSE, ACTION, OWNER, UPDATED_BY, UPDATED_AT
                FROM {REVIEW_TABLE} WHERE FIRST_RUN_ID IN ({', '.join(str(int(i)) for i in chunk)})
            """)).mappings().fetchall()
            out.update({int(r["FIRST_RUN_ID"]): dict(r) for r in rows})
    return out


def _bounds(d_from: Optional[str], d_to: Optional[str]) -> Tuple[Optional[datetime], Optional[datetime]]:
    off = ist_time.stored_offset(STEP1)          # IST dates → Get Data's stored clock
    lo = datetime.fromisoformat(str(d_from)[:10]) - off if d_from else None
    hi = datetime.fromisoformat(str(d_to)[:10]) + timedelta(days=1) - off if d_to else None
    return lo, hi


def report(date_from: Optional[str] = None, date_to: Optional[str] = None,
           job_id: Optional[int] = None) -> Dict[str, Any]:
    """Incidents that began in the IST date range, plus every incident still open (failing,
    or resumed but not reviewed) whenever it began — so nothing open drops off the tracker."""
    ensure_tables()
    lo, hi = _bounds(date_from, date_to)
    since = (lo - timedelta(days=LOOKBACK_DAYS)) if lo else None
    inc = streaks(_runs(since, job_id))
    rev = _reviews([i["INCIDENT"] for i in inc])
    jobs = _jobs()
    items = []
    for i in inc:
        d = _out(i, rev.get(i["INCIDENT"]), runs=True, jobs=jobs)     # runs: for the page's Excel
        began = i["FIRST_FAILED_AT"]
        in_range = (lo is None or began >= lo) and (hi is None or began < hi)
        if in_range or (d["OPEN"] and (hi is None or began < hi)):
            d["IN_RANGE"] = in_range
            items.append(d)
    return {"items": items, "summary": summarize(items), "reasons": REASON_LABEL, "review_states": REVIEW_STATES}


def summarize(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    down = [i["DOWN_MIN"] for i in items if i.get("DOWN_MIN") is not None]
    by_reason: Dict[str, Dict[str, Any]] = {}
    for i in items:
        b = by_reason.setdefault(i["REASON"], {"code": i["REASON"], "label": i["REASON_LABEL"], "incidents": 0,
                                               "fails": 0, "open": 0, "jobs": set()})
        b["incidents"] += 1
        b["fails"] += i["FAILS"]
        b["open"] += 1 if i["OPEN"] else 0
        b["jobs"].add(i["JOB_NAME"])
    reasons = sorted(({**b, "jobs": sorted(x for x in b["jobs"] if x)} for b in by_reason.values()),
                     key=lambda b: (-b["incidents"], b["label"]))
    return {
        "incidents": len(items),
        "failing": sum(1 for i in items if i["STATE"] == "FAILING"),
        "resumed": sum(1 for i in items if i["STATE"] == "RESUMED"),
        "job_deleted": sum(1 for i in items if i["STATE"] == "DELETED"),
        "to_review": sum(1 for i in items if i["REVIEW_STATUS"] not in CLOSED_REVIEW),
        "in_progress": sum(1 for i in items if i["REVIEW_STATUS"] == "IN_PROGRESS"),
        "fixed": sum(1 for i in items if i["REVIEW_STATUS"] == "FIXED"),
        "no_action": sum(1 for i in items if i["REVIEW_STATUS"] == "NO_ACTION"),
        "failed_runs": sum(i["FAILS"] for i in items),
        "avg_down_min": round(sum(down) / len(down)) if down else None,
        "by_reason": reasons,
    }


def _streak_of(run_id: int) -> Optional[Dict[str, Any]]:
    """The incident a run belongs to (failed run) or ends (the success right after failures)."""
    with get_data_engine().connect() as c:
        r = c.execute(text(f"SELECT JOB_ID FROM {RUN_TABLE} WHERE RUN_ID = :id"), {"id": run_id}).fetchone()
        if not r:
            return None
        job_id = int(r[0])
        rows = c.execute(text(f"""
            SELECT TOP 200 {_RUN_COLS} FROM {RUN_TABLE}
            WHERE JOB_ID = :jid AND RUN_ID <= :id AND STATUS IN ('failed', 'success')
            ORDER BY RUN_ID DESC
        """), {"jid": job_id, "id": run_id}).mappings().fetchall()
    rows = [dict(x) for x in rows]
    if not rows:
        return None
    # walk back from the run to the first failure of its streak
    take: List[Dict[str, Any]] = []
    first = rows[0]
    if first["STATUS"] == "success":
        take.append(first)
        rows = rows[1:]
    for x in rows:
        if x["STATUS"] != "failed":
            break
        take.append(x)
    if not any(x["STATUS"] == "failed" for x in take):
        return None
    if first["STATUS"] == "failed":
        take += _later(job_id, run_id)   # later failures of the streak and the success that ended it
    inc = streaks(take)
    return inc[0] if inc else None


def _later(job_id: int, run_id: int) -> List[Dict[str, Any]]:
    with get_data_engine().connect() as c:
        rows = c.execute(text(f"""
            SELECT TOP 200 {_RUN_COLS} FROM {RUN_TABLE}
            WHERE JOB_ID = :jid AND RUN_ID > :id AND STATUS IN ('failed', 'success') ORDER BY RUN_ID
        """), {"jid": job_id, "id": run_id}).mappings().fetchall()
    out = []
    for x in rows:
        out.append(dict(x))
        if x["STATUS"] == "success":
            break
    return out


def incident(run_id: int) -> Dict[str, Any]:
    """The incident a run belongs to — any failed run of it, or the success that ended it
    (so Run History can open it from any of its runs)."""
    ensure_tables()
    inc = _streak_of(int(run_id))
    if not inc:
        raise KeyError(run_id)
    d = _out(inc, _reviews([inc["INCIDENT"]]).get(inc["INCIDENT"]), runs=True, jobs=_jobs())
    with get_data_engine().connect() as c:
        log = c.execute(text(f"""
            SELECT LOG_ID, CHANGED_BY, CHANGED_AT, CHANGES FROM {REVIEW_LOG_TABLE}
            WHERE FIRST_RUN_ID = :id ORDER BY LOG_ID DESC
        """), {"id": int(inc["INCIDENT"])}).mappings().fetchall()
    d["LOG"] = [{**{k: _iso(v) for k, v in dict(x).items() if k != "CHANGES"},
                 "CHANGES": _json(x["CHANGES"])} for x in log]
    return d


def _json(s: Any) -> Any:
    try:
        return json.loads(s) if s else []
    except Exception:
        return [{"field": "note", "to": str(s)}]


def incident_of_run(run_id: int) -> Optional[Dict[str, Any]]:
    """The incident a failed run belongs to, or the one a successful run ended — for mails."""
    try:
        inc = _streak_of(int(run_id))
    except Exception as e:
        logger.warning(f"[get-data] incident of run {run_id} not read: {e}")
        return None
    if not inc:
        return None
    try:
        rv = _reviews([inc["INCIDENT"]]).get(inc["INCIDENT"])
    except Exception:
        rv = None
    return _out(inc, rv, runs=True)


# ── review ───────────────────────────────────────────────────────────────────
FIELDS = ("REVIEW_STATUS", "ROOT_CAUSE", "ACTION", "OWNER")


def clean_review(body: Dict[str, Any], current: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The review after the change; refuses a bad status, too-long text, or closing without
    a root cause."""
    cur = {k: (current or {}).get(k) for k in FIELDS}
    cur["REVIEW_STATUS"] = cur["REVIEW_STATUS"] or "PENDING"
    new = dict(cur)
    for k in FIELDS:
        key = k.lower()
        if key not in body or body[key] is None:
            continue
        v = str(body[key]).strip()
        if k == "REVIEW_STATUS":
            v = v.upper()
            if v not in REVIEW_STATES:
                raise GetDataError(f"Status must be one of: {', '.join(REVIEW_STATES.values())}.")
        elif len(v) > (200 if k == "OWNER" else TEXT_MAX):
            raise GetDataError(f"{k.replace('_', ' ').title()} is too long ({200 if k == 'OWNER' else TEXT_MAX} characters at most).")
        new[k] = v or None
    if new["REVIEW_STATUS"] in CLOSED_REVIEW and not (new["ROOT_CAUSE"] or "").strip():
        raise GetDataError(f"Write the root cause before marking it “{REVIEW_STATES[new['REVIEW_STATUS']]}”.")
    return new


def _changes(cur: Optional[Dict[str, Any]], new: Dict[str, Any]) -> List[Dict[str, Any]]:
    before = {k: (cur or {}).get(k) or (None if k != "REVIEW_STATUS" else "PENDING") for k in FIELDS}
    return [{"field": k, "from": before[k], "to": new[k]} for k in FIELDS if (before[k] or None) != (new[k] or None)]


def _write(c, first_run_id: int, job_id: int, new: Dict[str, Any], changes: List[Dict[str, Any]], user: str) -> None:
    c.execute(text(f"""
        MERGE {REVIEW_TABLE} AS t
        USING (SELECT CAST(:id AS BIGINT) AS FIRST_RUN_ID) AS s ON t.FIRST_RUN_ID = s.FIRST_RUN_ID
        WHEN MATCHED THEN UPDATE SET REVIEW_STATUS = :st, ROOT_CAUSE = :rc, ACTION = :ac, OWNER = :ow,
            UPDATED_BY = :u, UPDATED_AT = {ist_time.db_now(STEP1)}
        WHEN NOT MATCHED THEN INSERT (FIRST_RUN_ID, JOB_ID, REVIEW_STATUS, ROOT_CAUSE, ACTION, OWNER, UPDATED_BY,
                UPDATED_AT)
            VALUES (:id, :jid, :st, :rc, :ac, :ow, :u, {ist_time.db_now(STEP1)});
    """), {"id": int(first_run_id), "jid": int(job_id), "st": new["REVIEW_STATUS"], "rc": new["ROOT_CAUSE"],
           "ac": new["ACTION"], "ow": new["OWNER"], "u": user})
    c.execute(text(f"""
        INSERT INTO {REVIEW_LOG_TABLE} (FIRST_RUN_ID, CHANGED_BY, CHANGES, CHANGED_AT)
            VALUES (:id, :u, :ch, {ist_time.db_now(STEP1)})
    """), {"id": int(first_run_id), "u": user, "ch": json.dumps(changes, default=str)[:4000]})


def save_review(first_run_id: int, body: Dict[str, Any], user: str) -> Dict[str, Any]:
    ensure_tables()
    inc = _streak_of(int(first_run_id))
    if not inc or inc["INCIDENT"] != int(first_run_id):
        raise KeyError(first_run_id)
    cur = _reviews([int(first_run_id)]).get(int(first_run_id))
    new = clean_review(body, cur)
    changes = _changes(cur, new)
    if not changes:
        return incident(first_run_id)
    with get_data_engine().begin() as c:
        _write(c, first_run_id, inc["JOB_ID"], new, changes, user)
    logger.info(f"[get-data] incident #{first_run_id} review by {user}: "
                + ", ".join(f"{c['field']}" for c in changes))
    return incident(first_run_id)


MAX_BULK = 500


def save_reviews(first_run_ids: List[int], body: Dict[str, Any], user: str) -> Dict[str, Any]:
    """The same review change on many incidents (e.g. every Snowflake-key failure: one root
    cause, one fix). Fields not sent keep each incident's own value. Every incident is checked
    before any is written, all in one transaction, each change logged on its incident."""
    ids = list(dict.fromkeys(int(i) for i in (first_run_ids or [])))
    if not ids:
        raise GetDataError("Pick at least one incident.")
    if len(ids) > MAX_BULK:
        raise GetDataError(f"At most {MAX_BULK} incidents at a time.")
    if not any(body.get(k.lower()) is not None for k in FIELDS):
        raise GetDataError("Nothing to change.")
    ensure_tables()
    inc = {i["INCIDENT"]: i for i in streaks(_runs())}      # whole history: exact incident starts
    missing = [i for i in ids if i not in inc]
    if missing:
        raise GetDataError("Not the first failed run of an incident: " + ", ".join(f"#{i}" for i in missing[:10]))
    cur = _reviews(ids)
    plan = []
    for i in ids:
        try:
            new = clean_review(body, cur.get(i))
        except GetDataError as e:
            raise GetDataError(f"Incident #{i}: {e}")
        ch = _changes(cur.get(i), new)
        if ch:
            plan.append((i, inc[i]["JOB_ID"], new, ch))
    if plan:
        with get_data_engine().begin() as c:
            for i, job_id, new, ch in plan:
                _write(c, i, job_id, new, ch, user)
    logger.info(f"[get-data] bulk review by {user}: {len(plan)} of {len(ids)} incident(s) changed")
    return {"changed": len(plan), "asked": len(ids)}
