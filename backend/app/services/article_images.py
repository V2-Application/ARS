"""Article pictures from the article master bucket — https://articlemaster.v2retail.net

The bucket is public but has NO file list, so a picture is found by trying the file names it uses
(user examples, 2026-11-26):

    <GEN_ART>-<COLOUR>.jpg              one picture per colour, e.g. 1134116526-D_BEG.jpg
    <GEN_ART 15 digits>-<COLOUR>.jpg    older uploads, zero padded, e.g. 000001110108453-D_GRY.jpg
    <GEN_ART>.jpg / .jpeg / .png        the generic article's picture (article creation tool), e.g. 1130146594.jpg

COLOUR in the file name is the SAP colour code. Since the 25-Nov colour re-map ARS's CLR is the NEW
colour code (NEW_COLOR_CODE, e.g. DP_BEG) while most files still carry the OLD one (COLOR_CODE, D_BEG),
so every colour is tried under its new code and its old codes. ARS's MASTER_PRODUCT keeps only the new
code, so the old codes come from Snowflake: SAP's colour map BRONZE.ZMM_COLOR_MAP (~800 rows, every old
code maps to ONE new code; read once per 12 h). A new code with more than 10 old codes (MC has 172) takes
the GEN_ART's own old codes from SILVER.VW_PRODUCT_MASTER instead. Without Snowflake only the ARS CLR is tried.

Lookup of an option (GEN_ART, CLR):
  1. OPTION  — the option's own colour files that exist (new code, then old code(s)).
  2. none    — check the GEN_ART in the ARS article master (MASTER_PRODUCT) and show EVERY picture of
               the GEN_ART: each colour's files + the generic file.
Every picture of the GEN_ART is returned either way, so the window can also show the other colours.

Existence = HTTP HEAD 200 with an image content type (a missing file answers 404 text/html). Results
are cached per URL (found 6 h, missing 20 min); the master rows and own colour codes per GEN_ART for 6 h.
"""
from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

import httpx
from loguru import logger
from sqlalchemy import text

from app.database.session import get_data_engine

BASE_URL = "https://articlemaster.v2retail.net"
GENERIC_EXT = ("jpg", "jpeg", "png")
PAD = 15                       # older uploads: GEN_ART zero padded to 15 digits

FOUND_TTL = 6 * 3600
MISSING_TTL = 20 * 60
GA_TTL = 6 * 3600
MAP_TTL = 12 * 3600
HEAD_TIMEOUT = 6.0
MAP_SQL = "SELECT OLD_COLOR_CODE, NEW_COLOR_CODE FROM V2RETAIL.BRONZE.ZMM_COLOR_MAP"
BIG_GROUP = 10        # a new colour with more old codes than this in the SAP map → read the GEN_ART's own codes

_url_cache: Dict[str, Tuple[bool, float]] = {}
_ga_cache: Dict[int, Tuple[Dict[str, Any], float]] = {}
_ga_old_cache: Dict[int, Tuple[Dict[str, List[str]], float]] = {}
_map_cache: Dict[str, Any] = {"at": 0.0, "new_old": None, "old_new": None, "err": None}
_lock = threading.Lock()
_map_load = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=24, thread_name_prefix="artimg")
# one client for every check: a new client per HEAD builds a TLS context each time (20 files 12.9 s vs 0.3 s)
_http = httpx.Client(timeout=HEAD_TIMEOUT, follow_redirects=True,
                     limits=httpx.Limits(max_connections=32, max_keepalive_connections=32))


class ArticleImageError(ValueError):
    pass


def norm_gen_art(value: Any) -> int:
    """'000001110108453', '1110108453', 1110108453.0 → 1110108453; anything else is refused."""
    s = str(value or "").strip()
    if re.fullmatch(r"\d+\.0+", s):
        s = s.split(".")[0]
    if not re.fullmatch(r"\d{1,18}", s) or int(s) == 0:
        raise ArticleImageError(f"GEN_ART must be a number (got '{value}').")
    return int(s)


def norm_clr(value: Any) -> str:
    return str(value or "").strip().upper()


def _file_ok(name: str) -> bool:
    """Colour codes are letters, digits and _ ; anything else (space, /) cannot be a file on the bucket."""
    return bool(re.fullmatch(r"[0-9A-Za-z_\-.]+", name))


def colour_files(ga: int, code: str) -> List[str]:
    """File names one colour can have (padded name too)."""
    code = norm_clr(code)
    if not code:
        return []
    out = [f"{ga}-{code}.jpg", f"{ga:0{PAD}d}-{code}.jpg"]
    return [n for n in out if _file_ok(n)]


def generic_files(ga: int) -> List[str]:
    return [f"{ga}.{e}" for e in GENERIC_EXT]


# ── existence check (HEAD, cached) ─────────────────────────────────────────────
def _head(url: str, fresh: bool = False) -> bool:
    now = time.time()
    with _lock:
        hit = _url_cache.get(url)
    if hit and not fresh and now - hit[1] < (FOUND_TTL if hit[0] else MISSING_TTL):
        return hit[0]
    ok = False
    try:
        r = _http.head(url)
        ok = r.status_code == 200 and r.headers.get("content-type", "").lower().startswith("image/")
    except Exception as e:                      # network down: do not cache, say not found this time
        logger.warning(f"[article-images] HEAD {url} failed: {e}")
        return False
    with _lock:
        _url_cache[url] = (ok, now)
    return ok


def exists_many(names: List[str], fresh: bool = False) -> Dict[str, bool]:
    names = list(dict.fromkeys(names))
    urls = [f"{BASE_URL}/{n}" for n in names]
    return dict(zip(names, _pool.map(lambda u: _head(u, fresh), urls)))


# ── GEN_ART in the ARS master + colour codes ───────────────────────────────────
def _master(ga: int) -> Dict[str, Any]:
    """MASTER_PRODUCT rows of the GEN_ART. Variant article numbers are GEN_ART × 1000 + n, so a seek on
    the clustered ARTICLE_NUMBER finds them in ms; a GEN_ART_NUMBER scan (1-5 s) only when that finds none."""
    lo, hi = ga * 1000, ga * 1000 + 999
    seek = ("SELECT GEN_ART_NUMBER, GEN_ART_DESC, MAJ_CAT, CLR FROM dbo.MASTER_PRODUCT WITH (NOLOCK) "
            "WHERE ARTICLE_NUMBER = :ga OR ARTICLE_NUMBER BETWEEN :lo AND :hi")
    scan = ("SELECT GEN_ART_NUMBER, GEN_ART_DESC, MAJ_CAT, CLR FROM dbo.MASTER_PRODUCT WITH (NOLOCK) "
            "WHERE GEN_ART_NUMBER = :ga")
    with get_data_engine().connect() as c:
        rows = [r for r in c.execute(text(seek), {"ga": ga, "lo": lo, "hi": hi}).mappings()
                if r["GEN_ART_NUMBER"] is not None and int(r["GEN_ART_NUMBER"]) == ga]
        if not rows:
            rows = list(c.execute(text(scan), {"ga": ga}).mappings())
    clrs = sorted({norm_clr(r["CLR"]) for r in rows if norm_clr(r["CLR"])})
    first = next((r for r in rows if r["GEN_ART_DESC"]), rows[0] if rows else None)
    return {"valid": bool(rows), "desc": (first or {}).get("GEN_ART_DESC"),
            "maj_cat": (first or {}).get("MAJ_CAT"), "clrs": clrs}


# ── SAP colour map: old colour code → new colour code (one small table for every article) ──
def _sf_rows(sql: str, limit: int) -> List[Dict[str, Any]]:
    from app.services import snowflake_config_service as sfc
    if not sfc.is_enabled():
        raise RuntimeError("Snowflake is off")
    return sfc.run_query(sql, row_limit=limit).get("rows", [])


def colour_map(fresh: bool = False) -> Tuple[Optional[Dict[str, List[str]]], Optional[Dict[str, str]], Optional[str]]:
    """(new → [old codes], old → new, error) from BRONZE.ZMM_COLOR_MAP (SAP, ~800 rows; every old code maps
    to ONE new code). Read once per 12 h per server; a failed read is retried after 20 min and the last good
    map is kept meanwhile."""
    now = time.time()
    with _lock:
        m = dict(_map_cache)
    ttl = MAP_TTL if m["new_old"] is not None and not m["err"] else MISSING_TTL
    if m["at"] and not fresh and now - m["at"] < ttl:
        return m["new_old"], m["old_new"], m["err"]
    with _map_load:                                   # one loader at a time; others wait and reuse it
        with _lock:
            m = dict(_map_cache)
        if m["at"] >= now:                            # another request loaded it while this one waited
            return m["new_old"], m["old_new"], m["err"]
        try:
            rows = _sf_rows(MAP_SQL, 20000)
            old_new = {norm_clr(r.get("OLD_COLOR_CODE")): norm_clr(r.get("NEW_COLOR_CODE")) for r in rows
                       if norm_clr(r.get("OLD_COLOR_CODE")) and norm_clr(r.get("NEW_COLOR_CODE"))}
            new_old: Dict[str, List[str]] = {}
            for o, n in sorted(old_new.items()):
                if o != n:
                    new_old.setdefault(n, []).append(o)
            upd = {"at": time.time(), "new_old": new_old, "old_new": old_new, "err": None}
        except Exception as e:
            logger.warning(f"[article-images] colour map: {e}")
            upd = {"at": time.time(), "new_old": m["new_old"], "old_new": m["old_new"], "err": str(e)[:200]}
        with _lock:
            _map_cache.update(upd)
        return upd["new_old"], upd["old_new"], upd["err"]


def _ga_old_codes(ga: int, fresh: bool = False) -> Tuple[Optional[Dict[str, List[str]]], Optional[str]]:
    """The GEN_ART's own new → old colour codes (Snowflake SILVER.VW_PRODUCT_MASTER, 2-4 s, cached 6 h).
    Only read for a colour whose new code has many old codes in the SAP map (MC has 172)."""
    now = time.time()
    with _lock:
        hit = _ga_old_cache.get(ga)
    if hit and not fresh and now - hit[1] < GA_TTL:
        return hit[0], None
    try:
        rows = _sf_rows("SELECT DISTINCT NEW_COLOR_CODE, COLOR_CODE FROM V2RETAIL.SILVER.VW_PRODUCT_MASTER "
                        f"WHERE GEN_ARTICLE_NUMBER = '{int(ga)}'", 500)
    except Exception as e:
        logger.warning(f"[article-images] colour codes of {ga}: {e}")
        return None, str(e)[:200]
    m: Dict[str, List[str]] = {}
    for r in rows:
        new, old = norm_clr(r.get("NEW_COLOR_CODE")), norm_clr(r.get("COLOR_CODE"))
        if new and old and old != new and old not in m.setdefault(new, []):
            m[new].append(old)
    with _lock:
        _ga_old_cache[ga] = (m, now)
    return m, None


def gen_art_master(ga: int, fresh: bool = False) -> Dict[str, Any]:
    now = time.time()
    with _lock:
        hit = _ga_cache.get(ga)
    if hit and not fresh and now - hit[1] < GA_TTL:
        return hit[0]
    info = _master(ga)
    with _lock:
        _ga_cache[ga] = (info, now if info["valid"] else now - GA_TTL + MISSING_TTL)
    return info


# ── the lookup ─────────────────────────────────────────────────────────────────
def lookup(gen_art: Any, clr: Any = None, fresh: bool = False) -> Dict[str, Any]:
    ga = norm_gen_art(gen_art)
    want = norm_clr(clr)
    t0 = time.time()
    info = gen_art_master(ga, fresh=fresh)
    new_old, old_new, sf_err = colour_map()

    # an old code given as CLR (e.g. D_BEG): read it as its new colour (DP_BEG), the option's colour
    if want and want not in info["clrs"] and old_new and want in old_new:
        want = old_new[want]
    # every colour of the GEN_ART (ARS master CLR = new code) with its old code(s); a colour with many
    # old codes in the SAP map takes the GEN_ART's own old codes instead (fewer files to try)
    ga_old: Optional[Dict[str, List[str]]] = None
    colours: Dict[str, List[str]] = {}
    for c in list(info["clrs"]) + ([want] if want else []):
        if not c or c in colours:
            continue
        olds = (new_old or {}).get(c, [])
        if len(olds) > BIG_GROUP:
            if ga_old is None:
                ga_old, err = _ga_old_codes(ga, fresh=fresh)
                sf_err = sf_err or err
            olds = (ga_old or {}).get(c, [])
        colours[c] = [c] + [o for o in olds if o != c]

    plan: List[Tuple[str, str, str]] = []           # (file, clr, code)
    for c, codes in colours.items():
        for code in codes:
            for f in colour_files(ga, code):
                plan.append((f, c, code))
    gen = generic_files(ga)
    found = exists_many([p[0] for p in plan] + gen, fresh=fresh)

    def img(f: str, kind: str, c: Optional[str] = None, code: Optional[str] = None) -> Dict[str, Any]:
        return {"url": f"{BASE_URL}/{f}", "file": f, "kind": kind, "clr": c, "code": code}

    seen, images = set(), []
    per_clr: Dict[str, int] = {c: 0 for c in colours}
    for f, c, code in plan:
        if found.get(f) and f not in seen:
            seen.add(f)
            images.append(img(f, "COLOUR", c, code))
            per_clr[c] += 1
    for f in gen:
        if found.get(f):
            images.append(img(f, "GENERIC"))
            break                                   # one generic picture is enough (same picture, other type)

    option = [i for i in images if want and i["kind"] == "COLOUR" and i["clr"] == want]
    match = "OPTION" if option else ("GEN_ART" if images else "NONE")
    # the option's colour first, then the other colours, generic last
    images.sort(key=lambda i: (0 if (want and i["clr"] == want) else 1 if i["kind"] == "COLOUR" else 2,
                               i["clr"] or "", i["file"]))
    return {
        "base_url": BASE_URL,
        "gen_art": str(ga),
        "clr": want or None,
        "valid": info["valid"],
        "desc": info["desc"],
        "maj_cat": info["maj_cat"],
        "match": match,
        "option": option,
        "images": images,
        "colours": [{"clr": c, "codes": codes, "found": per_clr.get(c, 0), "in_master": c in info["clrs"]}
                    for c, codes in colours.items()],
        "tried": [f"{BASE_URL}/{f}" for f in dict.fromkeys([p[0] for p in plan if p[1] == want] + gen)],
        "sf_ok": new_old is not None,
        "sf_err": sf_err,
        "ms": int((time.time() - t0) * 1000),
    }
