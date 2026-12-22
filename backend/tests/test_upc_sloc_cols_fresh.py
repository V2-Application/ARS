"""UPC Store Tracking reads ARS_GRID_MJ's SLOC columns on every request (fix for the 500 of
04-Dec / 07-Dec-2026). The Grid Builder drops the column of every SLOC that is inactive in a
build; a column list kept from an earlier build put e.g. SUM(g.[DH24_PTL_V05_Q]) into the SQL
and SQL Server answered 207 'Invalid column name' until the API restarted.

No DB: a fake grid whose columns change between calls, and which fails like SQL Server
(42S22 / 207) when the SQL names a column it no longer has."""
import inspect
import re

import pytest
from sqlalchemy.exc import ProgrammingError

from app.services import sloc_category as slc
from app.services import upc_excess_service as xs
from app.services import upc_store_track_service as svc

NON_SLOC = ["WERKS", "MAJ_CAT", "MBQ", "STK_TTL", "DISP_Q"]      # grain + aggregates, never SLOCs
SUMMED = re.compile(r"SUM\(g\.\[([^\]]+)\]\)")


class _Res:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def all(self):
        return self.rows

    def fetchall(self):
        return self.rows


class _Grid:
    """The live ARS_GRID_MJ: `cols` changes when a 'grid build' runs. `stale_reads` = how many
    INFORMATION_SCHEMA reads still return `stale` (a build that lands between the read and the
    data query)."""

    def __init__(self, cols):
        self.cols = list(cols)
        self.stale, self.stale_reads = None, 0
        self.schema_reads = self.data_queries = self.connects = 0
        self.fail = None                                    # an error every data query raises

    def build(self, drop=(), add=()):
        self.cols = [c for c in self.cols if c not in drop] + list(add)

    def connect(self):
        self.connects += 1
        return _Conn(self)


class _Conn:
    def __init__(self, grid):
        self.g = grid

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, stmt, params=None):
        sql, g = str(stmt), self.g
        if "INFORMATION_SCHEMA.COLUMNS" in sql:
            g.schema_reads += 1
            if g.stale_reads:
                g.stale_reads -= 1
                return _Res([(c,) for c in NON_SLOC + g.stale])
            return _Res([(c,) for c in NON_SLOC + g.cols])
        if "ROW_NUMBER() OVER (PARTITION BY MAJ_CAT" in sql:           # product hierarchy
            return _Res([])
        summed = SUMMED.findall(sql)
        if summed:
            g.data_queries += 1
            if g.fail is not None:
                raise g.fail
            gone = [c for c in summed if c not in g.cols]
            if gone:                                                   # what SQL Server says
                raise ProgrammingError(sql[:80], params, Exception(
                    f"('42S22', \"[42S22] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]"
                    f"Invalid column name '{gone[0]}'. (207) (SQLExecDirectW)\")"))
            vals = {f"{'sloc_' if 'grid_agg' in sql else 's'}{i}": 10 * (i + 1) for i in range(len(summed))}
            if "grid_agg" in sql:                                      # list_stores
                return _Res([{"st_cd": "U139", "mbq_100": 100, "total_stock": 60, **vals}])
            return _Res([{"MAJ_CAT": "M_JEANS", **vals}])              # mj_breakdown SLOC split
        if "FROM mj" in sql:                                           # mj_breakdown gap
            return _Res([{"MAJ_CAT": "M_JEANS", "mbq": 100, "stk": 60, "short_q": 40, "excess_q": 0,
                          "stock_bu": 60}])
        return _Res([])                                                # date history etc.


@pytest.fixture
def grid(monkeypatch):
    g = _Grid(["0001", "DH24_PTL_V05_Q", "DK04_PTL_V09_Q"])
    monkeypatch.setattr(svc, "data_engine", g)
    monkeypatch.setattr(xs, "data_engine", g)
    monkeypatch.setattr(svc, "ensure_tables", lambda: None)
    monkeypatch.setattr(svc, "_hier_cache", {"at": 0.0, "map": {}})
    monkeypatch.setattr(slc, "load", lambda c: slc._order(slc._builtin_rows()))
    monkeypatch.setattr(slc, "categories_for",
                        lambda c, slocs, cats=None: {s: {"category": slc.name_rule(s), "source": "default"} for s in slocs})
    return g


def test_columns_are_read_again_on_every_call(grid):
    assert svc._sloc_cols() == ["0001", "DH24_PTL_V05_Q", "DK04_PTL_V09_Q"]     # grain / aggregates left out
    grid.build(drop=["DH24_PTL_V05_Q", "DK04_PTL_V09_Q"], add=["DK04_PTL_V18_Q"])  # 04-Dec → 07-Dec
    assert svc._sloc_cols() == ["0001", "DK04_PTL_V18_Q"]
    assert grid.schema_reads == 2


def test_an_open_connection_is_used_when_given(grid):
    with grid.connect() as c:
        before = grid.connects
        assert svc._sloc_cols(c) == ["0001", "DH24_PTL_V05_Q", "DK04_PTL_V09_Q"]
        assert grid.connects == before                                       # no second connection


def test_store_list_after_a_grid_build_drops_a_column(grid):
    assert set(svc.list_stores(["APP", "GM"])[0]["sloc"]) == {"0001", "DH24_PTL_V05_Q", "DK04_PTL_V09_Q"}
    grid.build(drop=["DH24_PTL_V05_Q"], add=["DK04_PTL_V25_Q"])
    s = svc.list_stores(["APP", "GM"])[0]                                    # no restart, no 500
    assert s["sloc"] == {"0001": 10.0, "DK04_PTL_V09_Q": 20.0, "DK04_PTL_V25_Q": 30.0}
    assert s["mbq_100"] == 100 and s["total_stock"] == 60


def test_charts_after_a_grid_build_drops_a_column(grid):
    svc.charts(["APP", "GM"])
    grid.build(drop=["DK04_PTL_V09_Q"])
    assert svc.charts(["APP", "GM"])["total_stores"] == 1


def test_mj_breakdown_after_a_grid_build_drops_a_column(grid):
    svc.mj_breakdown("U139")
    grid.build(drop=["DH24_PTL_V05_Q"])
    assert svc.mj_breakdown("U139")["all"][0]["sloc"] == {"0001": 10.0, "DK04_PTL_V09_Q": 20.0}


def test_list_read_once_per_request(grid):
    svc.list_stores(["APP", "GM"])
    assert grid.schema_reads == 1


def test_column_dropped_between_the_read_and_the_query_retries_once(grid):
    grid.stale = list(grid.cols)                      # the read still sees the old columns ...
    grid.stale_reads = 1
    grid.build(drop=["DH24_PTL_V05_Q"])               # ... but the build has already dropped one
    s = svc.list_stores(["APP", "GM"])[0]
    assert set(s["sloc"]) == {"0001", "DK04_PTL_V09_Q"}
    assert (grid.schema_reads, grid.data_queries) == (2, 2)


def test_the_retry_never_loops(grid):
    grid.stale = list(grid.cols)
    grid.stale_reads = 99                             # every read stale → the second 207 is raised
    grid.build(drop=["DH24_PTL_V05_Q"])
    with pytest.raises(ProgrammingError, match="Invalid column name"):
        svc.list_stores(["APP", "GM"])
    assert (grid.schema_reads, grid.data_queries) == (2, 2)


def test_other_sql_errors_are_not_retried(grid):
    grid.fail = ProgrammingError("SELECT", {}, Exception("('42S02', \"Invalid object name 'ARS_GRID_MJ'. (208)\")"))
    with pytest.raises(ProgrammingError, match="208"):
        svc.list_stores(["APP", "GM"])
    assert grid.data_queries == 1


def test_excess_control_follows_the_grid_and_reads_the_list_once(grid):
    cats = slc._order(slc._builtin_rows())
    asked = ["0001", "DH24_PTL_V05_Q", "DK04_PTL_V09_Q", "MBQ"]
    assert set(xs.sloc_map(asked, cats)) == {"0001", "DH24_PTL_V05_Q", "DK04_PTL_V09_Q"}
    assert grid.schema_reads == 1                     # once per call, not once per column
    grid.build(drop=["DH24_PTL_V05_Q"])
    assert set(xs.sloc_map(asked, cats)) == {"0001", "DK04_PTL_V09_Q"}


def test_no_process_wide_column_cache():
    """Guard: the list must never be kept between requests again (no time-based cache either)."""
    assert not hasattr(svc, "_sloc_cols_cache")
    assert not [n for n in vars(svc) if "sloc" in n.lower() and "cache" in n.lower()]
    src = inspect.getsource(svc._sloc_cols)
    assert "global" not in src and "cache" not in src.split('"""')[-1].lower()
