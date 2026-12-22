"""UPC Short / Excess report (GET /gap-report) — no DB: a fake connection answers the reads.
Store × MAJ_CAT rows with what to do: send more (short), stop in the pipeline (up to
MIN(excess, pipeline stock)), or excess already past the RDC."""
from datetime import date, timedelta
from io import BytesIO

import pandas as pd

from app.services import sloc_category as slc
from app.services import upc_store_track_service as svc

SOON = date.today() + timedelta(days=5)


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
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, stmt, params=None):
        sql = str(stmt)
        if "ROW_NUMBER() OVER (PARTITION BY MAJ_CAT" in sql:
            return _Res([("M_JEANS", "APP", "MENS", "ML", "A"), ("LS_NAIL_PAINT", "GM", "LS", "BT&A", "A")])
        if "LEFT JOIN Master_ALC_INPUT_ST_MASTER" in sql:              # tracked stores
            return _Res([
                {"st_cd": "U139", "site_name": "AMROHA", "rdc": "DH24", "hub": "DU07", "status": "ACTIVE",
                 "actual_open_dt": None, "latest_proposed_dt": SOON},
                {"st_cd": "HB80", "site_name": "OPEN ONE", "rdc": "DW01", "hub": "HB80", "status": None,
                 "actual_open_dt": date(2026, 10, 1), "latest_proposed_dt": date(2026, 10, 1)},
            ])
        if "SELECT g.WERKS, g.MAJ_CAT, SUM(" in sql and "FROM mj" not in sql:   # SLOC split
            return _Res([{"WERKS": "U139", "MAJ_CAT": "M_JEANS", "s0": 300, "s1": 40, "s2": 60},
                         {"WERKS": "U139", "MAJ_CAT": "LS_NAIL_PAINT", "s0": 100, "s1": 0, "s2": -12},
                         {"WERKS": "U139", "MAJ_CAT": "LS_SOAP", "s0": 0, "s1": 0, "s2": 0}])
        assert params and set(params.values()) <= {"U139", "HB80"}       # only the stores asked for
        return _Res([r for r in [                                        # the gap (MJ grid has U139 only)
            {"WERKS": "U139", "MAJ_CAT": "M_JEANS", "mbq": 250, "stk": 400, "short_q": 0, "excess_q": 150, "stock_bu": 250},
            {"WERKS": "U139", "MAJ_CAT": "LS_NAIL_PAINT", "mbq": 200, "stk": 88, "short_q": 112, "excess_q": 0, "stock_bu": 88},
            {"WERKS": "U139", "MAJ_CAT": "LS_SOAP", "mbq": 10, "stk": 10, "short_q": 0, "excess_q": 0, "stock_bu": 10},
        ] if r["WERKS"] in params.values()])


class _Engine:
    def connect(self):
        return _Conn()


def _setup(monkeypatch):
    monkeypatch.setattr(svc, "data_engine", _Engine())
    monkeypatch.setattr(svc, "_sloc_cols", lambda conn=None: ["0001", "PEND_ALC", "DH24_STO_QTY_Q"])
    monkeypatch.setattr(svc, "_hier_cache", {"at": 0.0, "map": {}})
    monkeypatch.setattr(slc, "load", lambda c: slc._order(slc._builtin_rows()))
    monkeypatch.setattr(slc, "categories_for",
                        lambda c, slocs, cats=None: {s: {"category": slc.name_rule(s), "source": "default"} for s in slocs})


def test_default_stores_are_active_or_hold(monkeypatch):
    _setup(monkeypatch)
    d = svc.gap_report()
    assert {r["st_cd"] for r in d["rows"]} == {"U139"} and d["store_count"] == 1     # HB80 is OPENED


def test_actions_and_what_can_be_stopped(monkeypatch):
    _setup(monkeypatch)
    rows = {r["maj_cat"]: r for r in svc.gap_report()["rows"]}
    j = rows["M_JEANS"]                     # excess 150; pipeline = pending 40 + DO/STO 60 = 100
    assert (j["k_STORE"], j["k_PEND_ALC"], j["k_STO_DO"], j["pipeline"]) == (300.0, 40.0, 60.0, 100.0)
    assert (j["can_stop"], j["left_rdc"], j["action"]) == (100.0, 50.0, svc.ACT_STOP)
    n = rows["LS_NAIL_PAINT"]               # short; a negative DO/STO never makes "can stop" negative
    assert (n["action"], n["can_stop"], n["left_rdc"], n["pipeline"]) == (svc.ACT_SEND, 0.0, 0.0, -12.0)
    assert rows["LS_SOAP"]["action"] == svc.ACT_OK
    assert (j["seg"], j["div"], j["sub_div"], j["ssn"]) == ("APP", "MENS", "ML", "A")
    assert j["status"] == "ACTIVE" and j["bal_days"] == 5


def test_store_summary_and_totals(monkeypatch):
    _setup(monkeypatch)
    d = svc.gap_report()
    s = d["stores"][0]
    assert (s["mj"], s["short_q"], s["excess_q"], s["can_stop"], s["left_rdc"], s["short_mj"], s["excess_mj"]) == \
        (3, 112.0, 150.0, 100.0, 50.0, 1, 1)
    assert d["totals"]["excess_q"] == d["totals"]["can_stop"] + d["totals"]["left_rdc"]


def test_asked_stores_and_data_scope(monkeypatch):
    _setup(monkeypatch)
    assert svc.gap_report(stores=["hb80"])["store_count"] == 0           # opened, asked for, no grid rows
    only_jeans = svc.gap_report(allow=lambda st, mj: mj in (None, "M_JEANS"))
    assert [r["maj_cat"] for r in only_jeans["rows"]] == ["M_JEANS"]
    assert svc.gap_report(allow=lambda st, mj: st != "U139")["rows"] == []


def test_workbook_sheets(monkeypatch):
    _setup(monkeypatch)
    x = svc.gap_report_xlsx(svc.gap_report())
    sheets = pd.read_excel(BytesIO(x), sheet_name=None)
    assert list(sheets) == ["Store x MAJ_CAT", "Short - send", "Excess - stop", "By store", "By MAJ_CAT", "About"]
    assert len(sheets["Store x MAJ_CAT"]) == 3 and len(sheets["Short - send"]) == 1 and len(sheets["Excess - stop"]) == 1
    assert sheets["Excess - stop"].loc[0, "EXCESS CAN STOP (UP TO)"] == 100
    for name in ("Store x MAJ_CAT", "Short - send", "Excess - stop", "By store"):   # store code + name only
        cols = list(sheets[name].columns)
        assert cols[:2] == ["ST_CD", "STORE NAME"] and not {"RDC", "HUB", "STATUS", "OPENING DATE", "BAL DAYS"} & set(cols)
