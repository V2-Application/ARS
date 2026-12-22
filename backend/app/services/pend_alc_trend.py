"""Pending Allocation › Trend — how pending moved over a date range, at a chosen level,
and the ledger rows behind any figure (user, 2026-11-19).

Rebuilt from ARS_PEND_ALC itself — no snapshot table, nothing written. Every ledger row is
one allocation and carries its own dates:
  + allocated   at APPROVED_AT   ALLOC_QTY + any adhoc QTY cut on it (= what was approved)
  − DO          at LAST_DO_AT    the row's DO_QTY. A DO covers a row in one go (live
                                 2026-11-19: no open row part-shipped, 42 h approve → DO
                                 on average), so the last DO time dates the whole qty
  − adhoc close at the close     the PEND_QTY a closed row still had; the date is the
                                 ADHOC_CLOSE operation that closed it (Operations Log)
  − adhoc cut   at the cut       a QTY adhoc close that left the row open (2026-11-19)
Pending at the end of a day = the sum of all of the above up to that day. Over every row it
is today's open PEND_QTY exactly (live 2026-11-19: 110,311,784 allocated − 106,808,434 DO −
630,395 adhoc-closed = 2,872,955 open). Reverts need nothing: a reverted approve deletes its
rows, a reverted DO puts DO_QTY / LAST_DO_AT back, a reverted adhoc close is skipped.

Adhoc dates come from the operations with OP_DATE ≥ From only: a row settled before From adds
nothing to the range either way, and a cut made before From is already inside ALLOC_QTY, so
the old (large) operations are never parsed for a recent range.
"""
from __future__ import annotations

import datetime as _dt
import threading
from array import array
import time
from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy import text

from app.services.pend_alc_service import OPERATIONS_TABLE, PEND_ALC_TABLE, src_rdc_sql

# level → the ledger columns that make one row of the report (blank and NULL are one value).
# The page offers MAJ_CAT, Option and VAR_ART (all stores, user 2026-11-19); a click on a
# key opens it store-wise (ST_*), and store-wise rows go on down to the ledger rows.
LEVELS: Dict[str, Tuple[str, ...]] = {
    "MAJ_CAT":    ("MAJ_CAT",),
    "OPT":        ("MAJ_CAT", "GEN_ART_NUMBER", "CLR"),
    "VAR_ART":    ("MAJ_CAT", "GEN_ART_NUMBER", "CLR", "ARTICLE_NUMBER"),
    "ST_MAJ_CAT": ("ST_CD", "MAJ_CAT"),
    "ST_OPT":     ("ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"),
    "ST_VAR_ART": ("ST_CD", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "ARTICLE_NUMBER"),
}
MAIN_LEVELS = ("MAJ_CAT", "OPT", "VAR_ART")
LEVEL_LABEL = {
    "MAJ_CAT": "MAJ_CAT", "OPT": "Option (GEN_ART + CLR)", "VAR_ART": "VAR_ART",
    "ST_MAJ_CAT": "Store-wise MAJ_CAT", "ST_OPT": "Store-wise option", "ST_VAR_ART": "Store-wise VAR_ART",
}
# where a key cell drills to: all stores → store-wise; store-wise → one level finer; the last
# level opens the ledger rows
NEXT_LEVEL = {"MAJ_CAT": "ST_MAJ_CAT", "OPT": "ST_OPT", "VAR_ART": "ST_VAR_ART",
              "ST_MAJ_CAT": "ST_OPT", "ST_OPT": "ST_VAR_ART", "ST_VAR_ART": None}
BUCKETS = ("DAY", "WEEK", "MONTH")
METRICS = ("PEND", "ALLOC", "DO", "CLOSED")
# filter name → ledger column (exact match, blank = '')
KEY_FILTERS = {"st_cd": "ST_CD", "maj_cat": "MAJ_CAT", "gen_art": "GEN_ART_NUMBER",
               "clr": "CLR", "article": "ARTICLE_NUMBER"}
# every list filter, in the order the page shows them (clr is set by a drill only)
LIST_FILTERS = ("src_rdc", "st_cd", "maj_cat", "gen_art", "clr", "article", "way", "alloc_type", "source")
# the filters that get a value list on the page; long lists are cut to VALUES_CAP
VALUE_FIELDS = ("src_rdc", "st_cd", "maj_cat", "gen_art", "article", "way", "alloc_type", "source")
# How a row was allocated (user 2026-11-20: "allocated in multiple way"): SOURCE, then the mode
# when it says more, then the type when not FRESH. Live since 1-Nov: AUTO TBL / AUTO RL / AUTO TBC
# (listing allocation by option status), MANUAL (Manual Entry), MANUAL GRT (GRT ALC), 1SZ (1SZ Check).
# FA & CONS lines (central pending, 2026-11-30): FACONS FA / CONS (an approved FA & CONS allocation
# session), FACONS_MANUAL FA / CONS (an approved FA & CONS manual-add request), MANUAL FA / CONS
# (Manual Entry). ALLOC_MODE FACONS adds nothing (the source already says it).
WAY_ORDER = ("AUTO RL", "AUTO TBC", "AUTO TBL", "MANUAL", "MANUAL GRT", "1SZ",
             "FACONS FA", "FACONS CONS", "FACONS_MANUAL FA", "FACONS_MANUAL CONS", "MANUAL FA", "MANUAL CONS")


def way_sql(alias: str = "P") -> str:
    a = f"{alias}."
    src = f"ISNULL({a}SOURCE, 'AUTO')"
    return (f"({src} + CASE WHEN ISNULL({a}ALLOC_MODE, '') IN ('', {src}, 'FACONS') THEN '' "
            f"ELSE ' ' + {a}ALLOC_MODE END "
            f"+ CASE WHEN UPPER(ISNULL({a}ALLOC_TYPE, '')) IN ('GRT', 'FA', 'CONS') "
            f"THEN ' ' + UPPER({a}ALLOC_TYPE) ELSE '' END)")


def way_list(found) -> List[str]:
    """The ways in a fixed order (known ones first), so a way keeps its place everywhere."""
    found = [w for w in dict.fromkeys(found) if w is not None]
    return [w for w in WAY_ORDER if w in found] + sorted(w for w in found if w not in WAY_ORDER)
CAPPED_FIELDS = ("gen_art", "article")

MAX_BUCKETS = 120          # a longer range goes by week or month
# every report row is sent (user 2026-11-20: "NEED COMPLETE DATA" — the page had shown the top
# 20,000); this is only a guard for memory: a VAR_ART view of 14 days is ~2 lakh rows
MAX_KEYS = 500000
MAX_ROWS = 5000            # ledger rows sent by the rows view
MAX_FILTER_VALUES = 1000   # values over all list filters (SQL Server takes 2,100 parameters)
VALUES_CAP = 2000          # GEN_ART / VAR_ART values listed (most pending at the end first)
OPENING = _dt.date(1900, 1, 1)     # bucket of everything before From
AT_END = _dt.date(9999, 12, 31)    # pending at the end of To, with its age
AGE_BANDS = (("age_1", "0–1 day"), ("age_3", "2–3 days"), ("age_7", "4–7 days"), ("age_8", "8+ days"))


class TrendInputError(ValueError):
    """A request the report refuses (plain text for a 400)."""


# ── buckets ───────────────────────────────────────────────────────────────
def _bucket_start(d: _dt.date, bucket: str) -> _dt.date:
    if bucket == "WEEK":
        return d - _dt.timedelta(days=d.weekday())          # Monday
    if bucket == "MONTH":
        return d.replace(day=1)
    return d


def _next_start(d: _dt.date, bucket: str) -> _dt.date:
    if bucket == "WEEK":
        return d + _dt.timedelta(days=7)
    if bucket == "MONTH":
        return (d.replace(day=28) + _dt.timedelta(days=4)).replace(day=1)
    return d + _dt.timedelta(days=1)


def bucket_list(date_from: _dt.date, date_to: _dt.date, bucket: str) -> List[dict]:
    """[{b, from, to, label}] — b = the bucket's own start (what SQL groups by); from / to are
    clipped to the range, so a week or month cut by From / To says which days it covers."""
    out, s = [], _bucket_start(date_from, bucket)
    while s <= date_to:
        n = _next_start(s, bucket)
        f, t = max(s, date_from), min(n - _dt.timedelta(days=1), date_to)
        if bucket == "DAY":
            label = f.strftime("%d-%b")
        elif bucket == "WEEK":
            label = f"{f.strftime('%d-%b')} – {t.strftime('%d-%b')}"
        else:
            label = f.strftime("%b-%y") + ("" if (f.day == 1 and n - _dt.timedelta(days=1) == t)
                                            else f" ({f.day}–{t.day})")
        out.append({"b": s.isoformat(), "from": f.isoformat(), "to": t.isoformat(), "label": label})
        s = n
        if len(out) > MAX_BUCKETS:
            raise TrendInputError(
                f"{date_from:%d-%b-%Y} to {date_to:%d-%b-%Y} by {bucket.lower()} is more than "
                f"{MAX_BUCKETS} columns — pick Week or Month, or a shorter range")
    return out


def _bucket_sql(x: str, bucket: str, t0: str, t1: str) -> str:
    """SQL for the bucket of datetime `x`: before From → OPENING, from To's next day → NULL."""
    d = f"CAST({x} AS DATE)"
    if bucket == "WEEK":     # 1900-01-01 was a Monday
        inner = f"DATEADD(DAY, -(DATEDIFF(DAY, '19000101', {d}) % 7), {d})"
    elif bucket == "MONTH":
        inner = f"DATEFROMPARTS(YEAR({x}), MONTH({x}), 1)"
    else:
        inner = d
    return (f"CASE WHEN {x} < {t0} THEN CAST('19000101' AS DATE) "
            f"WHEN {x} >= {t1} THEN NULL ELSE {inner} END")


# ── inputs ────────────────────────────────────────────────────────────────
def _as_date(v, name: str) -> _dt.date:
    if isinstance(v, _dt.datetime):
        return v.date()
    if isinstance(v, _dt.date):
        return v
    try:
        return _dt.date.fromisoformat(str(v).strip()[:10])
    except Exception:
        raise TrendInputError(f"{name} '{v}' is not a date (YYYY-MM-DD)")


def _vals(v) -> List[str]:
    """CSV text or a list → trimmed values; '(blank)' stands for an empty key."""
    if v is None:
        return []
    items = v if isinstance(v, (list, tuple, set)) else str(v).split(",")
    out = []
    for s in items:
        s = "" if s is None else str(s).strip()
        if s == "(blank)":
            out.append("")
        elif s:
            out.append(s)
    return list(dict.fromkeys(out))


def filter_expr(name: str, alias: str = "P") -> str:
    """The ledger expression a list filter compares with (the same on every query)."""
    a = f"{alias}."
    if name == "src_rdc":
        return src_rdc_sql(alias)
    if name == "alloc_type":
        return f"(CASE WHEN ISNULL({a}ALLOC_TYPE, '') = '' THEN 'FRESH' ELSE {a}ALLOC_TYPE END)"
    if name == "source":
        return f"ISNULL({a}SOURCE, 'AUTO')"
    if name == "way":
        return way_sql(alias)
    return f"ISNULL({a}[{KEY_FILTERS[name]}], N'')"


def normalise_filters(f: Optional[dict]) -> dict:
    """{src_rdc, st_cd, maj_cat, gen_art, clr, article, alloc_type, source: [..]} — a stable,
    sorted shape (also the cache key). Type / Source are lists too (Source has AUTO, MANUAL,
    1SZ on the live ledger, 2026-11-19)."""
    f = f or {}
    out = {k: sorted(_vals(f.get(k))) for k in LIST_FILTERS}
    out["alloc_type"] = sorted({v.upper() for v in out["alloc_type"]})
    out["source"] = sorted({v.upper() for v in out["source"]})
    out["way"] = sorted({v.upper() for v in out["way"]})
    if sum(len(out[k]) for k in LIST_FILTERS) > MAX_FILTER_VALUES:
        raise TrendInputError(f"More than {MAX_FILTER_VALUES} filter values — narrow the filters")
    return out


def _in_sql(name: str, f: dict, params: dict, alias: str = "P") -> Optional[str]:
    """`expr IN (:f_name_0, ...)` for a set list filter (values bound), else None."""
    vs = f.get(name) or []
    if not vs:
        return None
    names = []
    for i, v in enumerate(vs):
        params[f"f_{name}_{i}"] = v
        names.append(f":f_{name}_{i}")
    return f"{filter_expr(name, alias)} IN ({', '.join(names)})"


def _filter_sql(f: dict, params: dict, alias: str = "P") -> str:
    parts = [p for p in (_in_sql(n, f, params, alias) for n in LIST_FILTERS) if p]
    return "".join(f" AND {p}" for p in parts)


def _lit(d: _dt.date) -> str:
    """A date as a SQL literal — only ever built from a date object, never from text."""
    return f"CAST('{d:%Y%m%d}' AS DATETIME)"


def _prepare(conn, t0: _dt.date, t1: _dt.date) -> None:
    """#pt_row: per ledger row touched by an adhoc close since From — its close time, all its
    cuts since From and the cuts before To's next day (live ADHOC_CLOSE operations only)."""
    conn.execute(text("IF OBJECT_ID('tempdb..#pt_row') IS NOT NULL DROP TABLE #pt_row"))
    conn.execute(text("""CREATE TABLE #pt_row (id BIGINT NOT NULL PRIMARY KEY, close_at DATETIME NULL,
                         cut_total FLOAT NOT NULL, cut_to_end FLOAT NOT NULL, last_cut_at DATETIME NULL)"""))
    conn.execute(text(f"""
        INSERT INTO #pt_row (id, close_at, cut_total, cut_to_end, last_cut_at)
        SELECT e.id,
               MAX(CASE WHEN e.closed = 1 THEN e.at END),
               SUM(e.cut),
               SUM(CASE WHEN e.at < {_lit(t1)} THEN e.cut ELSE 0 END),
               MAX(CASE WHEN e.cut > 0 THEN e.at END)
          FROM (SELECT TRY_CAST(JSON_VALUE(j.[value], '$.pend_alc_id') AS BIGINT) AS id,
                       o.OP_DATE AS at,
                       -- payloads before 2026-11-19 list closed rows only
                       ISNULL(TRY_CAST(JSON_VALUE(j.[value], '$.is_closed_now') AS BIT), 1) AS closed,
                       ISNULL(TRY_CAST(JSON_VALUE(j.[value], '$.alloc_cut') AS FLOAT), 0) AS cut
                  FROM {OPERATIONS_TABLE} o WITH (NOLOCK)
                 CROSS APPLY OPENJSON(o.PAYLOAD, '$.pend_updates') j
                 WHERE o.OP_TYPE = 'ADHOC_CLOSE' AND o.REVERTED_AT IS NULL
                   AND o.OP_DATE >= {_lit(t0)} AND ISJSON(o.PAYLOAD) = 1) e
         WHERE e.id IS NOT NULL
         GROUP BY e.id"""))


def _row_sql(keys: Sequence[str], t0s: str, t1s: str, to_day: _dt.date, fsql: str,
             extra: str = "") -> str:
    """One ledger row with its qty and dates; only rows that are not settled before From.
    `extra` = more select items (', a AS x, ...')."""
    k = ", ".join(f"ISNULL(P.[{c}], N'') AS k{i + 1}" for i, c in enumerate(keys))
    k += "".join(f", N'' AS k{i + 1}" for i in range(len(keys), 5))
    k += extra
    closed_left = "P.IS_CLOSED = 1 AND P.PEND_QTY > 0"
    c_at = "COALESCE(w.close_at, P.LAST_DO_AT, P.APPROVED_AT)"
    d_at = "COALESCE(P.LAST_DO_AT, P.APPROVED_AT)"
    return f"""
        SELECT {k},
               P.ID AS id, P.APPROVED_AT AS a_at,
               P.ALLOC_QTY + ISNULL(w.cut_total, 0) AS a_q,
               {d_at} AS d_at, P.DO_QTY AS d_q,
               CASE WHEN {closed_left} THEN {c_at} END AS c_at,
               CASE WHEN {closed_left} THEN P.PEND_QTY ELSE 0 END AS c_q,
               P.ALLOC_QTY + ISNULL(w.cut_total, 0)
                 - CASE WHEN {d_at} < {t1s} THEN P.DO_QTY ELSE 0 END
                 - CASE WHEN {closed_left} AND {c_at} < {t1s} THEN P.PEND_QTY ELSE 0 END
                 - ISNULL(w.cut_to_end, 0) AS p_end,
               DATEDIFF(DAY, P.APPROVED_AT, CAST('{to_day:%Y%m%d}' AS DATE)) AS age
          FROM {PEND_ALC_TABLE} P WITH (NOLOCK)
          LEFT JOIN #pt_row w ON w.id = P.ID
         WHERE P.APPROVED_AT < {t1s}
           AND (P.IS_CLOSED = 0 OR P.APPROVED_AT >= {t0s} OR P.LAST_DO_AT >= {t0s}
                OR w.close_at >= {t0s} OR w.last_cut_at >= {t0s}){fsql}"""


# ── the report ────────────────────────────────────────────────────────────
def build_trend(conn, date_from, date_to, level: str = "MAJ_CAT", bucket: str = "DAY",
                filters: Optional[dict] = None, scope_sql: str = "",
                max_keys: int = MAX_KEYS) -> dict:
    """The trend at one level. Returns
      buckets: [{b, from, to, label}]
      totals:  opening, alloc, do, closed (adhoc close + cut), closing, keys, rows_pend, age bands
      series:  per bucket {b, alloc, do, closed, pend_end} over every key (the chart)
      table:   every key (up to max_keys), largest pending at the end first, kept column-wise:
               keys (one list per key column), figs (opening, alloc, do, closed, closing,
               rows_pend, age bands — arrays), oldest, and the movements per key × bucket × way
               (mv). emit_rows() turns it into the page's answer for one trend measure;
               row_dicts() into one dict per row (tests).
      keys_total, truncated."""
    level = (level or "MAJ_CAT").upper()
    bucket = (bucket or "DAY").upper()
    if level not in LEVELS:
        raise TrendInputError(f"Level '{level}' is not one of {', '.join(LEVELS)}")
    if bucket not in BUCKETS:
        raise TrendInputError(f"Group by '{bucket}' must be Day, Week or Month")
    d0, d1 = _as_date(date_from, "From"), _as_date(date_to, "To")
    if d0 > d1:
        raise TrendInputError(f"From {d0:%d-%b-%Y} is after To {d1:%d-%b-%Y}")
    f = normalise_filters(filters)
    blist = bucket_list(d0, d1, bucket)
    t1d = d1 + _dt.timedelta(days=1)
    t0s, t1s = _lit(d0), _lit(t1d)
    keys = LEVELS[level]
    params: dict = {}
    fsql = _filter_sql(f, params) + (scope_sql or "")
    started = time.time()

    _prepare(conn, d0, t1d)
    for t in ("#pt_kb", "#pt_k", "#pt_top"):
        conn.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    kcols = ", ".join(f"k{i} NVARCHAR(60) COLLATE DATABASE_DEFAULT NOT NULL" for i in range(1, 6))
    conn.execute(text(f"""CREATE TABLE #pt_kb ({kcols}, w NVARCHAR(40) COLLATE DATABASE_DEFAULT NOT NULL,
        b DATE NOT NULL, a FLOAT NOT NULL, d FLOAT NOT NULL, c FLOAT NOT NULL, x FLOAT NOT NULL,
        p FLOAT NOT NULL, n INT NOT NULL, o DATETIME NULL,
        age_1 FLOAT NOT NULL, age_3 FLOAT NOT NULL, age_7 FLOAT NOT NULL, age_8 FLOAT NOT NULL)"""))
    K = "r.k1, r.k2, r.k3, r.k4, r.k5"
    bk = lambda x: _bucket_sql(x, bucket, t0s, t1s)   # noqa: E731
    wx = way_sql("P")
    # one pass over the ledger: each row gives its allocation, its DO, its adhoc close and —
    # when pending at the end of To — that pending with its age (bucket AT_END); w = how it was
    # allocated, so every figure also splits by way
    conn.execute(text(f"""
        INSERT INTO #pt_kb (k1, k2, k3, k4, k5, w, b, a, d, c, x, p, n, o, age_1, age_3, age_7, age_8)
        SELECT {K}, r.w, v.b, SUM(v.a), SUM(v.d), SUM(v.c), 0, SUM(v.p), SUM(v.n), MIN(v.o),
               SUM(v.p1), SUM(v.p3), SUM(v.p7), SUM(v.p8)
          FROM ({_row_sql(keys, t0s, t1s, d1, fsql, f", {wx} AS w")}) r
         CROSS APPLY (VALUES
               ({bk('r.a_at')}, r.a_q, 0.0, 0.0, 0.0, 0, CAST(NULL AS DATETIME), 0.0, 0.0, 0.0, 0.0),
               (CASE WHEN r.d_q <> 0 THEN {bk('r.d_at')} END, 0.0, r.d_q, 0.0, 0.0, 0, NULL, 0.0, 0.0, 0.0, 0.0),
               (CASE WHEN r.c_q <> 0 THEN {bk('r.c_at')} END, 0.0, 0.0, r.c_q, 0.0, 0, NULL, 0.0, 0.0, 0.0, 0.0),
               (CASE WHEN r.p_end > 0.0001 THEN CAST('99991231' AS DATE) END, 0.0, 0.0, 0.0, r.p_end, 1, r.a_at,
                CASE WHEN r.age <= 1 THEN r.p_end ELSE 0.0 END,
                CASE WHEN r.age BETWEEN 2 AND 3 THEN r.p_end ELSE 0.0 END,
                CASE WHEN r.age BETWEEN 4 AND 7 THEN r.p_end ELSE 0.0 END,
                CASE WHEN r.age >= 8 THEN r.p_end ELSE 0.0 END)
         ) v(b, a, d, c, p, n, o, p1, p3, p7, p8)
         WHERE v.b IS NOT NULL
         GROUP BY {K}, r.w, v.b"""), params)
    # adhoc cuts (the row stays open) — dated by their own operation
    kx = ", ".join(f"ISNULL(P.[{c}], N'') AS k{i + 1}" for i, c in enumerate(keys))
    kx += "".join(f", N'' AS k{i + 1}" for i in range(len(keys), 5))
    conn.execute(text(f"""
        INSERT INTO #pt_kb (k1, k2, k3, k4, k5, w, b, a, d, c, x, p, n, o, age_1, age_3, age_7, age_8)
        SELECT {K}, r.w, r.b, 0, 0, 0, SUM(r.cut), 0, 0, NULL, 0, 0, 0, 0
          FROM (SELECT {kx}, {wx} AS w, {bk('o.OP_DATE')} AS b,
                       ISNULL(TRY_CAST(JSON_VALUE(j.[value], '$.alloc_cut') AS FLOAT), 0) AS cut
                  FROM {OPERATIONS_TABLE} o WITH (NOLOCK)
                 CROSS APPLY OPENJSON(o.PAYLOAD, '$.pend_updates') j
                  JOIN {PEND_ALC_TABLE} P WITH (NOLOCK)
                    ON P.ID = TRY_CAST(JSON_VALUE(j.[value], '$.pend_alc_id') AS BIGINT)
                 WHERE o.OP_TYPE = 'ADHOC_CLOSE' AND o.REVERTED_AT IS NULL
                   AND o.OP_DATE >= {t0s} AND o.OP_DATE < {t1s} AND ISJSON(o.PAYLOAD) = 1{fsql}) r
         WHERE r.cut > 0 AND r.b IS NOT NULL
         GROUP BY {K}, r.w, r.b"""), params)

    conn.execute(text(f"""
        SELECT k1, k2, k3, k4, k5,
               SUM(CASE WHEN b = '19000101' THEN a - d - c - x ELSE 0 END) AS opening,
               SUM(CASE WHEN b > '19000101' AND b < '99991231' THEN a ELSE 0 END) AS alloc,
               SUM(CASE WHEN b > '19000101' AND b < '99991231' THEN d ELSE 0 END) AS do_q,
               SUM(CASE WHEN b > '19000101' AND b < '99991231' THEN c + x ELSE 0 END) AS closed,
               SUM(CASE WHEN b < '99991231' THEN a - d - c - x ELSE 0 END) AS closing,
               SUM(p) AS p_end, SUM(n) AS rows_pend, MIN(o) AS oldest,
               SUM(age_1) AS age_1, SUM(age_3) AS age_3, SUM(age_7) AS age_7, SUM(age_8) AS age_8
          INTO #pt_k
          FROM #pt_kb GROUP BY k1, k2, k3, k4, k5"""))

    tot = conn.execute(text("""
        SELECT COUNT(*), SUM(opening), SUM(alloc), SUM(do_q), SUM(closed), SUM(closing),
               SUM(rows_pend), SUM(age_1), SUM(age_3), SUM(age_7), SUM(age_8), MIN(oldest)
          FROM #pt_k""")).fetchone()
    keys_total = int(tot[0] or 0)
    totals = {"keys": keys_total, "opening": float(tot[1] or 0), "alloc": float(tot[2] or 0),
              "do": float(tot[3] or 0), "closed": float(tot[4] or 0), "closing": float(tot[5] or 0),
              "rows_pend": int(tot[6] or 0), "age_1": float(tot[7] or 0), "age_3": float(tot[8] or 0),
              "age_7": float(tot[9] or 0), "age_8": float(tot[10] or 0),
              "oldest": tot[11].isoformat(sep=" ", timespec="minutes") if tot[11] else None}
    totals["change"] = totals["closing"] - totals["opening"]
    # the same by way, over every key
    by_way = {}
    for r in conn.execute(text("""
        SELECT w, SUM(CASE WHEN b = '19000101' THEN a - d - c - x ELSE 0 END),
               SUM(CASE WHEN b > '19000101' AND b < '99991231' THEN a ELSE 0 END),
               SUM(CASE WHEN b > '19000101' AND b < '99991231' THEN d ELSE 0 END),
               SUM(CASE WHEN b > '19000101' AND b < '99991231' THEN c + x ELSE 0 END),
               SUM(CASE WHEN b < '99991231' THEN a - d - c - x ELSE 0 END), SUM(n)
          FROM #pt_kb GROUP BY w""")).fetchall():
        by_way[r[0]] = {"opening": float(r[1] or 0), "alloc": float(r[2] or 0), "do": float(r[3] or 0),
                        "closed": float(r[4] or 0), "closing": float(r[5] or 0), "rows_pend": int(r[6] or 0)}
    ways = way_list(by_way)
    totals["by_way"] = by_way

    # the chart: movement per bucket over every key, pending at each bucket's end, by way too
    mvw: Dict[str, Dict[str, tuple]] = {}
    for r in conn.execute(text("""
        SELECT b, w, SUM(a), SUM(d), SUM(c + x) FROM #pt_kb
         WHERE b > '19000101' AND b < '99991231' GROUP BY b, w""")).fetchall():
        mvw.setdefault(r[0].isoformat(), {})[r[1]] = (float(r[2] or 0), float(r[3] or 0), float(r[4] or 0))
    series, run = [], totals["opening"]
    run_w = {w: by_way[w]["opening"] for w in ways}
    for bl in blist:
        cell = mvw.get(bl["b"], {})
        a = sum(v[0] for v in cell.values())
        d = sum(v[1] for v in cell.values())
        c = sum(v[2] for v in cell.values())
        run += a - d - c
        per_w = {}
        for w in ways:
            wa, wd, wc = cell.get(w, (0.0, 0.0, 0.0))
            run_w[w] += wa - wd - wc
            if wa or wd or wc or abs(run_w[w]) > 1e-6:
                per_w[w] = (wa, wd, wc, round(run_w[w], 3))
        series.append({"b": bl["b"], "label": bl["label"], "alloc": a, "do": d, "closed": c,
                       "pend_end": run, "ways": per_w})

    # the rows: every key (max_keys is a memory guard only), largest pending at the end first,
    # then the biggest movers. Kept column-wise — arrays, not a dict per row — so a VAR_ART view
    # of ~2 lakh keys stays small in the 10-minute cache; kid = the row's place.
    conn.execute(text(f"""
        SELECT TOP ({int(max_keys)})
               ROW_NUMBER() OVER (ORDER BY closing DESC, alloc + do_q + closed DESC, k1, k2, k3, k4, k5) - 1 AS kid,
               k1, k2, k3, k4, k5
          INTO #pt_top FROM #pt_k
         ORDER BY closing DESC, alloc + do_q + closed DESC, k1, k2, k3, k4, k5"""))
    on5 = " AND ".join(f"t.k{i} = x.k{i}" for i in range(1, 6))
    nk = len(keys)
    shared: Dict[str, str] = {}            # one copy of each repeated text (MAJ_CAT, CLR, times)
    kcols: List[List[str]] = [[] for _ in range(nk)]
    figs = {f: array("d") for f in ROW_FIGS}
    oldest: List[Optional[str]] = []
    for h in conn.execute(text(f"""
        SELECT {", ".join(f"x.k{i + 1}" for i in range(nk))}, x.opening, x.alloc, x.do_q, x.closed, x.closing,
               x.rows_pend, x.age_1, x.age_3, x.age_7, x.age_8, x.oldest
          FROM #pt_k x JOIN #pt_top t ON {on5}
         ORDER BY t.kid""")):
        for i in range(nk):
            v = h[i]
            kcols[i].append(shared.setdefault(v, v))
        for j, f_ in enumerate(ROW_FIGS):
            figs[f_].append(float(h[nk + j] or 0))
        o = h[nk + len(ROW_FIGS)]
        o = o.isoformat(sep=" ", timespec="minutes") if o else None
        oldest.append(shared.setdefault(o, o) if o else None)
    n = len(oldest)
    # movements: key × bucket (-1 = before From) × way → allocated, DO, adhoc closed / cut
    bidx = {bl["b"]: j for j, bl in enumerate(blist)}
    bidx[OPENING.isoformat()] = -1
    widx = {w: i for i, w in enumerate(ways)}
    counts = array("i", bytes(4 * n))
    mb, mw, ma, md, mc = array("h"), array("b"), array("d"), array("d"), array("d")
    for r in conn.execute(text(f"""
        SELECT t.kid, x.b, x.w, SUM(x.a), SUM(x.d), SUM(x.c + x.x)
          FROM #pt_kb x JOIN #pt_top t ON {on5}
         WHERE x.b < '99991231'
         GROUP BY t.kid, x.b, x.w
         ORDER BY t.kid""")):
        j = bidx.get(str(r[1])[:10])
        if j is None or r[2] not in widx:
            continue
        counts[r[0]] += 1
        mb.append(j); mw.append(widx[r[2]])
        ma.append(float(r[3] or 0)); md.append(float(r[4] or 0)); mc.append(float(r[5] or 0))
    starts = array("i", bytes(4 * (n + 1)))
    for i in range(n):
        starts[i + 1] = starts[i] + counts[i]
    for t in ("#pt_kb", "#pt_k", "#pt_top", "#pt_row"):
        conn.execute(text(f"IF OBJECT_ID('tempdb..{t}') IS NOT NULL DROP TABLE {t}"))
    return {
        "level": level, "level_label": LEVEL_LABEL[level], "key_cols": list(keys),
        "next_level": NEXT_LEVEL[level], "bucket": bucket,
        "date_from": d0.isoformat(), "date_to": d1.isoformat(), "filters": f,
        "buckets": blist, "totals": totals, "series": series, "ways": ways,
        "table": {"n": n, "keys": kcols, "figs": figs, "oldest": oldest,
                  "mv": (starts, mb, mw, ma, md, mc)},
        "keys_total": keys_total, "truncated": keys_total > n, "max_keys": int(max_keys),
        "took_s": round(time.time() - started, 1),
    }


# the figures of a report row, in the order they are read and sent
ROW_FIGS = ("opening", "alloc", "do", "closed", "closing", "rows_pend", "age_1", "age_3", "age_7", "age_8")
METRIC_PART = {"ALLOC": 0, "DO": 1, "CLOSED": 2, "PEND": 3}


def _n(v: float):
    """A figure for the page: whole numbers as int (smaller JSON), the rest to 3 places."""
    return int(v) if v.is_integer() else round(v, 3)


def _row_ways(table: dict, i: int, part: int, nb: int) -> Dict[int, List[float]]:
    """One row's trend by way for a measure: {way index: [value per bucket]}, ways with a value.
    part 0 / 1 / 2 = allocated / DO / adhoc closed in each bucket; 3 = pending at each end."""
    starts, mb, mw, ma, md, mc = table["mv"]
    per: Dict[int, List[float]] = {}
    if part == 3:
        opening: Dict[int, float] = {}
        for x in range(starts[i], starts[i + 1]):
            v = ma[x] - md[x] - mc[x]
            w = mw[x]
            if mb[x] < 0:
                opening[w] = opening.get(w, 0.0) + v
                continue
            lst = per.get(w)
            if lst is None:
                lst = per[w] = [0.0] * nb
            lst[mb[x]] += v
        for w in set(opening) | set(per):
            lst = per.get(w) or [0.0] * nb
            run = opening.get(w, 0.0)
            for j in range(nb):
                run += lst[j]
                lst[j] = round(run, 3)
            per[w] = lst
    else:
        src = (ma, md, mc)[part]
        for x in range(starts[i], starts[i + 1]):
            v = src[x]
            if not v or mb[x] < 0:
                continue
            w = mw[x]
            lst = per.get(w)
            if lst is None:
                lst = per[w] = [0.0] * nb
            lst[mb[x]] += v
    return {w: lst for w, lst in sorted(per.items()) if any(abs(v) > 1e-6 for v in lst)}


def emit_rows(out: dict, metric: str) -> dict:
    """The page's rows for one trend measure, column-wise (a VAR_ART view has ~2 lakh rows):
      n, keys [one list per key column], one list per figure (ROW_FIGS), oldest,
      trend  n × buckets values, row by row,
      w1     per row: the way index (into ways) when one way makes the row's trend, -1 none,
             -2 several — then tw[str(row)] = [[way index, value per bucket], …]
    The page adds change = closing − opening."""
    table, nb = out["table"], len(out["buckets"])
    n, part = table["n"], METRIC_PART[metric]
    trend: List[float] = [0.0] * (n * nb)
    w1 = [-1] * n
    tw: Dict[str, list] = {}
    for i in range(n):
        per = _row_ways(table, i, part, nb)
        if not per:
            continue
        base = i * nb
        for lst in per.values():
            for j in range(nb):
                trend[base + j] += lst[j]
        if len(per) == 1:
            w1[i] = next(iter(per))
        else:
            w1[i] = -2
            tw[str(i)] = [[w, [_n(v) for v in lst]] for w, lst in per.items()]
    rows = {"n": n, "keys": table["keys"], "oldest": table["oldest"],
            "trend": [_n(round(v, 3)) for v in trend], "w1": w1, "tw": tw}
    for f in ROW_FIGS:
        rows[f] = [_n(v) for v in table["figs"][f]]
    return rows


def row_dicts(out: dict) -> List[dict]:
    """The rows as one dict each, the way the page builds them (tests, small views): k1..k5,
    figures, change, oldest, t_pend / t_alloc / t_do / t_closed, aw (allocated by way)."""
    table, nb, ways = out["table"], len(out["buckets"]), out["ways"]
    rows = []
    for i in range(table["n"]):
        r = {f"k{c + 1}": table["keys"][c][i] for c in range(len(table["keys"]))}
        r.update({f: _n(table["figs"][f][i]) for f in ROW_FIGS})
        r["change"] = _n(table["figs"]["closing"][i] - table["figs"]["opening"][i])
        r["oldest"] = table["oldest"][i]
        for name, metric in (("t_pend", "PEND"), ("t_alloc", "ALLOC"), ("t_do", "DO"), ("t_closed", "CLOSED")):
            per = _row_ways(table, i, METRIC_PART[metric], nb)
            r[name] = [_n(round(sum(lst[j] for lst in per.values()), 3)) for j in range(nb)]
        r["aw"] = {ways[w]: _n(sum(lst)) for w, lst in _row_ways(table, i, 0, nb).items()}
        r["_i"] = i
        rows.append(r)
    return rows


def row_way_series(out: dict, i: int, metric: str) -> Dict[str, List[float]]:
    """Row i's trend by way for a measure: {way: [value per bucket]} (ways with any value)."""
    per = _row_ways(out["table"], i, METRIC_PART[metric], len(out["buckets"]))
    return {out["ways"][w]: [_n(v) for v in lst] for w, lst in per.items()}


# ── the rows behind a figure ──────────────────────────────────────────────
# Column filters, the search and the sort run on the server over EVERY row (user 2026-11-20:
# "filter and sort can work with all data not only within 5000"); only the first MAX_ROWS rows
# in that order are sent. Each column: (SQL over the row set r, kind). kind text / num / date.
ROW_COLS: Dict[str, Tuple[str, str]] = {
    "pend_alc_id": ("r.id", "num"),
    "session_id": ("r.session_id", "text"),
    "source": ("r.source", "text"),
    "alloc_type": ("r.alloc_type", "text"),
    "alloc_mode": ("r.alloc_mode", "text"),
    "way": ("r.way", "text"),
    "src_rdc": ("r.src_rdc", "text"),
    "rdc": ("r.rdc", "text"),
    "st_cd": ("r.st_cd", "text"),
    "maj_cat": ("r.maj_cat", "text"),
    "gen_art": ("r.gen_art", "text"),
    "clr": ("r.clr", "text"),
    "article": ("r.article", "text"),
    "approved_at": ("r.a_at", "date"),
    "alloc_orig": ("r.a_q", "num"),
    "cut": ("r.cut", "num"),
    "alloc_qty": ("r.alloc_qty", "num"),
    "do_qty": ("r.d_q", "num"),
    "do_at": ("r.do_at", "date"),
    "do_number": ("r.do_number", "text"),
    "bdc_qty": ("r.bdc_qty", "num"),
    "bdc_at": ("r.bdc_at", "date"),
    "status": ("r.status", "text"),
    "closed_at": ("r.closed_at", "date"),
    "pend_end": ("r.p_end", "num"),
    "pend_now": ("r.pend_now", "num"),
    "days": ("r.days", "num"),
    "remarks": ("r.remarks", "text"),
}
# the columns whose filter offers a value list (dates filter by sort only; the row ID is unique)
ROW_LIST_COLS = tuple(k for k, (_, kind) in ROW_COLS.items() if kind != "date" and k != "pend_alc_id")
ROW_LIST_CAP = 1000        # values listed per column (most rows first); typing still searches all
STATUS_LABEL = {"OPEN": "Open", "SHIPPED": "Shipped (DO)", "ADHOC_CLOSED": "Adhoc closed"}


def _like(tok: str) -> str:
    """A search word for LIKE, its wildcards taken literally."""
    return "%" + tok.replace("[", "[[]").replace("%", "[%]").replace("_", "[_]") + "%"


def _as_text(expr: str, kind: str) -> str:
    if kind == "num":
        return f"CONVERT(NVARCHAR(40), CAST({expr} AS DECIMAL(19, 3)))"
    if kind == "date":
        return f"CONVERT(NVARCHAR(16), {expr}, 120)"
    return f"ISNULL({expr}, N'')"


def _num_of(v) -> Optional[float]:
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except Exception:
        return None


def _col_filter_sql(key: str, f: dict, params: dict, cols: Optional[dict] = None) -> Optional[str]:
    """One GhTable column filter ({sel, q, mode, min, minOp, max, maxOp, blank}) as SQL — the
    same test as the page's passColumn (ColumnFilter.jsx). cols: {key: (SQL, text|num|date)},
    default this module's rows table (Reconciliation's detail passes its own)."""
    cols = cols or ROW_COLS
    if key not in cols or not isinstance(f, dict):
        return None
    expr, kind = cols[key]
    parts = []
    is_blank = f"ISNULL({expr}, N'') = N''" if kind == "text" else f"{expr} IS NULL"
    if f.get("blank") == "blank":
        parts.append(is_blank)
    elif f.get("blank") == "notblank":
        parts.append(f"NOT ({is_blank})")
    pn = f"cf_{key}"
    num = expr if kind == "num" else f"TRY_CAST({expr} AS FLOAT)"
    for side, op_key, strict, loose in (("min", "minOp", ">", ">="), ("max", "maxOp", "<", "<=")):
        v = _num_of(f.get(side)) if f.get(side) is not None else None
        if v is None:
            continue
        params[f"{pn}_{side}"] = v
        parts.append(f"{num} {strict if f.get(op_key) == strict else loose} :{pn}_{side}")
    sel = [("" if s is None else str(s)) for s in (f.get("sel") or [])]
    q = str(f.get("q") or "").strip()
    match = None
    if sel:
        names = []
        if kind == "num":
            vals = [_num_of(s) for s in sel]
            for i, v in enumerate(x for x in vals if x is not None):
                params[f"{pn}_s{i}"] = v
                names.append(f":{pn}_s{i}")
            match = f"{expr} IN ({', '.join(names)})" if names else "1 = 0"
        else:
            for i, v in enumerate(sel):
                params[f"{pn}_s{i}"] = v
                names.append(f":{pn}_s{i}")
            match = f"{_as_text(expr, kind)} IN ({', '.join(names)})"
    elif q:
        toks = [t.strip() for t in q.split(",") if t.strip()]
        if toks:
            ors = []
            for i, t in enumerate(toks):
                params[f"{pn}_q{i}"] = _like(t)
                ors.append(f"{_as_text(expr, kind)} LIKE :{pn}_q{i}")
            match = "(" + " OR ".join(ors) + ")"
    if match:
        parts.append(f"NOT ({match})" if f.get("mode") == "out" else match)
    return " AND ".join(f"({p})" for p in parts) if parts else None


def _search_sql(q: str, params: dict, cols: Optional[dict] = None) -> Optional[str]:
    """The table's search box: any word (comma = or) in any column."""
    toks = [t.strip() for t in (q or "").split(",") if t.strip()]
    if not toks:
        return None
    ors = []
    for i, t in enumerate(toks):
        params[f"gq_{i}"] = _like(t)
        ors += [f"{_as_text(e, k)} LIKE :gq_{i}" for e, k in (cols or ROW_COLS).values()]
    return "(" + " OR ".join(ors) + ")"


def _rows_base(d0: _dt.date, d1: _dt.date, fsql: str, which: str) -> str:
    """Every ledger row of the range with what the rows table shows (status, days, …)."""
    t1d = d1 + _dt.timedelta(days=1)
    t1s = _lit(t1d)
    extra = f""",
               P.SESSION_ID AS session_id, ISNULL(P.SOURCE, 'AUTO') AS source,
               {filter_expr('alloc_type')} AS alloc_type, P.ALLOC_MODE AS alloc_mode, {way_sql('P')} AS way,
               {src_rdc_sql('P')} AS src_rdc, P.RDC AS rdc, P.ST_CD AS st_cd, P.MAJ_CAT AS maj_cat,
               P.GEN_ART_NUMBER AS gen_art, P.CLR AS clr, P.ARTICLE_NUMBER AS article,
               ISNULL(w.cut_total, 0) AS cut, P.ALLOC_QTY AS alloc_qty, P.LAST_DO_AT AS do_at,
               P.DO_NUMBER AS do_number, P.BDC_QTY AS bdc_qty, P.LAST_BDC_AT AS bdc_at,
               P.REMARKS AS remarks,
               CASE WHEN P.IS_CLOSED = 0 THEN 'OPEN' WHEN P.PEND_QTY > 0.0001 THEN 'ADHOC_CLOSED' ELSE 'SHIPPED' END AS status_code,
               CASE WHEN P.IS_CLOSED = 0 THEN N'{STATUS_LABEL['OPEN']}' WHEN P.PEND_QTY > 0.0001 THEN N'{STATUS_LABEL['ADHOC_CLOSED']}'
                    ELSE N'{STATUS_LABEL['SHIPPED']}' END AS status,
               CASE WHEN P.IS_CLOSED = 0 THEN NULL
                    WHEN P.PEND_QTY > 0.0001 THEN COALESCE(w.close_at, P.LAST_DO_AT, P.APPROVED_AT)
                    ELSE P.LAST_DO_AT END AS closed_at,
               CASE WHEN P.IS_CLOSED = 0 THEN P.PEND_QTY ELSE 0 END AS pend_now"""
    base = _row_sql(("ST_CD",), _lit(d0), t1s, d1, fsql, extra)
    pend_only = " WHERE b.p_end > 0.0001" if which == "PEND" else ""
    # days pending: approve → shipped / closed, or the end of To while still pending (whole days)
    return f"""(SELECT b.*, DATEDIFF(MINUTE, b.a_at,
                   CASE WHEN b.closed_at IS NOT NULL AND b.closed_at < {t1s} THEN b.closed_at ELSE {t1s} END) / 1440 AS days
              FROM ({base}) b{pend_only})"""


def _fmt_val(v, kind: str) -> str:
    """A value as the page's filter shows it (String(value) in the browser)."""
    if v is None:
        return ""
    if kind == "num":
        f = float(v)
        return str(int(f)) if f == int(f) else repr(round(f, 3))
    return str(v)


def trend_rows(conn, date_from, date_to, filters: Optional[dict] = None, scope_sql: str = "",
               which: str = "ALL", max_rows: int = MAX_ROWS, col_filters: Optional[dict] = None,
               q: str = "", sort_key: str = "approved_at", sort_dir: str = "asc",
               with_values: bool = False, values_conn=None) -> dict:
    """The ledger rows that make a trend figure — each with its whole life: approved, DO,
    adhoc cut / close, and its pending at the end of To. which: ALL = every row in the range
    (pending at From, allocated, shipped or closed in it); PEND = pending at the end of To.
    col_filters / q / sort apply over every row, then the first max_rows are sent; totals are
    over every row that passes. with_values: each column's value list (rows that pass the OTHER
    column filters and the search), read on values_conn (a second connection, in parallel)."""
    which = (which or "ALL").upper()
    if which not in ("ALL", "PEND"):
        raise TrendInputError("which must be ALL or PEND")
    d0, d1 = _as_date(date_from, "From"), _as_date(date_to, "To")
    if d0 > d1:
        raise TrendInputError(f"From {d0:%d-%b-%Y} is after To {d1:%d-%b-%Y}")
    f = normalise_filters(filters)
    t1d = d1 + _dt.timedelta(days=1)
    params: dict = {}
    fsql = _filter_sql(f, params) + (scope_sql or "")
    col_filters = {k: v for k, v in (col_filters or {}).items() if k in ROW_COLS}
    conds = {k: c for k, c in ((k, _col_filter_sql(k, v, params)) for k, v in col_filters.items()) if c}
    search = _search_sql(q, params)
    where_all = " AND ".join([*conds.values(), *([search] if search else [])]) or "1 = 1"
    sort_key = sort_key if sort_key in ROW_COLS else "approved_at"
    sexpr, skind = ROW_COLS[sort_key]
    sdir = "DESC" if str(sort_dir).lower() == "desc" else "ASC"
    blank_last = f"CASE WHEN ISNULL({sexpr}, N'') = N'' THEN 1 ELSE 0 END" if skind == "text" \
        else f"CASE WHEN {sexpr} IS NULL THEN 1 ELSE 0 END"
    src = _rows_base(d0, d1, fsql, which)

    def read_values(c):
        _prepare(c, d0, t1d)
        flags = {k: f"CASE WHEN {v} THEN 1 ELSE 0 END" for k, v in conds.items()}
        if search:
            flags["__q"] = f"CASE WHEN {search} THEN 1 ELSE 0 END"
        sel_flags = "".join(f", {e} AS f_{k}" for k, e in flags.items())

        def ok(name):
            others = [f"z.f_{o}" for o in flags if o != name]
            return " * ".join(others) if others else "1"
        vals = ", ".join(f"('{k}', {_as_text('z.' + ROW_COLS[k][0][2:], ROW_COLS[k][1])}, {ok(k)})"
                         for k in ROW_LIST_COLS)
        got = c.execute(text(f"""
            SELECT fld, v, n, nv, s1, s2, s3, s4, s5, s6 FROM (
                SELECT x.fld, x.v, COUNT(*) AS n, COUNT(*) OVER (PARTITION BY x.fld) AS nv,
                       ROW_NUMBER() OVER (PARTITION BY x.fld ORDER BY COUNT(*) DESC, x.v) AS rn,
                       SUM(z.a_q) AS s1, SUM(z.cut) AS s2, SUM(z.d_q) AS s3, SUM(z.bdc_qty) AS s4,
                       SUM(z.p_end) AS s5, SUM(z.pend_now) AS s6
                  FROM (SELECT r.*{sel_flags} FROM {src} r) z
                 CROSS APPLY (VALUES {vals}, ('__all', N'', {ok('__all')})) x(fld, v, ok)
                 WHERE x.ok = 1
                 GROUP BY x.fld, x.v) y
             WHERE y.rn <= :cap OR y.fld = '__all'"""), {**params, "cap": ROW_LIST_CAP}).fetchall()
        c.execute(text("IF OBJECT_ID('tempdb..#pt_row') IS NOT NULL DROP TABLE #pt_row"))
        return got

    values_out, totals_row = None, None
    pool = None
    if with_values:
        if values_conn is not None:
            import concurrent.futures as _cf
            pool = _cf.ThreadPoolExecutor(max_workers=1)
            fut = pool.submit(read_values, values_conn)
        else:
            fut = None
    _prepare(conn, d0, t1d)
    head = conn.execute(text(f"""
        SELECT TOP ({int(max_rows)}) r.id, r.session_id, r.source, r.alloc_mode, r.alloc_type, r.way,
               r.src_rdc, r.rdc, r.st_cd, r.maj_cat, r.gen_art, r.clr, r.article, r.a_at, r.a_q, r.cut,
               r.alloc_qty, r.d_q, r.do_at, r.do_number, r.bdc_qty, r.bdc_at, r.status_code, r.status,
               r.closed_at, r.p_end, r.pend_now, r.days, r.remarks
          FROM {src} r
         WHERE {where_all}
         ORDER BY {blank_last}, {sexpr} {sdir}, r.id"""), params).fetchall()
    conn.execute(text("IF OBJECT_ID('tempdb..#pt_row') IS NOT NULL DROP TABLE #pt_row"))
    if with_values:
        got = fut.result() if fut is not None else read_values(conn)
        if pool is not None:
            pool.shutdown(wait=False)
        values_out = {k: {"values": [], "counts": [], "total": 0, "capped": False} for k in ROW_LIST_COLS}
        for fld, v, n, nv, *sums in got:
            if fld == "__all":
                totals_row = (int(n or 0), *[float(s or 0) for s in sums])
                continue
            e = values_out[fld]
            e["values"].append(_fmt_val(v, ROW_COLS[fld][1]) if ROW_COLS[fld][1] != "num" else _fmt_val(_num_of(v), "num"))
            e["counts"].append(int(n or 0))
            e["total"] = int(nv or 0)
        for e in values_out.values():
            e["capped"] = e["total"] > len(e["values"])
    if totals_row is None:
        _prepare(conn, d0, t1d)
        t = conn.execute(text(f"""
            SELECT COUNT(*), SUM(r.a_q), SUM(r.cut), SUM(r.d_q), SUM(r.bdc_qty), SUM(r.p_end), SUM(r.pend_now)
              FROM {src} r WHERE {where_all}"""), params).fetchone()
        conn.execute(text("IF OBJECT_ID('tempdb..#pt_row') IS NOT NULL DROP TABLE #pt_row"))
        totals_row = (int(t[0] or 0), *[float(x or 0) for x in t[1:]])

    def ts(v):
        return v.isoformat(sep=" ", timespec="minutes") if v else None

    rows = [{
        "pend_alc_id": int(r[0]), "session_id": r[1], "source": r[2], "alloc_mode": r[3],
        "alloc_type": r[4], "way": r[5], "src_rdc": r[6], "rdc": r[7], "st_cd": r[8], "maj_cat": r[9],
        "gen_art": r[10], "clr": r[11], "article": r[12], "approved_at": ts(r[13]),
        "alloc_orig": float(r[14] or 0), "cut": float(r[15] or 0), "alloc_qty": float(r[16] or 0),
        "do_qty": float(r[17] or 0), "do_at": ts(r[18]), "do_number": r[19] or "",
        "bdc_qty": float(r[20] or 0), "bdc_at": ts(r[21]), "status_code": r[22], "status": r[23],
        "closed_at": ts(r[24]), "pend_end": float(r[25] or 0), "pend_now": float(r[26] or 0),
        "days": int(r[27]) if r[27] is not None else None, "remarks": r[28] or "",
    } for r in head]
    n_total = totals_row[0]
    return {"rows": rows, "rows_total": n_total, "pend_end_total": totals_row[5],
            "totals": {"alloc_orig": totals_row[1], "cut": totals_row[2], "do_qty": totals_row[3],
                       "bdc_qty": totals_row[4], "pend_end": totals_row[5], "pend_now": totals_row[6]},
            "values": values_out, "truncated": n_total > len(rows), "max_rows": int(max_rows),
            "which": which, "sort": {"key": sort_key, "dir": sdir.lower()},
            "date_from": d0.isoformat(), "date_to": d1.isoformat(), "filters": f}


# ── the filter lists: distinct values, cascading ─────────────────────────
def filter_values(conn, date_from, date_to, filters: Optional[dict] = None, scope_sql: str = "",
                  cap: int = VALUES_CAP) -> dict:
    """The page's filter lists over the ledger rows of the range (the trend's own rows), each
    value with its rows and its pending at the end of To. Lists cascade (Table Standard 5.7):
    a filter's list counts the rows every OTHER filter leaves, never its own. GEN_ART / VAR_ART
    are cut to `cap` values, most pending at the end first; `total` says how many there are.
    One pass over the ledger (~13 s live for 14 days, 2026-11-19)."""
    d0, d1 = _as_date(date_from, "From"), _as_date(date_to, "To")
    if d0 > d1:
        raise TrendInputError(f"From {d0:%d-%b-%Y} is after To {d1:%d-%b-%Y}")
    f = normalise_filters(filters)
    t1d = d1 + _dt.timedelta(days=1)
    params: dict = {"cap": int(cap)}
    started = time.time()
    _prepare(conn, d0, t1d)
    # each set filter becomes a 0 / 1 flag on the row; a list takes the rows whose OTHER flags are 1
    flags = {}
    for n in LIST_FILTERS:
        cond = _in_sql(n, f, params)
        if cond:
            flags[n] = f"CASE WHEN {cond} THEN 1 ELSE 0 END"
    extra = "".join(f", {filter_expr(n)} AS v_{n}" for n in VALUE_FIELDS)
    extra += "".join(f", {e} AS f_{n}" for n, e in flags.items())
    base = _row_sql(("ST_CD",), _lit(d0), _lit(t1d), d1, scope_sql or "", extra)

    def ok(name):
        others = [f"r.f_{o}" for o in flags if o != name]
        return " * ".join(others) if others else "1"

    vals = ", ".join(f"('{n}', r.v_{n}, {ok(n)})" for n in VALUE_FIELDS)
    capped = ", ".join(f"'{n}'" for n in CAPPED_FIELDS)
    got = conn.execute(text(f"""
        SELECT fld, v, n, p, nv FROM (
            SELECT x.fld, x.v, COUNT(*) AS n,
                   SUM(CASE WHEN r.p_end > 0.0001 THEN r.p_end ELSE 0 END) AS p,
                   COUNT(*) OVER (PARTITION BY x.fld) AS nv,
                   ROW_NUMBER() OVER (PARTITION BY x.fld
                       ORDER BY SUM(CASE WHEN r.p_end > 0.0001 THEN r.p_end ELSE 0 END) DESC,
                                COUNT(*) DESC, x.v) AS rn
              FROM ({base}) r
             CROSS APPLY (VALUES {vals}) x(fld, v, ok)
             WHERE x.ok = 1
             GROUP BY x.fld, x.v) z
         WHERE z.fld NOT IN ({capped}) OR z.rn <= :cap"""), params).fetchall()
    conn.execute(text("IF OBJECT_ID('tempdb..#pt_row') IS NOT NULL DROP TABLE #pt_row"))
    fields = {n: {"values": [], "total": 0, "capped": False} for n in VALUE_FIELDS}
    for fld, v, n, p, nv in got:
        e = fields[fld]
        e["values"].append([v if v is not None else "", int(n or 0), round(float(p or 0), 3)])
        e["total"] = int(nv or 0)
    for e in fields.values():
        e["values"].sort(key=lambda r: r[0])
        e["capped"] = e["total"] > len(e["values"])
    return {"fields": fields, "date_from": d0.isoformat(), "date_to": d1.isoformat(),
            "filters": f, "cap": int(cap), "took_s": round(time.time() - started, 1)}


# ── a short cache: the same view again (another metric, back from a drill) answers at once ──
_CACHE: Dict[tuple, Tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
CACHE_TTL_S = 600
CACHE_MAX = 12   # trend views + filter lists (the lists are small)
CACHE_ROWS = 600000   # report rows over all cached views (~0.4 KB each): the oldest view goes first


def cache_get(key: tuple) -> Optional[dict]:
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < CACHE_TTL_S:
            return hit[1]
        _CACHE.pop(key, None)
    return None


def cache_put(key: tuple, value: dict) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), value)
        rows = lambda: sum((v[1].get("table") or {}).get("n", 0) for v in _CACHE.values())   # noqa: E731
        while len(_CACHE) > 1 and (len(_CACHE) > CACHE_MAX or rows() > CACHE_ROWS):
            _CACHE.pop(min(_CACHE, key=lambda k: _CACHE[k][0]))
