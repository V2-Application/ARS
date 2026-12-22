"""Pending Allocation › Reconciliation › Session trend (user, 2026-11-30: "pending session wise
trend report — how much alloc done that session and how much DO done date wise and adhoc close
till session not complete").

Per allocation session: what was allocated and, day by day, how much went out on a DO and how
much was adhoc-closed, with the pending left at each day's end, until nothing is left.

Same event model as Pending Trend (pend_alc_trend.py), per ledger row — nothing written, no
snapshot table:
  + allocated   at APPROVED_AT   ALLOC_QTY + adhoc QTY cuts on it (= what was approved)
  − DO          at LAST_DO_AT    the row's DO_QTY (a DO covers a row in one go)
  − adhoc close at the close     the PEND_QTY a closed row still had, dated by the ADHOC_CLOSE
                                 operation that closed it (Operations Log; reverted ones skipped)
  − adhoc cut   at the cut       a QTY adhoc close that left the row open
Pending left at a day's end = allocated − DO − adhoc up to that day.

Which sessions: approved From–To (a session's approval = its first ledger row's APPROVED_AT,
read through the SESSION_ID index — no ledger scan) plus every session that still has open rows,
whenever approved, so nothing pending is left out. Only those sessions' rows are read (SESSION_ID
seek; live 2026-11-30: 440 sessions in all, the 12 open ones = 6 lakh rows in ~3 s). Movements
before From go in BEFORE, after To in AFTER.
"""
from __future__ import annotations

import datetime as _dt
import threading
import time
from typing import Dict, List, Optional, Tuple

from sqlalchemy import text

from app.services import pend_alc_service as pas

MAX_DAYS = 62            # day columns at most (From–To)
CACHE_TTL = 300          # seconds a built answer is reused (Refresh skips it)
KINDS = ("A", "D", "C")  # allocated · DO · adhoc close (close + cut)


class SessionTrendInputError(ValueError):
    """A bad From / To — the endpoint answers 400 with the message."""


def _as_date(v, name: str) -> _dt.date:
    if isinstance(v, _dt.datetime):
        return v.date()
    if isinstance(v, _dt.date):
        return v
    try:
        return _dt.date.fromisoformat(str(v).strip()[:10])
    except (TypeError, ValueError):
        raise SessionTrendInputError(f"{name} '{v}' is not a date (YYYY-MM-DD)") from None


def _lit(d: _dt.date) -> str:
    """A date as a SQL literal — only ever built from a date object, never from text."""
    return f"CAST('{d:%Y%m%d}' AS DATETIME)"


def _r(x: float) -> float:
    """Figures to 3 places (FLOAT sums leave 1e-12 dust; -0.0 → 0)."""
    v = round(float(x or 0), 3)
    return 0.0 if v == 0 else v


def _day(v) -> Optional[_dt.date]:
    if v is None:
        return None
    return v.date() if isinstance(v, _dt.datetime) else v


def _prepare(conn, d0: _dt.date, d1: _dt.date) -> None:
    """#st_s = the sessions to show; #st_ev = every live adhoc-close event on their rows;
    #st_row = per row its close time and all its QTY cuts."""
    PA, OPS = pas.PEND_ALC_TABLE, pas.OPERATIONS_TABLE
    t0, t1 = _lit(d0), _lit(d1 + _dt.timedelta(days=1))
    for t in ("#st_f", "#st_open", "#st_s", "#st_ev", "#st_row"):
        conn.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    # Each set on its own (live 2026-11-30: 0.4 s + 0.1 s + 440 seeks). One statement with
    # "approved in range OR SESSION_ID IN (open sessions)" took 12–50 s — the optimiser re-ran
    # the open-session lookup per session.
    # a session's first row (lowest ID) dates it: the SESSION_ID index holds ID, so this reads
    # the index only (440 sessions live) — never the whole ledger
    conn.execute(text("""CREATE TABLE #st_f (sid NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL PRIMARY KEY,
                                             id BIGINT NOT NULL)"""))
    conn.execute(text(f"INSERT INTO #st_f (sid, id) SELECT SESSION_ID, MIN(ID) FROM {PA} WITH (NOLOCK) GROUP BY SESSION_ID"))
    conn.execute(text("CREATE TABLE #st_open (sid NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL PRIMARY KEY)"))
    conn.execute(text(f"INSERT INTO #st_open (sid) SELECT DISTINCT SESSION_ID FROM {PA} WITH (NOLOCK) WHERE IS_CLOSED = 0"))
    conn.execute(text("""CREATE TABLE #st_s (sid NVARCHAR(50) COLLATE DATABASE_DEFAULT NOT NULL PRIMARY KEY,
                                             first_at DATETIME NULL)"""))
    conn.execute(text(f"""
        INSERT INTO #st_s (sid, first_at)
        SELECT f.sid, P.APPROVED_AT
          FROM #st_f f
          JOIN {PA} P WITH (NOLOCK) ON P.ID = f.id
          LEFT JOIN #st_open o ON o.sid = f.sid
         WHERE (P.APPROVED_AT >= {t0} AND P.APPROVED_AT < {t1}) OR o.sid IS NOT NULL"""))
    conn.execute(text("""CREATE TABLE #st_ev (id BIGINT NOT NULL, at DATETIME NOT NULL,
                                              closed BIT NOT NULL, cut FLOAT NOT NULL)"""))
    # adhoc closes are few (32 operations live, 122 MB of payload since 1-Nov); only those after
    # the oldest shown session; OPENJSON … WITH reads each element once (0.8 s vs 1.9 s)
    conn.execute(text(f"""
        INSERT INTO #st_ev (id, at, closed, cut)
        SELECT j.id, o.OP_DATE,
               ISNULL(j.closed, 1),      -- payloads before 2026-11-19 list closed rows only
               ISNULL(j.cut, 0)
          FROM {OPS} o WITH (NOLOCK)
         CROSS APPLY OPENJSON(o.PAYLOAD, '$.pend_updates')
               WITH (id BIGINT '$.pend_alc_id', closed BIT '$.is_closed_now', cut FLOAT '$.alloc_cut') j
         WHERE o.OP_TYPE = 'ADHOC_CLOSE' AND o.REVERTED_AT IS NULL AND ISJSON(o.PAYLOAD) = 1
           AND o.OP_DATE >= DATEADD(DAY, -1, (SELECT MIN(first_at) FROM #st_s))
           AND j.id IS NOT NULL"""))
    conn.execute(text("""CREATE TABLE #st_row (id BIGINT NOT NULL PRIMARY KEY, close_at DATETIME NULL,
                                               cut_total FLOAT NOT NULL)"""))
    conn.execute(text("""
        INSERT INTO #st_row (id, close_at, cut_total)
        SELECT id, MAX(CASE WHEN closed = 1 THEN at END), SUM(cut) FROM #st_ev GROUP BY id"""))


def _movements(conn, scope_sql: str) -> List[tuple]:
    """(sid, source, kind, day, qty, rows, open_rows, first_at, last_do_at) — kind A / D / C per
    day, and X = the session's row counts, open pending, first approval and last DO."""
    PA = pas.PEND_ALC_TABLE
    src = "ISNULL(NULLIF(P.SOURCE, ''), 'AUTO')"
    sc = scope_sql or ""
    rows = conn.execute(text(f"""
        SELECT P.SESSION_ID, {src}, v.k, v.d, SUM(v.q), SUM(v.n), SUM(v.o), MIN(v.a), MAX(v.l)
          FROM {PA} P WITH (NOLOCK)
          JOIN #st_s s ON s.sid = P.SESSION_ID
          LEFT JOIN #st_row w ON w.id = P.ID
         CROSS APPLY (VALUES
               ('A', CAST(P.APPROVED_AT AS DATE), P.ALLOC_QTY + ISNULL(w.cut_total, 0), 0, 0,
                CAST(NULL AS DATETIME), CAST(NULL AS DATETIME)),
               ('D', CAST(COALESCE(P.LAST_DO_AT, P.APPROVED_AT) AS DATE), P.DO_QTY, 0, 0, NULL, NULL),
               ('C', CAST(COALESCE(w.close_at, P.LAST_DO_AT, P.APPROVED_AT) AS DATE),
                CASE WHEN P.IS_CLOSED = 1 AND P.PEND_QTY > 0 THEN P.PEND_QTY ELSE 0 END, 0, 0, NULL, NULL),
               ('X', CAST(NULL AS DATE), CASE WHEN P.IS_CLOSED = 0 THEN P.PEND_QTY ELSE 0 END, 1,
                CASE WHEN P.IS_CLOSED = 0 THEN 1 ELSE 0 END, P.APPROVED_AT, P.LAST_DO_AT)
         ) v(k, d, q, n, o, a, l)
         WHERE (v.k = 'X' OR v.q <> 0){sc}
         GROUP BY P.SESSION_ID, {src}, v.k, v.d""")).fetchall()
    # QTY cuts that left the row open — dated by their own operation
    rows += conn.execute(text(f"""
        SELECT P.SESSION_ID, {src}, 'C', CAST(e.at AS DATE), SUM(e.cut), 0, 0, NULL, NULL
          FROM #st_ev e
          JOIN {PA} P WITH (NOLOCK) ON P.ID = e.id
          JOIN #st_s s ON s.sid = P.SESSION_ID
         WHERE e.cut > 0{sc}
         GROUP BY P.SESSION_ID, {src}, CAST(e.at AS DATE)""")).fetchall()
    return rows


def session_trend(conn, date_from, date_to, scope_sql: str = "",
                  today: Optional[_dt.date] = None) -> dict:
    """Returns
      days:   [{d: 'YYYY-MM-DD', label: '27 Nov', dow: 'Fri'}] From–To
      has_before / has_after: a movement outside From–To exists (BEFORE / AFTER columns)
      rows:   one per (session, source), newest first — totals, status and per day
              do[i] / adhoc[i] / left[i] (left None before the session's approval)
      totals, counts, elapsed_ms."""
    d0, d1 = _as_date(date_from, "From"), _as_date(date_to, "To")
    if d0 > d1:
        raise SessionTrendInputError(f"From {d0:%d-%b-%Y} is after To {d1:%d-%b-%Y}")
    ndays = (d1 - d0).days + 1
    if ndays > MAX_DAYS:
        raise SessionTrendInputError(f"Pick at most {MAX_DAYS} days (From–To is {ndays} days)")
    if today is None:
        from app.core.ist_time import now_ist
        today = now_ist().date()
    started = time.time()
    _prepare(conn, d0, d1)
    raw = _movements(conn, scope_sql)

    days = [d0 + _dt.timedelta(days=i) for i in range(ndays)]
    idx = {d: i for i, d in enumerate(days)}
    keys: Dict[Tuple[str, str], dict] = {}
    for sid, src, k, d, q, n, o, a, l in raw:
        s = keys.setdefault((sid, src), {"mv": {}, "rows": 0, "open_rows": 0, "open_pend": 0.0,
                                         "first_at": None, "last_do_at": None})
        if k == "X":
            s["rows"] += int(n or 0)
            s["open_rows"] += int(o or 0)
            s["open_pend"] += float(q or 0)
            if a is not None and (s["first_at"] is None or a < s["first_at"]):
                s["first_at"] = a
            if l is not None and (s["last_do_at"] is None or l > s["last_do_at"]):
                s["last_do_at"] = l
            continue
        dd = _day(d)
        m = s["mv"].setdefault(dd, [0.0, 0.0, 0.0])
        m[KINDS.index(k)] += float(q or 0)

    out_rows: List[dict] = []
    has_before = has_after = False
    for (sid, src), s in keys.items():
        if not s["rows"]:
            continue
        mv = s["mv"]
        alloc = sum(v[0] for v in mv.values())
        dq = sum(v[1] for v in mv.values())
        cq = sum(v[2] for v in mv.values())
        first_day = _day(s["first_at"]) or (min(k for k in mv if k) if mv else None)
        before = [0.0, 0.0, 0.0]
        after = [0.0, 0.0, 0.0]
        do_d, ac_d = [0.0] * ndays, [0.0] * ndays
        for dd, (a_, d_, c_) in mv.items():
            if dd is None:
                continue
            if dd < d0:
                before[0] += a_; before[1] += d_; before[2] += c_
            elif dd > d1:
                after[0] += a_; after[1] += d_; after[2] += c_
            else:
                i = idx[dd]
                do_d[i] += d_
                ac_d[i] += c_
        if before[1] or before[2]:
            has_before = True
        if after[1] or after[2]:
            has_after = True
        # pending left at each day's end: the running balance from the session's approval on
        left: List[Optional[float]] = []
        run = before[0] - before[1] - before[2]
        for i, dd in enumerate(days):
            a_, d_, c_ = mv.get(dd, (0.0, 0.0, 0.0))
            run += a_ - d_ - c_
            left.append(_r(run) if first_day is not None and dd >= first_day else None)
        pending = alloc - dq - cq
        status = "OPEN" if s["open_rows"] else "COMPLETE"
        moves = [dd for dd, v in mv.items() if dd is not None and (v[1] or v[2])]
        complete_on = max(moves) if (status == "COMPLETE" and moves) else None
        end_day = complete_on if complete_on else today
        out_rows.append({
            "key": f"{sid}|{src}", "session_id": sid, "source": src,
            "approved_at": s["first_at"].isoformat() if s["first_at"] else None,
            "alloc_qty": _r(alloc), "do_qty": _r(dq), "adhoc_qty": _r(cq),
            "pend_qty": _r(pending), "open_pend_qty": _r(s["open_pend"]),
            "done_pct": round(100.0 * (dq + cq) / alloc, 1) if alloc > 0 else None,
            "do_pct": round(100.0 * dq / alloc, 1) if alloc > 0 else None,
            "rows": s["rows"], "open_rows": s["open_rows"],
            "last_do_at": s["last_do_at"].isoformat() if s["last_do_at"] else None,
            "status": status,
            "complete_on": complete_on.isoformat() if complete_on else None,
            "days": (end_day - first_day).days if first_day else None,
            "before": [_r(x) for x in before], "after": [_r(x) for x in after],
            "do": [_r(x) for x in do_d], "adhoc": [_r(x) for x in ac_d], "left": left,
        })
    out_rows.sort(key=lambda r: (r["approved_at"] or "", r["session_id"]), reverse=True)

    def tot(k):
        return _r(sum(r[k] for r in out_rows))
    totals = {k: tot(k) for k in ("alloc_qty", "do_qty", "adhoc_qty", "pend_qty", "open_pend_qty")}
    totals.update(rows=sum(r["rows"] for r in out_rows), open_rows=sum(r["open_rows"] for r in out_rows))
    return {
        "from": d0.isoformat(), "to": d1.isoformat(), "today": today.isoformat(),
        "days": [{"d": d.isoformat(), "label": f"{d.day} {d:%b}", "dow": f"{d:%a}"} for d in days],
        "has_before": has_before, "has_after": has_after,
        "rows": out_rows, "totals": totals,
        "counts": {"sessions": len(out_rows),
                   "open": sum(1 for r in out_rows if r["status"] == "OPEN"),
                   "complete": sum(1 for r in out_rows if r["status"] == "COMPLETE")},
        "elapsed_ms": int((time.time() - started) * 1000),
    }


# ── a short cache: the page opens with the same From–To for everyone ────────
_cache: Dict[tuple, Tuple[float, dict]] = {}
_lock = threading.Lock()


def cache_get(key: tuple) -> Optional[dict]:
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL:
            return hit[1]
        _cache.pop(key, None)
        return None


def cache_put(key: tuple, value: dict) -> None:
    with _lock:
        if len(_cache) > 50:
            _cache.clear()
        _cache[key] = (time.time(), value)
