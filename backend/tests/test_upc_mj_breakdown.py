"""UPC MAJ_CAT popup data (GET /{st_cd}/mj) — no DB: a fake connection answers the
three reads (gap, SLOC split, product hierarchy). Each MAJ_CAT carries SEG / DIV /
SUB_DIV / SSN, FR %, and where its stock is (grid SLOC → qty, categories)."""
from app.services import sloc_category as slc
from app.services import upc_store_track_service as svc


class _Res:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def all(self):
        return self.rows

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self, calls):
        self.calls = calls

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.calls.append(sql)
        if "ROW_NUMBER() OVER (PARTITION BY MAJ_CAT" in sql:             # product hierarchy
            return _Res([("M_JEANS", "APP", "MENS", "ML", "A"), ("LS_NAIL_PAINT", "GM", "LS", "BT&A", "A")])
        if "SELECT g.MAJ_CAT," in sql:                                    # SLOC split per MAJ_CAT
            return _Res([{"MAJ_CAT": "M_JEANS", "s0": 832, "s1": 0, "s2": 487},
                         {"MAJ_CAT": "LS_NAIL_PAINT", "s0": 384, "s1": None, "s2": 0}])
        return _Res([                                                     # the gap
            {"MAJ_CAT": "M_JEANS", "mbq": 1252, "stk": 1319, "short_q": 0, "excess_q": 67, "stock_bu": 1252},
            {"MAJ_CAT": "LS_NAIL_PAINT", "mbq": 1735, "stk": 384, "short_q": 1351, "excess_q": 0, "stock_bu": 384},
            {"MAJ_CAT": "NO_MASTER", "mbq": 0, "stk": 5, "short_q": 0, "excess_q": 5, "stock_bu": 0},
        ])


class _Engine:
    def __init__(self):
        self.calls = []

    def connect(self):
        return _Conn(self.calls)


def _setup(monkeypatch):
    eng = _Engine()
    monkeypatch.setattr(svc, "data_engine", eng)
    monkeypatch.setattr(svc, "_sloc_cols", lambda conn=None: ["0001", "PEND_ALC", "DH24_STO_QTY_Q"])
    monkeypatch.setattr(svc, "_hier_cache", {"at": 0.0, "map": {}})
    monkeypatch.setattr(slc, "load", lambda c: slc._order(slc._builtin_rows()))
    monkeypatch.setattr(slc, "categories_for",
                        lambda c, slocs, cats=None: {s: {"category": slc.name_rule(s), "source": "default"} for s in slocs})
    return eng


def test_rows_carry_hierarchy_fr_and_where_the_stock_is(monkeypatch):
    _setup(monkeypatch)
    d = svc.mj_breakdown("u139")
    assert d["st_cd"] == "U139" and d["mj_count"] == 3
    jeans = next(m for m in d["all"] if m["maj_cat"] == "M_JEANS")
    assert (jeans["seg"], jeans["div"], jeans["sub_div"], jeans["ssn"]) == ("APP", "MENS", "ML", "A")
    assert jeans["fr_pct"] == 105.4                                      # 1319 / 1252
    assert jeans["sloc"] == {"0001": 832.0, "DH24_STO_QTY_Q": 487.0}     # zeros dropped
    nail = next(m for m in d["short"] if m["maj_cat"] == "LS_NAIL_PAINT")
    assert nail["sloc"] == {"0001": 384.0} and nail["fr_pct"] == 22.1    # FR % on the Short tab too
    orphan = next(m for m in d["excess"] if m["maj_cat"] == "NO_MASTER")
    assert orphan["seg"] is None and orphan["fr_pct"] is None and orphan["sloc"] == {}


def test_sloc_kinds_name_each_sloc_in_stop_step_order(monkeypatch):
    _setup(monkeypatch)
    k = svc.mj_breakdown("U139")["sloc_kinds"]
    assert k["of"] == {"0001": "STORE", "DH24_STO_QTY_Q": "STO_DO"}
    assert [x["code"] for x in k["list"]] == ["STO_DO", "STORE"]         # stop steps first, then the rest
    assert k["list"][0]["step"] == 2 and k["list"][1]["step"] is None


def test_tabs_sorted_by_their_own_figure(monkeypatch):
    _setup(monkeypatch)
    d = svc.mj_breakdown("U139")
    assert [m["maj_cat"] for m in d["all"]] == ["LS_NAIL_PAINT", "M_JEANS", "NO_MASTER"]   # MBQ
    assert [m["maj_cat"] for m in d["excess"]] == ["M_JEANS", "NO_MASTER"]                # excess
    assert [m["maj_cat"] for m in d["short"]] == ["LS_NAIL_PAINT"]


def test_hierarchy_map_read_once_then_cached(monkeypatch):
    eng = _setup(monkeypatch)
    svc.mj_breakdown("U139")
    svc.mj_breakdown("U139")
    assert sum("ROW_NUMBER() OVER (PARTITION BY MAJ_CAT" in s for s in eng.calls) == 1
