"""
Reports › Slot Board — what the slot counter (option slot plan Phase 3) wrote, read only.

A run's slots sit in one of three places:
    current   ARS_OPT_SLOT_WALL / ARS_OPT_SLOT_LINE           (the last run with the counter On)
    parked    ARS_OPT_SLOT_WALL_PARKED / _LINE_PARKED          (parked with the run, until Approve / Reject)
    approved  ARS_OPT_SLOT_WALL_HISTORY / _LINE_HISTORY        (approved runs)
The board lists the runs it can show (sources), one row per wall with every step's
figures (walls), one wall's slot lines (lines), every NO_SLOT design of a run (noslot)
and, for the current run, a Check that replays the count on the working table without
writing anything and lists the walls whose figures differ (check).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy import text

from app.services import slot_counter as SC
from app.services import slot_counter_run as R

WHERE = ("current", "parked", "approved")
_SUFFIX = {"current": "", "parked": "_PARKED", "approved": "_HISTORY"}

# wall figures compared by Check (the step figures, not the stamps)
CHECK_COLS = ["MJ_SLOT_PLAN", "MJ_SLOT_MIX1", "MJ_SLOT_L", "MJ_SLOT_ROOM1", "MJ_SLOT_RLX", "MJ_SLOT_TBC",
              "MJ_SLOT_MIX2", "MJ_SLOT_ROOM2", "MJ_SLOT_NL", "MJ_SLOT_FILL", "MJ_SLOT_NOSLOT", "MJ_SLOT_HALF", "MJ_SLOT_MIX3",
              "MJ_SLOT_MIX", "MJ_SLOT_USED", "MJ_SLOT_OVER", "MJ_SLOT_OPEN", "MJ_SLOT_OPEN_WHY"]


def _t(kind: str, where: str) -> str:
    if where not in WHERE:
        raise ValueError(f"where must be one of {WHERE}")
    return (R.WALL_TABLE if kind == "wall" else R.LINE_TABLE) + _SUFFIX[where]


def _rows(conn, sql: str, params: Optional[dict] = None) -> List[Dict[str, Any]]:
    res = conn.execute(text(sql), params or {})
    cols = list(res.keys())
    return [dict(zip(cols, r)) for r in res.fetchall()]


def sources(conn) -> List[Dict[str, Any]]:
    """Runs the board can show, newest first."""
    out: List[Dict[str, Any]] = []
    t = _t("wall", "current")
    if R._exists(conn, t):
        cols = {c.upper() for c in R._cols(conn, t)}
        sid = "MAX([SESSION_ID])" if "SESSION_ID" in cols else "CAST(NULL AS NVARCHAR(50))"
        for r in _rows(conn, f"SELECT {sid} AS SESSION_ID, MAX([SLOT_STAGE]) AS SLOT_STAGE, "
                             f"MAX([COUNTED_AT]) AS AT, COUNT(*) AS WALLS FROM [{t}] WITH (NOLOCK)"):
            if r["WALLS"]:
                out.append({**r, "WHERE": "current"})
    for where, at in (("parked", "PARKED_AT"), ("approved", "APPROVED_AT")):
        t = _t("wall", where)
        if not R._exists(conn, t):
            continue
        st = "MAX([PARK_STATUS])" if where == "parked" else "'APPROVED'"
        out += [{**r, "WHERE": where} for r in _rows(conn, (
            f"SELECT [SESSION_ID], MAX([SLOT_STAGE]) AS SLOT_STAGE, MAX([{at}]) AS AT, COUNT(*) AS WALLS, "
            f"{st} AS STATUS FROM [{t}] WITH (NOLOCK) GROUP BY [SESSION_ID]"))]
    # newest session first; inside one session the current tables first (Check works there),
    # though parking stamps a later time than the count
    newest: Dict[Any, str] = {}
    for r in out:
        newest[r.get("SESSION_ID")] = max(newest.get(r.get("SESSION_ID"), ""), str(r.get("AT") or ""))
    rank = {"current": 2, "parked": 1, "approved": 0}
    out.sort(key=lambda r: (newest[r.get("SESSION_ID")], rank[r["WHERE"]]), reverse=True)
    return out


def _pick(conn, session_id: Optional[str], where: Optional[str]) -> Dict[str, Any]:
    src = sources(conn)
    if not src:
        raise ValueError("No slot counts yet — run Listing with Slot counter On")
    for r in src:
        if (not session_id or r.get("SESSION_ID") == session_id) and (not where or r["WHERE"] == where):
            return r
    raise ValueError(f"No slot count for session {session_id or '(latest)'} {where or ''}".strip())


def walls(conn, session_id: Optional[str] = None, where: Optional[str] = None,
          scope_sql: str = "") -> Dict[str, Any]:
    src = _pick(conn, session_id, where)
    t = _t("wall", src["WHERE"])
    w = "WHERE 1 = 1" + scope_sql
    params: Dict[str, Any] = {}
    if src["WHERE"] != "current":
        w += " AND [SESSION_ID] = :sid"
        params["sid"] = src["SESSION_ID"]
    rows = _rows(conn, f"SELECT * FROM [{t}] WITH (NOLOCK) {w} ORDER BY [WERKS], [MAJ_CAT]", params)
    for r in rows:
        for k in ("PARK_STATUS", "PARKED_AT", "APPROVED_AT", "APPROVED_BY"):
            r.pop(k, None)
    return {"source": src, "rows": rows}


def totals(conn, scope_sql: str = "") -> Optional[Dict[str, Any]]:
    """The current count summed over the walls in scope (the Listing page's slot strip):
    ROOM1 = slots free before allocation. None when there is no current count."""
    t = _t("wall", "current")
    if not R._exists(conn, t):
        return None
    cols = {c.upper() for c in R._cols(conn, t)}
    want = ["MJ_SLOT_PLAN", "MJ_SLOT_MIX1", "MJ_SLOT_L", "MJ_SLOT_ROOM1", "MJ_SLOT_TBC", "MJ_SLOT_ROOM2",
            "MJ_SLOT_NL", "MJ_SLOT_FILL", "MJ_SLOT_NOSLOT", "MJ_SLOT_MIX", "MJ_SLOT_USED", "MJ_SLOT_OVER",
            "MJ_SLOT_OPEN"]
    sums = ", ".join(f"SUM(CAST([{c}] AS FLOAT)) AS [{c}]" for c in want if c in cols)
    sid = "MAX([SESSION_ID])" if "SESSION_ID" in cols else "CAST(NULL AS NVARCHAR(50))"
    r = _rows(conn, f"SELECT COUNT(*) AS WALLS, MAX([SLOT_STAGE]) AS SLOT_STAGE, MAX([COUNTED_AT]) AS AT, "
                    f"{sid} AS SESSION_ID, {sums} FROM [{t}] WITH (NOLOCK) WHERE 1 = 1{scope_sql}")[0]
    return r if r.get("WALLS") else None


def lines(conn, werks: str, maj_cat: str, session_id: Optional[str] = None,
          where: Optional[str] = None) -> Dict[str, Any]:
    src = _pick(conn, session_id, where)
    t = _t("line", src["WHERE"])
    if not R._exists(conn, t):
        return {"source": src, "rows": []}
    w = "WHERE [WERKS] = :w AND [MAJ_CAT] = :m"
    params: Dict[str, Any] = {"w": werks, "m": maj_cat}
    if src["WHERE"] != "current":
        w += " AND [SESSION_ID] = :sid"
        params["sid"] = src["SESSION_ID"]
    rows = _rows(conn, f"SELECT * FROM [{t}] WITH (NOLOCK) {w} "
                       f"ORDER BY CASE WHEN [SLOT_NO] IS NULL THEN 1 ELSE 0 END, [SLOT_NO], [LINE_NO]", params)
    for r in rows:
        for k in ("SESSION_ID", "PARK_STATUS", "PARKED_AT", "APPROVED_AT", "APPROVED_BY", "WERKS", "MAJ_CAT"):
            r.pop(k, None)
    return {"source": src, "rows": rows}


def noslot(conn, session_id: Optional[str] = None, where: Optional[str] = None,
           scope_sql: str = "") -> Dict[str, Any]:
    """Every NO_SLOT design of a run, store by store: sent, but its wall had no free
    slot (or its grid was full) — the store places it itself."""
    src = _pick(conn, session_id, where)
    t = _t("line", src["WHERE"])
    if not R._exists(conn, t):
        return {"source": src, "rows": []}
    w = "WHERE [SLOT_TAG] = 'NO_SLOT'" + scope_sql
    params: Dict[str, Any] = {}
    if src["WHERE"] != "current":
        w += " AND [SESSION_ID] = :sid"
        params["sid"] = src["SESSION_ID"]
    rows = _rows(conn, f"SELECT [WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR], [PCS], [SLOT_HALF], [SLOT_NOTE] "
                       f"FROM [{t}] WITH (NOLOCK) {w} ORDER BY [WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR]", params)
    return {"source": src, "rows": rows}


def _same(a, b) -> bool:
    if a is None or b is None:
        return (a in (None, "", 0)) and (b in (None, "", 0))
    try:
        return abs(float(a) - float(b)) < 1e-6
    except (TypeError, ValueError):
        return str(a) == str(b)


def check(engine, working: str = "ARS_LISTING_WORKING") -> Dict[str, Any]:
    """Replay the current run's count on the working table (nothing written) and list
    the walls whose step figures differ from what the run stored."""
    with engine.connect() as conn:
        t = _t("wall", "current")
        if not R._exists(conn, t):
            raise ValueError("No current slot count — run Listing with Slot counter On")
        stored = _rows(conn, f"SELECT * FROM [{t}] WITH (NOLOCK)")
    if not stored:
        raise ValueError("The current slot count is empty")
    f = stored[0]
    s = SC.Settings(display_pct=float(f.get("DISPLAY_PCT") or 0.6), default_acs=float(f.get("DEFAULT_ACS") or 18),
                    half_from=float(f.get("HALF_FROM") or 0), live_rule=str(f.get("LIVE_RULE") or "fill"),
                    plan_basis=str(f.get("PLAN_BASIS") or "category"), plan_zero=str(f.get("PLAN_ZERO") or "skip"),
                    option_growth=bool(f.get("OPTION_GROWTH")))
    mixf = {}
    for r in stored:
        if r.get("MIX_F"):
            mixf[r["MAJ_CAT"]] = float(r["MIX_F"])
    after = str(f.get("SLOT_STAGE") or "END") == "END"
    res = R.count(engine, None, working, s, after_alloc=after, mix_mode=str(f.get("MIX_MODE") or "st_maj_rng"),
                  mixf_by_cat=mixf, stage=str(f.get("SLOT_STAGE") or "END"), write=False)
    again = {(r["WERKS"], r["MAJ_CAT"]): r for r in res.get("wall_rows", [])}
    diffs: List[Dict[str, Any]] = []
    for r in stored:
        k = (r["WERKS"], r["MAJ_CAT"])
        n = again.pop(k, None)
        if n is None:
            diffs.append({"WERKS": k[0], "MAJ_CAT": k[1], "COLUMN": "(wall)", "STORED": "counted", "REPLAY": "missing"})
            continue
        for c in CHECK_COLS:
            if c in r and not _same(r.get(c), n.get(c)):
                diffs.append({"WERKS": k[0], "MAJ_CAT": k[1], "COLUMN": c, "STORED": r.get(c), "REPLAY": n.get(c)})
    for k in again:
        diffs.append({"WERKS": k[0], "MAJ_CAT": k[1], "COLUMN": "(wall)", "STORED": "missing", "REPLAY": "counted"})
    return {"walls": len(stored), "replayed": len(res.get("wall_rows", [])), "differences": diffs,
            "same": not diffs, "session_id": f.get("SESSION_ID"), "stage": f.get("SLOT_STAGE"),
            "seconds": res.get("seconds")}
