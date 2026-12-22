"""SSN (season) lookup for the SSN column of every report table (user 2026-12-09: "add ssn column in
all reports"): an option takes the season most of its articles carry (NA / blank left out), its GEN_ART
the same over every colour, a VAR_ART its own; answers are cached."""
import re

from app.services import article_ssn as s

MASTER = [  # GEN_ART, CLR, ARTICLE, SSN
    (1112131628, "CHR_GRY", 1112131628001, "NA"), (1112131628, "CHR_GRY", 1112131628002, "A"),
    (1112131628, "CHR_GRY", 1112131628003, "A"), (1112131628, "SFT_GRY", 1112131628004, "A"),
    (1112131628, "A", 1112131628, "NA"),
    (1111108650, "pst_grn ", 1111108650009, "W"), (1111108650, "A_MIX", 1111108650011, "W"),
    (1134043828, "A", 1134043828, ""), (1134043828, "A_MIX", 1134043828001, None),
    (1200000001, "RED", 1200000001001, "S"), (1200000001, "RED", 1200000001002, "W"),   # a tie: the earlier name
]


class _Res:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return self.rows


class _Conn:
    def __init__(self):
        self.calls = 0

    def execute(self, sql, params=None):
        self.calls += 1
        q = str(sql)
        ids = {int(x) for x in re.search(r"IN \(([^)]*)\)", q).group(1).split(",")}
        clean = lambda v: (v or "").strip() or None   # noqa: E731
        if "GROUP BY P.ARTICLE_NUMBER" in q:             # articles, read through their GEN_ARTs
            assert "P.GEN_ART_NUMBER IN" in q
            out = {}
            for ga, _c, art, ssn in MASTER:
                if ga in ids:
                    out[art] = max(out.get(art) or "", clean(ssn) or "") or None
            return _Res(list(out.items()))
        if "P.GEN_ART_NUMBER IN" in q:
            agg = {}
            for ga, clr, _a, ssn in MASTER:
                if ga in ids:
                    k = (ga, clr.strip().upper(), clean(ssn))
                    agg[k] = agg.get(k, 0) + 1
            return _Res([(ga, clr, ssn, n) for (ga, clr, ssn), n in agg.items()])
        out = {}
        for _g, _c, art, ssn in MASTER:
            if art in ids and clean(ssn):
                out[art] = max(out.get(art) or "", clean(ssn))
        return _Res([(a, v) for a, v in out.items()] + [(a, None) for a in ids if a not in out and any(m[2] == a for m in MASTER)])


def test_option_ga_and_article_seasons():
    s._cache.clear()
    conn = _Conn()
    d = s.lookup(conn, ["1112131628", "1111108650.0", 1134043828, "1200000001", "999", "x"],
                 ["1112131628001", "1111108650009", "1134043828", "5"])
    assert d["opt"]["1112131628|CHR_GRY"] == "A"          # 2 × A, 1 × NA → A
    assert d["opt"]["1112131628|A"] == "NA"               # only NA
    assert d["ga"]["1112131628"] == "A"
    assert d["opt"]["1111108650|PST_GRN"] == "W" and d["ga"]["1111108650"] == "W"   # colour trimmed, upper
    assert d["opt"]["1134043828|A"] == "NA" and d["ga"]["1134043828"] == "NA"        # blank / null = NA
    assert d["opt"]["1200000001|RED"] == "S"              # 1 × S, 1 × W: the earlier name
    assert "999" not in d["ga"]                           # not in the master
    assert d["art"] == {"1112131628001": "NA", "1111108650009": "W", "1134043828": "NA"}
    calls = conn.calls
    again = s.lookup(conn, ["1112131628"], ["1111108650009"])     # kept: no new read
    assert conn.calls == calls and again["ga"]["1112131628"] == "A" and again["art"]["1111108650009"] == "W"


def test_lists_are_read_in_chunks():
    s._cache.clear()
    conn = _Conn()
    s.lookup(conn, [str(1000000000 + i) for i in range(s.CHUNK * 2 + 5)], [])
    assert conn.calls == 3


def test_export_sheet_gets_ssn_next_to_the_article():
    import pandas as pd
    s._cache.clear()
    conn = _Conn()
    df = pd.DataFrame({"MAJ_CAT": ["X", "X"], "GEN_ART_NUMBER": [1112131628, 1111108650], "CLR": ["chr_gry", "ZZZ"], "QTY": [5, 7]})
    out = s.add_ssn_column(conn, df)
    assert list(out.columns) == ["MAJ_CAT", "GEN_ART_NUMBER", "CLR", "SSN", "QTY"]
    assert list(out["SSN"]) == ["A", "W"]                     # unknown colour → its GEN_ART's season
    arts = s.add_ssn_column(conn, pd.DataFrame({"VAR_ART": ["1111108650009", "1112131628001"], "Q": [1, 2]}))
    assert list(arts.columns) == ["VAR_ART", "SSN", "Q"] and list(arts["SSN"]) == ["W", "NA"]
    counts = pd.DataFrame({"RDC": ["DW01"], "VAR_ART": [12]})   # a count of articles, not an article
    assert list(s.add_ssn_column(conn, counts).columns) == ["RDC", "VAR_ART"]
    has = pd.DataFrame({"GEN_ART_NUMBER": [1111108650], "SSN": ["S"]})
    assert s.add_ssn_column(conn, has) is has
