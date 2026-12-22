"""
Row-level data scope — which stores and products a user may see.

Rules live in rls_scope_rules (app.models.rls.ScopeRule), given to a user or
to a role, at any level of the two hierarchies below. A user's scope is the
union of their own rules, the rules of their active roles and their older
grants (rls_user_store_access / _region_access / _category_access):

    STORE    Zone › Region › Area › State,  RDC › Hub,  Store     (VW_MASTER_STORE)
    PRODUCT  Segment › Division › Sub-division › MAJ_CAT          (vw_master_product)

Within a dimension rules are OR-ed; STORE and PRODUCT are AND-ed; a dimension
with no rule is not limited. SUPER_ADMIN and ADMIN are never limited.

Readers apply it with scope.sql(store_col=…, product_col=…) (an " AND … IN (…)"
fragment for a WHERE clause) or scope.filter_df / filter_rows. Engine runs
(MSA, listing, allocation) work on the whole company and do not use it.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, Iterable, List, Optional

from loguru import logger
from sqlalchemy import text

STORE_LEVELS = [("ZONE", "Zone"), ("REG", "Region"), ("AREA", "Area"), ("STATE", "State"),
                ("RDC", "RDC"), ("HUB", "Hub"), ("ST_CD", "Store")]
PRODUCT_LEVELS = [("SEG", "Segment"), ("DIV", "Division"), ("SUB_DIV", "Sub-division"), ("MAJ_CAT", "MAJ_CAT")]
LEVELS = {"STORE": STORE_LEVELS, "PRODUCT": PRODUCT_LEVELS}
UNLIMITED_ROLES = {"SUPER_ADMIN", "ADMIN"}

_MASTER_SQL = {
    "STORE": "SELECT ST_CD, ST_NM, ZONE, REG, AREA, STATE, RDC, HUB FROM VW_MASTER_STORE WHERE ST_CD IS NOT NULL",
    "PRODUCT": "SELECT DISTINCT SEG, DIV, SUB_DIV, MAJ_CAT FROM vw_master_product WHERE MAJ_CAT IS NOT NULL",
}
_KEY = {"STORE": "ST_CD", "PRODUCT": "MAJ_CAT"}
_TTL = 600
# A load that truncates a master table (e.g. the VM-DBA SSIS job on MASTER_ART_BROADER_MENU,
# under vw_master_product) holds a schema lock that every reader queues behind — on 12 Nov 2026
# for ~35 min, which froze the whole server. So a reload waits at most this long for a lock…
_LOCK_WAIT_MS = 5000
# …and after a failed reload the last list is used this long before the next try.
_RETRY_AFTER = 60
_cache: Dict[str, tuple] = {}
_lock = threading.Lock()
_loading = {d: threading.Lock() for d in _MASTER_SQL}   # one reload per dimension at a time
_failed_at: Dict[str, float] = {}
_last_error: Dict[str, BaseException] = {}   # why the last reload failed (for the message)


class MasterUnavailable(RuntimeError):
    """The store / product master can't be read just now and no earlier copy is held. Callers
    fail the request (503) rather than guess a scope: empty would hide everything, none would
    show everything."""


def _norm(v) -> str:
    return "" if v is None else str(v).strip().upper()


def _unavailable(dimension: str, cause: Optional[BaseException] = None) -> MasterUnavailable:
    what = "store" if dimension == "STORE" else "product"
    if cause is not None and _is_broken_view(cause):
        # 20-Nov-2026: a reload dropped columns VW_MASTER_STORE reads — "being reloaded,
        # try again" was wrong for 12 hours. Say what it is so someone fixes the view.
        view = "VW_MASTER_STORE" if dimension == "STORE" else "vw_master_product"
        return MasterUnavailable(f"The {what} master view ({view}) is broken: a column it reads is "
                                 f"missing from its source table, so your data access can't be "
                                 f"checked. Please tell the ARS admin.")
    return MasterUnavailable(f"The {what} master is being reloaded and can't be read just now, "
                             f"so your data access can't be checked. Try again in a minute.")


def _is_broken_view(e: BaseException) -> bool:
    """SQL Server's 'binding errors' (4413) / invalid column (207) / invalid object (208)."""
    s = str(getattr(e, "orig", None) or e)
    return any(k in s for k in ("(4413)", "(207)", "(208)", "binding errors", "Invalid column name"))


def _read_master(dimension: str, engine=None) -> List[dict]:
    if engine is None:
        from app.database.session import get_data_engine
        engine = get_data_engine()
    with engine.connect() as conn:
        conn.execute(text(f"SET LOCK_TIMEOUT {_LOCK_WAIT_MS}"))
        try:
            return [{k: (str(v).strip() if v is not None else None) for k, v in r._mapping.items()}
                    for r in conn.execute(text(_MASTER_SQL[dimension]))]
        finally:
            try:                                  # pooled connection: don't hand the timeout on
                conn.execute(text("SET LOCK_TIMEOUT -1"))
            except Exception:
                pass


def master_rows(dimension: str, engine=None) -> List[dict]:
    """The hierarchy rows of a dimension (cached 10 min): stores with their levels, or
    one row per (SEG, DIV, SUB_DIV, MAJ_CAT).

    Never holds a request for long: one request reloads a stale list while the others keep
    using the old one; the reload waits at most _LOCK_WAIT_MS for a lock, and if it fails the
    old list stays in use for _RETRY_AFTER. Only with no list read yet does a request wait
    for the reload — and if that fails it raises MasterUnavailable."""
    now = time.time()
    with _lock:
        hit = _cache.get(dimension)
    if hit and (now - hit[0] < _TTL or now - _failed_at.get(dimension, 0) < _RETRY_AFTER):
        return hit[1]
    loader = _loading[dimension]
    if hit:
        if not loader.acquire(blocking=False):    # another request is reloading it
            return hit[1]
    elif not loader.acquire(timeout=_LOCK_WAIT_MS / 1000 + 30):
        raise _unavailable(dimension)
    try:
        with _lock:
            cur = _cache.get(dimension)
        now = time.time()
        if cur and now - cur[0] < _TTL:           # loaded while this request waited
            return cur[1]
        if now - _failed_at.get(dimension, 0) < _RETRY_AFTER:
            if cur:
                return cur[1]
            raise _unavailable(dimension, _last_error.get(dimension))
        try:
            rows = _read_master(dimension, engine)
        except Exception as e:
            _failed_at[dimension] = time.time()
            if cur:
                logger.warning(f"[rls-scope] {dimension} master reload failed, using the list from "
                               f"{(now - cur[0]) / 60:.0f} min ago: {e}")
                return cur[1]
            logger.error(f"[rls-scope] {dimension} master can't be read and no earlier list is held: {e}")
            _last_error[dimension] = e
            raise _unavailable(dimension, e) from e
        _failed_at.pop(dimension, None)
        _last_error.pop(dimension, None)
        with _lock:
            _cache[dimension] = (time.time(), rows)
        return rows
    finally:
        loader.release()


def set_master_rows(dimension: str, rows: List[dict]) -> None:
    """Prime the cache (tests, harness)."""
    with _lock:
        _cache[dimension] = (time.time(), rows)
    _failed_at.pop(dimension, None)


def _resolve(dimension: str, rules: Iterable[dict], rows: List[dict]) -> FrozenSet[str]:
    by_level: Dict[str, set] = {}
    for r in rules:
        by_level.setdefault(r["level"], set()).add(_norm(r["value"]))
    key = _KEY[dimension]
    return frozenset(_norm(row[key]) for row in rows
                     if any(_norm(row.get(lv)) in vals for lv, vals in by_level.items()))


def _quote(vals: Iterable[str]) -> str:
    return ", ".join("'" + v.replace("'", "''") + "'" for v in sorted(vals))


@dataclass(frozen=True)
class Scope:
    stores: Optional[FrozenSet[str]] = None      # None = every store
    majcats: Optional[FrozenSet[str]] = None     # None = every MAJ_CAT
    rules: tuple = field(default_factory=tuple)  # the rules it was built from (for messages / UI)

    @property
    def unlimited(self) -> bool:
        return self.stores is None and self.majcats is None

    def sql(self, store_col: Optional[str] = None, product_col: Optional[str] = None) -> str:
        """' AND <store_col> IN (…) AND <product_col> IN (…)' for the limited dimensions
        ('' when nothing limits). An empty scope gives ' AND 1 = 0'."""
        out = ""
        for col, vals in ((store_col, self.stores), (product_col, self.majcats)):
            if col and vals is not None:
                # plain IN keeps index seeks; Rep_Data's CI collation already ignores case and
                # trailing blanks, and the values are the master's trimmed codes
                out += f" AND {col} IN ({_quote(vals)})" if vals else " AND 1 = 0"
        return out

    def allows(self, store=None, majcat=None) -> bool:
        if store is not None and self.stores is not None and _norm(store) not in self.stores:
            return False
        if majcat is not None and self.majcats is not None and _norm(majcat) not in self.majcats:
            return False
        return True

    def filter_rows(self, rows: List[dict], store_key: Optional[str] = "ST_CD",
                    product_key: Optional[str] = "MAJ_CAT") -> List[dict]:
        if self.unlimited:
            return rows
        return [r for r in rows if self.allows(r.get(store_key) if store_key else None,
                                               r.get(product_key) if product_key else None)]

    def filter_df(self, df, store_col: str = "ST_CD", product_col: str = "MAJ_CAT"):
        if self.unlimited or df is None or df.empty:
            return df
        mask = None
        for col, vals in ((store_col, self.stores), (product_col, self.majcats)):
            if col in df.columns and vals is not None:
                m = df[col].map(_norm).isin(vals)
                mask = m if mask is None else (mask & m)
        return df if mask is None else df[mask]

    def limits(self, columns: Iterable[str]) -> bool:
        """Does this scope limit a table with these columns?"""
        cols = {c.upper() for c in columns}
        return (self.stores is not None and "ST_CD" in cols) or (self.majcats is not None and "MAJ_CAT" in cols)

    def table_sql(self, columns: Iterable[str]) -> str:
        """sql() for a table, using its ST_CD / MAJ_CAT columns when it has them."""
        cols = {c.upper(): c for c in columns}
        return self.sql(store_col=f"[{cols['ST_CD']}]" if "ST_CD" in cols else None,
                        product_col=f"[{cols['MAJ_CAT']}]" if "MAJ_CAT" in cols else None)


UNLIMITED = Scope()


# ── rules ────────────────────────────────────────────────────────────────────
def rules_for(db, user) -> List[dict]:
    """Every active rule that applies to `user`: own, via active roles, and older grants."""
    from app.models.rls import ScopeRule, UserCategoryAccess, UserRegionAccess, UserStoreAccess
    role_ids = {r.id: r.role_name for r in user.roles}
    out: List[dict] = []
    try:
        q = db.query(ScopeRule).filter(ScopeRule.is_active == True)  # noqa: E712
        for r in q.filter(((ScopeRule.subject_type == "USER") & (ScopeRule.subject_id == user.id))
                          | ((ScopeRule.subject_type == "ROLE") & (ScopeRule.subject_id.in_(list(role_ids) or [-1])))):
            out.append(dict(id=r.id, dimension=r.dimension, level=r.level, value=r.value,
                            source="user" if r.subject_type == "USER" else f"role {role_ids.get(r.subject_id)}",
                            legacy=None))
    except Exception as e:                       # table not created yet (first start of this build)
        logger.warning(f"[rls] scope rules unreadable: {e}")
    for s in db.query(UserStoreAccess).filter(UserStoreAccess.user_id == user.id, UserStoreAccess.is_active == True):  # noqa: E712
        out.append(dict(id=s.id, dimension="STORE", level="ST_CD", value=s.store_code, source="user", legacy="store"))
    for g in db.query(UserRegionAccess).filter(UserRegionAccess.user_id == user.id, UserRegionAccess.is_active == True):  # noqa: E712
        for level, value in (("REG", g.region), ("HUB", g.hub)):
            if value:
                out.append(dict(id=g.id, dimension="STORE", level=level, value=value, source="user", legacy="region"))
    try:
        for c in db.query(UserCategoryAccess).filter(UserCategoryAccess.user_id == user.id,
                                                     UserCategoryAccess.is_active == True):  # noqa: E712
            level, value = next(((lv, v) for lv, v in (("MAJ_CAT", c.major_category), ("SUB_DIV", c.sub_division),
                                                         ("DIV", c.division)) if v), (None, None))
            if level:
                out.append(dict(id=c.id, dimension="PRODUCT", level=level, value=value, source="user", legacy="category"))
    except Exception as e:
        logger.warning(f"[rls] category access unreadable: {e}")
    return out


_scope_cache: Dict[tuple, tuple] = {}
_rules_cache: Dict[tuple, tuple] = {}


def clear_cache() -> None:
    """After a rule or grant changes (Settings › Row-Level Security)."""
    _scope_cache.clear()
    _rules_cache.clear()


def never_limited(user) -> bool:
    """SUPER_ADMIN / ADMIN see everything: rules given to them are kept but do not apply."""
    return bool(UNLIMITED_ROLES & set(user.role_codes))


def scope_for(db, user, engine=None) -> Scope:
    """The user's resolved scope (UNLIMITED for SUPER_ADMIN / ADMIN or when no rule applies)."""
    if never_limited(user):
        return UNLIMITED
    # a page fires ~10 requests: read the user's rules once a minute, not each time
    key = (user.id, tuple(sorted(r.id for r in user.roles)))
    hit = _rules_cache.get(key)
    if hit and time.time() - hit[0] < 60:
        rules = hit[1]
    else:
        rules = rules_for(db, user)
        _rules_cache[key] = (time.time(), rules)
    if not rules:
        return UNLIMITED
    sig = (user.id, tuple(sorted((r["dimension"], r["level"], _norm(r["value"])) for r in rules)))
    hit = _scope_cache.get(sig)
    if hit and time.time() - hit[0] < 120:
        return hit[1]
    dims = {d: [r for r in rules if r["dimension"] == d] for d in LEVELS}
    scope = Scope(
        stores=_resolve("STORE", dims["STORE"], master_rows("STORE", engine)) if dims["STORE"] else None,
        majcats=_resolve("PRODUCT", dims["PRODUCT"], master_rows("PRODUCT", engine)) if dims["PRODUCT"] else None,
        rules=tuple((r["dimension"], r["level"], r["value"], r["source"]) for r in rules),
    )
    _scope_cache[sig] = (time.time(), scope)
    return scope


def describe(scope: Scope) -> str:
    if scope.unlimited:
        return "All stores and products"
    parts = []
    if scope.stores is not None:
        parts.append(f"{len(scope.stores)} store(s)")
    if scope.majcats is not None:
        parts.append(f"{len(scope.majcats)} MAJ_CAT(s)")
    return "Limited to " + " and ".join(parts)
