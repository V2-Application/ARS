"""
Get Data — change history of a sync job's local table (user, 2026-12-16).

A job with "Keep change history" on compares the table it just replaced with the new one, row by row on the job's key
columns, and saves only what differs into GD_CHANGE_LOG: key, column, old value, new value (CHANGED), and one line per
key that came (NEW) or went (GONE). So "article 1124014051018: MAJ_CAT L_LEGGING -> B-L_LEGGING on 11 Dec" stays known
for HISTORY_DAYS days, without keeping full copies. Keep archive (get_data_archive) is separate; neither needs the other.

    when            Full replace only, right after the swap: the old table is still there as <TABLE>__OLD. The load is
                    done by then, so a failed history never fails it - the run says "Warning: change history ..."
    first load      nothing to compare when the table was not there before
    watched         every column of the table except the job's left-out list (HISTORY_SKIP) and the keys. A column that
                    is new in the table is watched from the next load (it has no old value yet); one that is gone is named
    same value      as SQL Server sees it: capitals and spaces at the end do not count, and for text blank = empty.
                    Decimals by value (199.00 = 199.000), floats rounded to 6 places
    keys            a key that is empty or repeated can't be matched: those rows are left out and the run says how many
    very big loads  at most MAX_SAVED values per load, columns with the fewest changes first; a column left out for
                    that is named with its count (a changed source view can move every row of a column at once)
    times           CHANGED_AT is IST

The Changes tab (Get Data › Archive) reads it: filters, search and sort run on the server over every change.
Spec: frontend/public/docs/manual/get_data.md › Keep change history.
"""
from __future__ import annotations

import json
import time
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence, Tuple

from loguru import logger
from sqlalchemy import text

from app.database.session import get_data_engine
from app.services import get_data_archive as gda
from app.services.get_data_schema import CHANGE_TABLE, JOB_TABLE, RUN_TABLE, ensure_tables
from app.services.get_data_snowflake import GetDataError, json_safe
from app.services.pend_alc_trend import _as_text, _col_filter_sql, _search_sql     # GhTable filters as SQL

DAYS_MIN, DAYS_MAX, DAYS_DEFAULT = 1, 3650, 365
MAX_SAVED = 5_000_000        # values saved per load at most
VALUE_MAX = 1000             # characters of a value kept
KEY_MAX = 400
PURGE_BATCH = 50_000
KEY_CHECK_ROWS = 5_000_000   # a bigger table's key is not checked when the job is saved (the run checks it)
THREADS = "OPTION (MAXDOP 4)"
TYPES = {"CHANGED": "Changed", "NEW": "New", "GONE": "Gone"}
MAX_ROWS = 2000              # rows sent to the page (the rest via filters or the download)
LIST_CAP = 1000              # values listed per column filter
DEFAULT_RANGE = 30           # days shown when the page names no dates
NUMBER = ("int", "dec", "bit")


# ── settings ─────────────────────────────────────────────────────────────────
def _names(raw: Any) -> List[str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip().startswith("[") else raw.split(",")
        except ValueError:
            raw = raw.split(",")
    out: List[str] = []
    for n in raw or []:
        s = str(n or "").strip().strip('"').strip("[]").strip()
        if s and s.upper() not in {x.upper() for x in out}:
            out.append(s)
    return out


def clean_settings(p: Dict[str, Any], mode: str, keys: Sequence[str]) -> Dict[str, Any]:
    """The change-history part of a job form: {hist_on, hist_days, hist_skip}."""
    on = bool(p.get("history_on"))
    raw = p.get("history_days")
    try:
        days = int(raw) if raw not in (None, "") else DAYS_DEFAULT
    except (TypeError, ValueError):
        raise GetDataError("Keep change history: days must be a whole number.")
    if not DAYS_MIN <= days <= DAYS_MAX:
        raise GetDataError(f"Keep change history: days must be between {DAYS_MIN} and {DAYS_MAX}.")
    skip = _names(p.get("history_skip"))
    for n in skip:
        if not gda._COL_NAME.match(n):
            raise GetDataError(f"Keep change history: '{n}' is not a column name.")
    if on and mode != "replace":
        raise GetDataError("Keep change history works with Full replace only.")
    if on and not keys:
        raise GetDataError("Keep change history needs a key column, e.g. ARTICLE_NUMBER or ST_CD: "
                           "what makes a row the same row in two loads.")
    return {"hist_on": 1 if on else 0, "hist_days": days, "hist_skip": json.dumps(skip) if skip else None}


def table_columns(table: str) -> List[str]:
    """The data columns of a local table, for the form's list ([] when it is not there)."""
    with get_data_engine().connect() as c:
        return [x["name"] for x in gda.columns(c, table) if x["name"].upper() not in gda.META_COLS]


def local_keys(job: Dict[str, Any]) -> List[str]:
    """The job's key columns under their local names (KEY_COLS holds Snowflake names)."""
    keys = job.get("KEY_COLS")
    keys = json.loads(keys) if isinstance(keys, str) and keys else (keys or [])
    cmap = job.get("COLUMN_MAP")
    cmap = json.loads(cmap) if isinstance(cmap, str) and cmap else (cmap or [])
    by = {str(e.get("source")).upper(): e.get("name") for e in cmap if isinstance(e, dict) and e.get("name")}
    return [str(by.get(str(k).upper()) or k) for k in keys]


def check_keys(table: str, keys: Sequence[str]) -> None:
    """Refuse a key that repeats in the table there is now, when the job is saved: with it most rows could not be
    matched. Says nothing for a table that is missing, too big or without these columns (the run checks them)."""
    with get_data_engine().connect() as c:
        by = {x["name"].upper(): x["name"] for x in gda.columns(c, table)}
        if not keys or any(k.upper() not in by for k in keys):
            return
        rows = int(c.execute(text("SELECT ISNULL(SUM(rows), 0) FROM sys.partitions "
                                  "WHERE object_id = OBJECT_ID(:t) AND index_id IN (0, 1)"),
                             {"t": gda.ref(table)}).scalar() or 0)
        if not 0 < rows <= KEY_CHECK_ROWS:
            return
        ks = ", ".join(gda.q(by[k.upper()]) for k in keys)
        many = int(c.execute(text(f"SELECT COUNT_BIG(*) FROM (SELECT {ks} FROM {gda.ref(table)} GROUP BY {ks} "
                                  f"HAVING COUNT_BIG(*) > 1) x")).scalar() or 0)
    if many:
        raise GetDataError(f"Keep change history: {' + '.join(keys)} is not one row each in {table} - {many:,} "
                           f"value{'s' if many != 1 else ''} repeat. Add another key column.")


# ── comparing two loads ──────────────────────────────────────────────────────
def as_text(alias: str, col: Dict[str, Any]) -> str:
    """A value as it is kept in the history (and compared, when the two tables hold different kinds)."""
    x = f"{alias}.{gda.q(col['name'])}"
    k = gda.kind(col)
    if k == "float":
        return (f"COALESCE(CONVERT(NVARCHAR({VALUE_MAX}), TRY_CAST({x} AS DECIMAL(38, 6))), "
                f"CONVERT(NVARCHAR({VALUE_MAX}), {x}))")
    if k == "date":
        return f"CONVERT(NVARCHAR({VALUE_MAX}), {x}, 23)"
    if k == "dt":
        zeros = {"datetime2": "0" * int(col.get("s") or 0), "datetime": "000"}.get(col["type"], "")
        s = f"CONVERT(NVARCHAR({VALUE_MAX}), {x}, 121)"
        return f"REPLACE({s}, N'.{zeros}', N'')" if zeros else s
    if col["type"] in ("varbinary", "binary"):
        return f"CONVERT(NVARCHAR({VALUE_MAX}), SUBSTRING({x}, 1, 400), 1)"
    return f"CONVERT(NVARCHAR({VALUE_MAX}), {x})"


def differs(a: Dict[str, Any], b: Dict[str, Any]) -> str:
    """The SQL test "old value <> new value" for a column of the old (o) and the new (n) table."""
    ka, kb = gda.kind(a), gda.kind(b)
    x, y = f"o.{gda.q(a['name'])}", f"n.{gda.q(b['name'])}"
    if ka == "str" and kb == "str":
        return f"ISNULL({x}, '') <> ISNULL({y}, '')"
    same = (ka in NUMBER and kb in NUMBER) or (ka in ("date", "dt") and kb in ("date", "dt")) or (
        ka == kb == "other" and a["type"] == b["type"])
    if not same and ka in (*NUMBER, "float") and kb in (*NUMBER, "float"):
        x, y, same = f"ROUND(CAST({x} AS FLOAT), 6)", f"ROUND(CAST({y} AS FLOAT), 6)", True
    if same:
        return f"({x} <> {y} OR ({x} IS NULL AND {y} IS NOT NULL) OR ({x} IS NOT NULL AND {y} IS NULL))"
    return f"ISNULL({as_text('o', a)}, N'') <> ISNULL({as_text('n', b)}, N'')"


class Plan:
    """The SQL of one compare: which columns, how rows are matched. No database in here."""

    def __init__(self, old: str, new: str, ocols: List[Dict[str, Any]], ncols: List[Dict[str, Any]],
                 keys: Sequence[str], skip: Sequence[str]):
        o = {c["name"].upper(): c for c in ocols if c["name"].upper() not in gda.META_COLS}
        n = {c["name"].upper(): c for c in ncols if c["name"].upper() not in gda.META_COLS}
        up = [k.upper() for k in keys]
        left_out = {s.upper() for s in skip}
        self.lost_keys = [k for k in keys if k.upper() not in o]
        if any(k not in n for k in up):
            raise GetDataError("key column " + ", ".join(k for k in keys if k.upper() not in n)
                               + " is not in the table")
        self.added = [c["name"] for u, c in n.items() if u not in o and u not in left_out and u not in up]
        self.dropped = [c["name"] for u, c in o.items() if u not in n and u not in left_out and u not in up]
        self.cols = [(o[u], c) for u, c in n.items() if u in o and u not in up and u not in left_out]
        if self.lost_keys:
            return
        self.old, self.new = gda.ref(old), gda.ref(new)
        ok, nk = [], []
        for k in up:
            same = gda.kind(o[k]) == gda.kind(n[k]) or (gda.kind(o[k]) in NUMBER and gda.kind(n[k]) in NUMBER)
            ok.append(f"o.{gda.q(o[k]['name'])}" if same else as_text("o", o[k]))
            nk.append(f"n.{gda.q(n[k]['name'])}" if same else as_text("n", n[k]))
        self.on = " AND ".join(f"{a} = {b}" for a, b in zip(ok, nk))
        self.o_full = " AND ".join(f"{a} IS NOT NULL" for a in ok)
        self.n_full = " AND ".join(f"{b} IS NOT NULL" for b in nk)
        self.names = [f"k{i}" for i in range(len(up))]
        self.o_sel = ", ".join(f"{a} AS {x}" for a, x in zip(ok, self.names))
        self.n_sel = ", ".join(f"{b} AS {x}" for b, x in zip(nk, self.names))
        self.o_grp, self.n_grp = ", ".join(ok), ", ".join(nk)
        self.o_dup = " AND ".join(f"d.{x} = {a}" for a, x in zip(ok, self.names))
        self.n_dup = " AND ".join(f"d.{x} = {b}" for b, x in zip(nk, self.names))
        self.o_key = self._key([as_text("o", o[k]) for k in up])
        self.n_key = self._key([as_text("n", n[k]) for k in up])

    @staticmethod
    def _key(parts: List[str]) -> str:
        sep = ", N' | ', "
        return f"LEFT({parts[0]}, {KEY_MAX})" if len(parts) == 1 else \
            f"LEFT(CONCAT({sep.join(parts)}), {KEY_MAX})"

    def dup_sql(self) -> str:
        """Keys that repeat in either table. No bound values: a parameterised SELECT … INTO #temp runs in its own
        scope and the table would be gone (same as get_data_archive._compare_sql)."""
        return (f"SELECT * INTO #gdh_dup FROM ("
                f"SELECT {self.o_sel} FROM {self.old} o WHERE {self.o_full} GROUP BY {self.o_grp} HAVING COUNT_BIG(*) > 1 "
                f"UNION SELECT {self.n_sel} FROM {self.new} n WHERE {self.n_full} GROUP BY {self.n_grp} "
                f"HAVING COUNT_BIG(*) > 1) x {THREADS}")

    def _not_dup(self, side: str, dups: int) -> str:
        return f" AND NOT EXISTS (SELECT 1 FROM #gdh_dup d WHERE {self.o_dup if side == 'o' else self.n_dup})" \
            if dups else ""

    def empty_sql(self) -> str:
        return (f"SELECT (SELECT COUNT_BIG(*) FROM {self.old} o WHERE NOT ({self.o_full})) + "
                f"(SELECT COUNT_BIG(*) FROM {self.new} n WHERE NOT ({self.n_full}))")

    def count_sql(self, dups: int) -> str:
        sums = "".join(f", SUM(CAST(CASE WHEN {differs(a, b)} THEN 1 ELSE 0 END AS BIGINT))" for a, b in self.cols)
        return (f"SELECT COUNT_BIG(*){sums} FROM {self.old} o JOIN {self.new} n ON {self.on} "
                f"WHERE 1 = 1{self._not_dup('o', dups)} {THREADS}")

    def _only(self, side: str, dups: int) -> str:
        """FROM … WHERE of the keys only in the new (n) or only in the old (o) table."""
        mine, other, full = (f"{self.new} n", f"{self.old} o", self.n_full) if side == "n" else \
            (f"{self.old} o", f"{self.new} n", self.o_full)
        return (f"FROM {mine} WHERE {full} AND NOT EXISTS (SELECT 1 FROM {other} WHERE {self.on})"
                f"{self._not_dup(side, dups)}")

    def only_count_sql(self, side: str, dups: int) -> str:
        return f"SELECT COUNT_BIG(*) {self._only(side, dups)} {THREADS}"

    _INTO = (f"INSERT INTO {{log}} (JOB_ID, RUN_ID, CHANGED_AT, CHANGE_TYPE, KEY_VALUE, COLUMN_NAME, "
             f"OLD_VALUE, NEW_VALUE) SELECT :job, :run, :at, ")

    def only_insert_sql(self, side: str, dups: int) -> str:
        kind, key = ("NEW", self.n_key) if side == "n" else ("GONE", self.o_key)
        return (self._INTO.format(log=gda.ref(CHANGE_TABLE))
                + f"N'{kind}', {key}, NULL, NULL, NULL {self._only(side, dups)} {THREADS}")

    def change_insert_sql(self, cols: Sequence[int], dups: int) -> str:
        vals = ", ".join(f"({self._lit(self.cols[i][1]['name'])}, CASE WHEN {differs(*self.cols[i])} THEN 1 ELSE 0 END, "
                         f"{as_text('o', self.cols[i][0])}, {as_text('n', self.cols[i][1])})" for i in cols)
        return (self._INTO.format(log=gda.ref(CHANGE_TABLE))
                + f"N'CHANGED', {self.n_key}, v.c, v.a, v.b FROM {self.old} o JOIN {self.new} n ON {self.on} "
                  f"CROSS APPLY (VALUES {vals}) v(c, d, a, b) WHERE v.d = 1{self._not_dup('o', dups)} {THREADS}")

    @staticmethod
    def _lit(name: str) -> str:
        return "N'" + name.replace("'", "''").replace(":", "\\:") + "'"


def choose(counts: Sequence[int], limit: int) -> Tuple[List[int], List[int]]:
    """(saved, left out) positions: the smallest counts first, while the total stays within limit."""
    saved, big, total = [], [], 0
    for i in sorted((i for i, n in enumerate(counts) if n), key=lambda i: (counts[i], i)):
        if total + counts[i] <= limit:
            saved.append(i)
            total += counts[i]
        else:
            big.append(i)
    return sorted(saved), sorted(big)


def _compare_once(job: Dict[str, Any], run_id: int, old: str, new: str) -> Dict[str, Any]:
    """One transaction: count what changed, then save it. Rolls back as a whole on error."""
    with get_data_engine().begin() as c:
        ocols, ncols = gda.columns(c, old), gda.columns(c, new)
        if not ocols or not ncols:
            raise GetDataError("the table of the last load is not there any more")
        plan = Plan(old, new, ocols, ncols, local_keys(job), _names(job.get("HISTORY_SKIP")))
        out: Dict[str, Any] = {"added": plan.added, "dropped": plan.dropped, "lost_keys": plan.lost_keys,
                               "changed": {}, "too_big": {}, "new": 0, "gone": 0, "saved": 0, "dups": 0, "empty": 0}
        if plan.lost_keys:
            return out
        c.execute(text("IF OBJECT_ID('tempdb..#gdh_dup') IS NOT NULL DROP TABLE #gdh_dup"))
        c.execute(text(plan.dup_sql()))
        dups = out["dups"] = int(c.execute(text("SELECT COUNT_BIG(*) FROM #gdh_dup")).scalar() or 0)
        out["empty"] = int(c.execute(text(plan.empty_sql())).scalar() or 0)
        counts = [int(v or 0) for v in c.execute(text(plan.count_sql(dups))).fetchone()][1:]
        out["new"] = int(c.execute(text(plan.only_count_sql("n", dups))).scalar() or 0)
        out["gone"] = int(c.execute(text(plan.only_count_sql("o", dups))).scalar() or 0)
        n = len(plan.cols)
        saved, big = choose([*counts, out["new"], out["gone"]], MAX_SAVED)
        at = c.execute(text("SELECT CAST(SYSDATETIME() AS DATETIME2(0))")).scalar()      # IST
        bind = {"job": int(job["JOB_ID"]), "run": int(run_id), "at": at}
        cols = [i for i in saved if i < n]
        if cols:
            c.execute(text(plan.change_insert_sql(cols, dups)), bind)
        if n in saved:
            c.execute(text(plan.only_insert_sql("n", dups)), bind)
        if n + 1 in saved:
            c.execute(text(plan.only_insert_sql("o", dups)), bind)
        c.execute(text("DROP TABLE #gdh_dup"))
        label = [b["name"] for _, b in plan.cols] + ["new rows", "gone rows"]
        out["changed"] = {label[i]: counts[i] for i in cols}
        out["too_big"] = {label[i]: (*counts, out["new"], out["gone"])[i] for i in big}
        out["saved"] = int(c.execute(text(f"SELECT COUNT_BIG(*) FROM {gda.ref(CHANGE_TABLE)} "
                                          f"WHERE JOB_ID = :job AND CHANGED_AT = :at AND RUN_ID = :run"), bind).scalar() or 0)
    return out


def purge(job_id: int, days: int) -> int:
    """Delete this job's changes older than its days kept, in small batches."""
    total = 0
    while True:
        with get_data_engine().begin() as c:
            n = c.execute(text(f"DELETE TOP ({PURGE_BATCH}) FROM {gda.ref(CHANGE_TABLE)} WHERE JOB_ID = :j "
                               f"AND CHANGED_AT < DATEADD(DAY, :d, SYSDATETIME())"),
                          {"j": int(job_id), "d": -int(days)}).rowcount
        total += max(int(n or 0), 0)
        if int(n or 0) < PURGE_BATCH:
            return total


def _record(run_id: int, rows: Optional[int], status: str) -> None:
    try:
        with get_data_engine().begin() as c:
            c.execute(text(f"UPDATE {RUN_TABLE} SET HISTORY_ROWS = :n, HISTORY_STATUS = :s WHERE RUN_ID = :id"),
                      {"n": rows, "s": status, "id": run_id})
    except Exception as e:
        logger.warning(f"[get-data] run {run_id}: change history result not recorded: {e}")


def _list(names: Sequence[str], most: int = 5) -> str:
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def describe(r: Dict[str, Any], days: int, secs: float) -> Tuple[str, List[str]]:
    """(the run message's sentence, warnings) for a compare's result."""
    if r["lost_keys"]:
        return (f"Change history: starts with the next load ({_list(r['lost_keys'])} was not in the table before).", [])
    parts = []
    if r["changed"]:
        top = sorted(r["changed"].items(), key=lambda x: -x[1])
        total = sum(r["changed"].values())
        parts.append(f"{total:,} value{'s' if total != 1 else ''} changed in {len(top)} column{'s' if len(top) != 1 else ''} "
                     f"({_list([f'{k} {v:,}' for k, v in top])})")
    if r["new"]:
        parts.append(f"{r['new']:,} new")
    if r["gone"]:
        parts.append(f"{r['gone']:,} gone")
    msg = f"Change history: {', '.join(parts) or 'nothing changed'} (kept {days} day{'s' if days != 1 else ''}; {secs:.0f}s)."
    if r["added"]:
        msg += f" New column{'s' if len(r['added']) != 1 else ''} {_list(r['added'])}: watched from the next load."
    if r["dropped"]:
        msg += f" No longer in the table, so not watched: {_list(r['dropped'])}."
    warn = []
    if r["dups"]:
        warn.append(f"change history left out {r['dups']:,} key{'s' if r['dups'] != 1 else ''} found more than once")
    if r["empty"]:
        warn.append(f"change history left out {r['empty']:,} row{'s' if r['empty'] != 1 else ''} with an empty key")
    if r["too_big"]:
        warn.append("too many changes to save one by one: " + _list([f"{k} {v:,}" for k, v in r["too_big"].items()]))
    return msg, warn


def record_after_swap(job: Dict[str, Any], run_id: int, old: str, new: str) -> Tuple[str, List[str]]:
    """Save what differs between the table just replaced (old) and the new one. Never raises:
    returns (the sentence for the run's message, warnings)."""
    t0 = time.time()
    days = int(job.get("HISTORY_DAYS") or DAYS_DEFAULT)
    try:
        for attempt in range(1, gda.COPY_ATTEMPTS + 1):
            try:
                r = _compare_once(job, run_id, old, new)
                break
            except Exception as e:
                if attempt < gda.COPY_ATTEMPTS and gda._is_deadlock(e):
                    logger.warning(f"[get-data] run {run_id}: change history of {new} was a deadlock victim "
                                   f"(try {attempt} of {gda.COPY_ATTEMPTS}) - trying again")
                    time.sleep(gda.DEADLOCK_WAIT_SEC * attempt)
                    continue
                raise
    except Exception as e:
        logger.warning(f"[get-data] run {run_id}: change history of {new} failed: {e}")
        _record(run_id, None, "failed")
        return "", [f"change history failed ({gda._short(e).rstrip('.')}), so the changes of this load are not recorded"]
    try:
        purge(int(job["JOB_ID"]), days)
    except Exception as e:                       # old rows stay one more day
        logger.warning(f"[get-data] run {run_id}: old changes of job {job['JOB_ID']} not removed: {e}")
    _record(run_id, r["saved"], "done")
    return describe(r, days, time.time() - t0)


def drop_history(c, job_id: int) -> None:
    c.execute(text(f"DELETE FROM {gda.ref(CHANGE_TABLE)} WHERE JOB_ID = :j"), {"j": int(job_id)})


# ── reading (the Changes tab) ────────────────────────────────────────────────
# column of the page: (SQL over the rows r, kind)
COLS: Dict[str, Tuple[str, str]] = {
    "day": ("CONVERT(NVARCHAR(10), r.CHANGED_AT, 23)", "text"),
    "key_value": ("r.KEY_VALUE", "text"),
    "column_name": ("r.COLUMN_NAME", "text"),
    "old_value": ("r.OLD_VALUE", "text"),
    "new_value": ("r.NEW_VALUE", "text"),
    "type": ("CASE r.CHANGE_TYPE " + " ".join(f"WHEN N'{k}' THEN N'{v}'" for k, v in TYPES.items()) + " END", "text"),
    "run_id": ("r.RUN_ID", "num"),
}


def summaries(c) -> Dict[int, Dict[str, Any]]:
    """{job_id: {changes, first, last}} of every job with saved changes."""
    return {int(r[0]): {"changes": int(r[1] or 0), "first": json_safe(r[2]), "last": json_safe(r[3])}
            for r in c.execute(text(f"SELECT JOB_ID, COUNT_BIG(*), MIN(CHANGED_AT), MAX(CHANGED_AT) "
                                    f"FROM {gda.ref(CHANGE_TABLE)} GROUP BY JOB_ID")).fetchall()}


def _job(job_id: int) -> Dict[str, Any]:
    ensure_tables()
    with get_data_engine().connect() as c:
        j = c.execute(text(f"SELECT JOB_ID, JOB_NAME, TARGET_TABLE, KEY_COLS, COLUMN_MAP, HISTORY_ON, HISTORY_DAYS "
                           f"FROM {JOB_TABLE} WHERE JOB_ID = :id"), {"id": int(job_id)}).mappings().fetchone()
    if not j:
        raise KeyError(job_id)
    return dict(j)


def _filters(raw: Any) -> Dict[str, Any]:
    if not raw:
        return {}
    try:
        f = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        raise GetDataError("The column filters could not be read.")
    return {k: v for k, v in f.items() if k in COLS and isinstance(v, dict)} if isinstance(f, dict) else {}


def _view(job_id: int, date_from: Any, date_to: Any, cols: Any, q: Optional[str], key: Optional[str],
          today: date) -> Tuple[str, Dict[str, str], Optional[str], Dict[str, Any], Optional[date], Optional[date]]:
    """(the rows asked for, each column filter as SQL, the search as SQL, bound values, from, to).
    key = one key's whole history: every date, whatever the range says."""
    params: Dict[str, Any] = {"job": int(job_id)}
    base = "r.JOB_ID = :job"
    d0 = d1 = None
    if key:
        params["key"] = str(key)[:KEY_MAX]
        base += " AND r.KEY_VALUE = :key"
    else:
        d1 = gda._date(date_to, "last date") if date_to else today
        d0 = gda._date(date_from, "first date") if date_from else d1 - timedelta(days=DEFAULT_RANGE - 1)
        if d0 > d1:
            raise GetDataError("The first date is after the last date.")
        params.update(d0=d0, d1=d1 + timedelta(days=1))
        base += " AND r.CHANGED_AT >= :d0 AND r.CHANGED_AT < :d1"
    conds = {k: s for k, s in ((k, _col_filter_sql(k, v, params, COLS)) for k, v in _filters(cols).items()) if s}
    return base, conds, _search_sql(q or "", params, COLS), params, d0, d1


def _order(sort_key: Optional[str], sort_dir: Optional[str]) -> str:
    """ORDER BY: newest first by default, blanks last, then a fixed order so pages of rows never mix."""
    if sort_key not in COLS or sort_key == "day":
        return f"r.CHANGED_AT {'ASC' if sort_key == 'day' and sort_dir == 'asc' else 'DESC'}, r.KEY_VALUE, r.CHANGE_ID"
    x, k = COLS[sort_key]
    blank = f"CASE WHEN ISNULL({x}, N'') = N'' THEN 1 ELSE 0 END, " if k == "text" else ""
    return f"{blank}{x} {'DESC' if sort_dir == 'desc' else 'ASC'}, r.CHANGED_AT DESC, r.KEY_VALUE, r.CHANGE_ID"


def changes(job_id: int, date_from: Any = None, date_to: Any = None, cols: Any = None, q: Optional[str] = None,
            key: Optional[str] = None, sort_key: Optional[str] = None, sort_dir: Optional[str] = None,
            values: bool = True) -> Dict[str, Any]:
    """The first MAX_ROWS changes that pass, how many pass in all, and the value list of each column (the rows that
    pass every OTHER filter and the search - filters cascade, Table Standard 5.7)."""
    job = _job(job_id)
    with get_data_engine().connect() as c:
        base, conds, search, params, d0, d1 = _view(job_id, date_from, date_to, cols, q, key, gda.run_day(c))
        log = gda.ref(CHANGE_TABLE)
        every = " AND ".join([base, *conds.values(), *([search] if search else [])])
        total = int(c.execute(text(f"SELECT COUNT_BIG(*) FROM {log} r WHERE {every}"), params).scalar() or 0)
        rows = [dict(r) for r in c.execute(text(f"""
            SELECT TOP ({MAX_ROWS}) r.CHANGE_ID AS id, {', '.join(f'{x} AS {k}' for k, (x, _) in COLS.items())},
                   CONVERT(NVARCHAR(16), r.CHANGED_AT, 120) AS changed_at
            FROM {log} r WHERE {every} ORDER BY {_order(sort_key, sort_dir)}"""), params).mappings().fetchall()]
        lists: Dict[str, Any] = {}
        for k, (x, kind) in (COLS.items() if values else ()):
            others = " AND ".join([base, *(s for o, s in conds.items() if o != k), *([search] if search else [])])
            v = x if kind == "text" else _as_text(x, kind)
            got = c.execute(text(f"""
                SELECT TOP ({LIST_CAP}) ISNULL({v}, N'') AS v, COUNT_BIG(*) AS n, COUNT(*) OVER () AS nv
                FROM {log} r WHERE {others} GROUP BY ISNULL({v}, N'') ORDER BY COUNT_BIG(*) DESC, ISNULL({v}, N'')"""),
                            params).fetchall()
            vals = [str(r[0]) if kind == "text" else str(int(float(r[0]))) for r in got]
            lists[k] = {"values": vals, "counts": [int(r[1]) for r in got], "total": int(got[0][2]) if got else 0}
    return {"job_id": job["JOB_ID"], "job_name": job["JOB_NAME"], "target_table": job["TARGET_TABLE"],
            "keys": local_keys(job), "history_on": bool(job["HISTORY_ON"]),
            "keep_days": int(job["HISTORY_DAYS"] or DAYS_DEFAULT),
            "date_from": d0.isoformat() if d0 else None, "date_to": d1.isoformat() if d1 else None,
            "rows": rows, "total": total, "limit": MAX_ROWS, "values": lists if values else None}


def export(job_id: int, date_from: Any = None, date_to: Any = None, cols: Any = None, q: Optional[str] = None,
           key: Optional[str] = None, sort_key: Optional[str] = None,
           sort_dir: Optional[str] = None) -> Tuple[str, bytes, str]:
    """Every change that passes the filters, as Excel (CSV above gda.XLSX_MAX rows)."""
    job = _job(job_id)
    with get_data_engine().connect() as c:
        base, conds, search, params, d0, d1 = _view(job_id, date_from, date_to, cols, q, key, gda.run_day(c))
        every = " AND ".join([base, *conds.values(), *([search] if search else [])])
        log = gda.ref(CHANGE_TABLE)
        n = int(c.execute(text(f"SELECT COUNT_BIG(*) FROM {log} r WHERE {every}"), params).scalar() or 0)
        if not n:
            raise GetDataError("No changes to download for these filters.")
        sel = ", ".join(f"{COLS[k][0]} AS {k}" for k in ("day", "key_value", "column_name", "old_value", "new_value",
                                                        "type", "run_id"))
        head = ["DATE", " | ".join(local_keys(job)) or "KEY", "COLUMN", "OLD VALUE", "NEW VALUE", "TYPE", "RUN"]
        ext, data, media = gda._write(head, gda._stream(c, f"SELECT {sel} FROM {log} r WHERE {every} "
                                                           f"ORDER BY {_order(sort_key, sort_dir)}", params), "Changes", n)
    span = "one_key" if key else f"{d0:%Y%m%d}_{d1:%Y%m%d}"
    return f"{job['TARGET_TABLE']}_changes_{span}.{ext}", data, media
