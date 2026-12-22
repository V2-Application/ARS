"""
article_ssn.py — the season (SSN) of articles for every report table (user 2026-12-09:
"add ssn column in all reports").

Source: the article master `vw_master_product.SSN` (MASTER_PRODUCT from Snowflake), as it is
today — not as at a run. Values seen: A, S, W, PW, OC, SSNL, NA (= not set).

    option  (GEN_ART × CLR)  the season most of its articles carry, NA / blank left out;
                             NA when every article says NA (or nothing)
    GEN_ART                  the same over all its colours (an option whose colour the master
                             does not know, e.g. a generated colour, takes it)
    VAR_ART (ARTICLE_NUMBER) its own SSN

A GEN_ART carries more than one season for 6,335 of 12.5 L generic articles (2026-12-09): mostly a
size-A article 'A' beside sized ones 'NA', or a season set per size — hence the majority rule.
Lookups go by IN lists of at most CHUNK keys; answers are kept TTL seconds per key.
"""
from __future__ import annotations

import time
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional

from sqlalchemy import text

VIEW = "vw_master_product"
NA = "NA"
CHUNK = 500
TTL = 1800

_cache: Dict[str, tuple] = {}          # "g:<ga>" → (at, {clr: ssn, "*": ssn}); "a:<art>" → (at, ssn)


def _ids(values: Iterable) -> List[int]:
    out = []
    for v in values:
        try:
            n = int(float(str(v).strip()))
        except (TypeError, ValueError):
            continue
        if n > 0:
            out.append(n)
    return sorted(set(out))


def _season(counts: Counter) -> str:
    """The season most rows carry, NA / blank left out (ties: the earlier name); NA when none."""
    real = [(n, s) for s, n in counts.items() if s and s.upper() != NA]
    if not real:
        return NA
    return sorted(real, key=lambda x: (-x[0], x[1]))[0][1]


def _fresh(key: str):
    hit = _cache.get(key)
    return hit[1] if hit and time.time() - hit[0] < TTL else None


def lookup(conn, gen_arts: Optional[Iterable] = None, articles: Optional[Iterable] = None) -> Dict[str, Dict[str, str]]:
    """{"opt": {"<GA>|<CLR>": ssn}, "ga": {"<GA>": ssn}, "art": {"<ART>": ssn}} for the keys asked;
    CLR upper-cased and trimmed. A key the master does not have is left out."""
    out: Dict[str, Dict[str, str]] = {"opt": {}, "ga": {}, "art": {}}
    now = time.time()

    gas = _ids(gen_arts or [])
    need = [g for g in gas if _fresh(f"g:{g}") is None]
    for i in range(0, len(need), CHUNK):
        part = need[i:i + CHUNK]
        rows = conn.execute(text(f"""
            SELECT P.GEN_ART_NUMBER AS GA, UPPER(LTRIM(RTRIM(ISNULL(P.CLR, '')))) AS CLR,
                   NULLIF(LTRIM(RTRIM(ISNULL(P.SSN, ''))), '') AS SSN, COUNT(*) AS N
            FROM {VIEW} P WITH (NOLOCK)
            WHERE P.GEN_ART_NUMBER IN ({', '.join(str(g) for g in part)})
            GROUP BY P.GEN_ART_NUMBER, UPPER(LTRIM(RTRIM(ISNULL(P.CLR, '')))), NULLIF(LTRIM(RTRIM(ISNULL(P.SSN, ''))), '')
        """)).fetchall()
        by_opt: Dict[int, Dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
        for ga, clr, ssn, n in rows:
            g = _ids([ga])
            if g:
                by_opt[g[0]][clr or ""][ssn or ""] += int(n or 0)
        for g in part:
            opts = by_opt.get(g, {})
            val = {clr: _season(c) for clr, c in opts.items()}
            if opts:
                val["*"] = _season(sum(opts.values(), Counter()))
            _cache[f"g:{g}"] = (now, val)
    for g in gas:
        val = _fresh(f"g:{g}") or {}
        for clr, s in val.items():
            if clr == "*":
                out["ga"][str(g)] = s
            else:
                out["opt"][f"{g}|{clr}"] = s

    # an article's first 10 digits are its GEN_ART (every one of 39.2 L in the master, 2026-12-09), so articles
    # are read through their GEN_ARTs — the fast path (an IN list on ARTICLE_NUMBER is ~4× slower) — and every
    # size of those GEN_ARTs is kept
    arts = _ids(articles or [])
    need = [a for a in arts if _fresh(f"a:{a}") is None]
    parents = sorted({int(str(a)[:10]) for a in need if len(str(a)) >= 10})
    for i in range(0, len(parents), CHUNK):
        part = parents[i:i + CHUNK]
        for art, ssn in conn.execute(text(f"""
            SELECT P.ARTICLE_NUMBER, MAX(NULLIF(LTRIM(RTRIM(ISNULL(P.SSN, ''))), '')) AS SSN
            FROM {VIEW} P WITH (NOLOCK)
            WHERE P.GEN_ART_NUMBER IN ({', '.join(str(g) for g in part)})
            GROUP BY P.ARTICLE_NUMBER
        """)).fetchall():
            a = _ids([art])
            if a:
                _cache[f"a:{a[0]}"] = (now, ssn or NA)
    for a in need:
        if _fresh(f"a:{a}") is None:
            _cache[f"a:{a}"] = (now, "")
    for a in arts:
        s = _fresh(f"a:{a}")
        if s:
            out["art"][str(a)] = s
    if len(_cache) > 200_000:
        _cache.clear()
    return out


GA_COLS = ("GEN_ART_NUMBER", "GEN_ART")
ART_COLS = ("VAR_ART", "ARTICLE_NUMBER", "ARTICLE", "MATNR")
CLR_COLS = ("CLR", "COLOR", "COLOUR")


def add_ssn_column(conn, df):
    """An export sheet (pandas DataFrame) with article rows gets SSN next to its GEN_ART (after CLR when it
    follows) or article column — the same rule as the report tables; a sheet with SSN already, or no article
    column, comes back as it is."""
    if df is None or df.empty or any(str(c).upper() == "SSN" for c in df.columns):
        return df
    cols = list(df.columns)
    up = [str(c).upper() for c in cols]
    i = next((k for k, c in enumerate(up) if c in GA_COLS or c in ART_COLS), None)
    if i is None:
        return df
    col = cols[i]
    sample = [str(v).strip() for v in df[col].dropna().head(20)]
    if not sample or sum(1 for v in sample if v.replace(".0", "").isdigit() and len(v.replace(".0", "")) >= 8) * 2 <= len(sample):
        return df
    is_ga = up[i] in GA_COLS
    clr_i = i + 1 if is_ga and i + 1 < len(cols) and up[i + 1] in CLR_COLS else None
    clr = cols[clr_i] if clr_i is not None else next((cols[k] for k, c in enumerate(up) if c in CLR_COLS), None)
    if is_ga:
        d = lookup(conn, df[col].dropna().tolist(), [])

        def season(r):
            g = _ids([r[col]])
            if not g:
                return ""
            key = f"{g[0]}|{str(r[clr]).strip().upper()}" if clr is not None and r[clr] is not None else None
            return d["opt"].get(key) or d["ga"].get(str(g[0]), "")
        values = df.apply(season, axis=1)
    else:
        d = lookup(conn, [], df[col].dropna().tolist())
        values = df[col].map(lambda v: d["art"].get(str((_ids([v]) or [""])[0]), ""))
    out = df.copy()
    out.insert((clr_i if clr_i is not None else i) + 1, "SSN", values)
    return out
