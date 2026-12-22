"""
Fingerprint cache — work out a heavy read once, serve it until its tables change.

For pages whose numbers come from big tables that change only when a run,
approve or upload writes them (e.g. the Listing summary: ~10 full scans of
5.9 M-row tables, 41 s on prod).

  get(key, fingerprint, compute)
    * a result younger than `min_age_s` is served as is (no DB call at all);
    * otherwise `fingerprint()` is taken (cheap: SQL Server's own metadata,
      see table_fingerprint) and the cached result is served while the
      fingerprint is unchanged and the result is younger than `max_age_s`;
    * otherwise `compute()` runs. Requests for the same key that arrive while
      it runs wait for that one calculation and get its result ("same
      question, one answer"), or its error.

The fingerprint is read from the shared database, so a write made by any
server or process invalidates every cache. A fingerprint that cannot be read
(None) means nothing is cached — every request computes, as before.
"""
import threading
import time
from typing import Any, Callable, Dict, Hashable, Iterable, Optional

from sqlalchemy import text


class _Flight:
    __slots__ = ("done", "value", "error")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.value: Any = None
        self.error: Optional[BaseException] = None


class _Entry:
    __slots__ = ("fp", "value", "computed", "checked")

    def __init__(self, fp: Any, value: Any, now: float) -> None:
        self.fp, self.value, self.computed, self.checked = fp, value, now, now


class FingerprintCache:
    def __init__(self, name: str, min_age_s: float = 15, max_age_s: float = 600,
                 max_entries: int = 64, wait_s: float = 900) -> None:
        self.name = name
        self.min_age_s = min_age_s
        self.max_age_s = max_age_s
        self.max_entries = max_entries
        self.wait_s = wait_s
        self._lock = threading.Lock()
        self._entries: Dict[Hashable, _Entry] = {}
        self._flights: Dict[Hashable, _Flight] = {}
        self.stats = {"fresh": 0, "same_fp": 0, "computed": 0, "joined": 0}

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def get(self, key: Hashable, fingerprint: Callable[[], Any], compute: Callable[[], Any]) -> Any:
        now = time.monotonic()
        with self._lock:
            e = self._entries.get(key)
            if e and now - e.checked < self.min_age_s and now - e.computed < self.max_age_s:
                self.stats["fresh"] += 1
                return e.value
            flight = self._flights.get(key)
            leader = flight is None
            if leader:
                flight = self._flights[key] = _Flight()

        if not leader:
            self.stats["joined"] += 1
            if not flight.done.wait(self.wait_s):
                return compute()
            if flight.error is not None:
                raise flight.error
            return flight.value

        try:
            try:
                fp = fingerprint()
            except Exception:
                fp = None
            now = time.monotonic()
            with self._lock:
                e = self._entries.get(key)
            if e and fp is not None and e.fp == fp and now - e.computed < self.max_age_s:
                e.checked = now
                self.stats["same_fp"] += 1
                flight.value = e.value
            else:
                # Fingerprint taken BEFORE the calculation: a write that lands
                # while it runs changes the next fingerprint, so it is picked up.
                flight.value = compute()
                self.stats["computed"] += 1
                with self._lock:
                    if fp is None:
                        self._entries.pop(key, None)
                    else:
                        self._entries[key] = _Entry(fp, flight.value, time.monotonic())
                        if len(self._entries) > self.max_entries:
                            oldest = min(self._entries, key=lambda k: self._entries[k].computed)
                            self._entries.pop(oldest, None)
            return flight.value
        except BaseException as ex:
            flight.error = ex
            raise
        finally:
            with self._lock:
                self._flights.pop(key, None)
            flight.done.set()


def table_fingerprint(conn, tables: Iterable[str], views: Iterable[str] = ()) -> tuple:
    """Change marker for a set of tables (plus the tables the given views read):
    per table its object id, create / modify dates, row count (sys.partitions)
    and its cumulative leaf insert / update / delete counters
    (sys.dm_db_index_operational_stats — database-level permission, no
    server state needed). Any INSERT, UPDATE, DELETE, TRUNCATE + reload,
    DROP / CREATE or ALTER changes it; a counter reset (metadata evicted,
    SQL restart) changes it too, which only means one extra recount.
    Raises when the metadata can't be read."""
    names = ", ".join("'" + t.replace("'", "''") + "'" for t in tables) or "''"
    view_ids = ", ".join("OBJECT_ID('" + v.replace("'", "''") + "')" for v in views)
    via_views = (f"""
               OR o.object_id IN (SELECT d.referenced_id FROM sys.sql_expression_dependencies d
                                  WHERE d.referencing_id IN ({view_ids}))""" if view_ids else "")
    rows = conn.execute(text(f"""
        SELECT o.object_id, o.create_date, o.modify_date,
               (SELECT SUM(p.rows) FROM sys.partitions p
                 WHERE p.object_id = o.object_id AND p.index_id IN (0, 1)) AS row_count,
               s.ins, s.upd, s.del
        FROM sys.objects o
        OUTER APPLY (SELECT SUM(x.leaf_insert_count) AS ins, SUM(x.leaf_update_count) AS upd,
                            SUM(x.leaf_delete_count) AS del
                     FROM sys.dm_db_index_operational_stats(DB_ID(), o.object_id, NULL, NULL) x) s
        WHERE o.type = 'U'
          AND (o.name IN ({names}){via_views})
        ORDER BY o.object_id
    """)).fetchall()
    return tuple(tuple(r) for r in rows)
