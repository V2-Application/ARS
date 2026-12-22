"""
What one user may read from a generic table — All Tables data page, Data Editor,
Export Data (preview, jobs, the /tables/{t}/export stream).

  rows     the user's data scope (Settings › Row-Level Security › Data scope) on the
           table's ST_CD / MAJ_CAT columns — tables without them are not limited;
  columns  column permissions (rls_column_restrictions for the user's roles):
           a hidden column is dropped, a masked one shows its mask, and neither
           can be filtered, sorted or listed as distinct values (that would leak it).

SUPER_ADMIN skips column permissions (as the pages always did); ADMIN / SUPER_ADMIN
are never row-limited (rls_scope). Writes are not limited here.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

from sqlalchemy import text

DEFAULT_MASK = "***"


def table_columns(table_name: str, engine=None) -> List[str]:
    if engine is None:
        from app.database.session import get_data_engine
        engine = get_data_engine()
    with engine.connect() as conn:
        return [r[0] for r in conn.execute(text(
            "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = :t "
            "ORDER BY ORDINAL_POSITION"), {"t": table_name})]


def column_rules(db, table_name: str, user) -> Dict[str, dict]:
    """COLUMN (upper) → {"hidden": bool, "mask": str | None} for the user's roles."""
    from app.security.dependencies import get_restricted_columns
    roles = list(getattr(user, "role_codes", []) or [])
    if "SUPER_ADMIN" in roles or not roles:
        return {}
    out = {}
    for col, r in (get_restricted_columns(db, table_name, roles) or {}).items():
        hidden = not r.get("visible", True)
        masked = bool(r.get("masked"))
        if hidden or masked:
            out[str(col).upper()] = {"hidden": hidden,
                                     "mask": None if hidden else (r.get("mask_pattern") or DEFAULT_MASK)}
    return out


@dataclass
class TableAccess:
    table: str
    scope_sql: str = ""                                    # " AND [ST_CD] IN (…)" — '' = every row
    rules: Dict[str, dict] = field(default_factory=dict)   # see column_rules

    def blocks(self, column: Optional[str]) -> bool:
        """Hidden or masked: no filter, sort or distinct list on it."""
        return bool(column) and str(column).upper() in self.rules

    def hidden(self, column: str) -> bool:
        r = self.rules.get(str(column).upper())
        return bool(r and r["hidden"])

    def hidden_columns(self, columns: Iterable[str]) -> List[str]:
        return [c for c in columns if self.hidden(c)]

    def masked_columns(self, columns: Iterable[str]) -> List[str]:
        return [c for c in columns if self.blocks(c) and not self.hidden(c)]

    def columns(self, columns: Iterable[str]) -> List[str]:
        return [c for c in columns if not self.hidden(c)]

    def filters(self, filters: Optional[dict]) -> Optional[dict]:
        if not filters or not self.rules:
            return filters
        return {k: v for k, v in filters.items() if not self.blocks(k)}

    def where(self, where_clause: str = "") -> str:
        """Add the row scope to a 'WHERE …' clause ('' or 'WHERE …')."""
        if not self.scope_sql:
            return where_clause or ""
        return (where_clause or "WHERE 1=1") + self.scope_sql

    def rows(self, rows: List[dict]) -> List[dict]:
        if not self.rules:
            return rows
        out = []
        for r in rows:
            d = {}
            for k, v in r.items():
                rule = self.rules.get(str(k).upper())
                if rule is None:
                    d[k] = v
                elif not rule["hidden"]:
                    d[k] = rule["mask"]
            out.append(d)
        return out

    def df(self, df):
        if not self.rules or df is None:
            return df
        drop = [c for c in df.columns if self.hidden(c)]
        if drop:
            df = df.drop(columns=drop)
        for c in df.columns:
            rule = self.rules.get(str(c).upper())
            if rule:
                df[c] = rule["mask"]
        return df


def access_for(db, user, scope, table_name: str, columns: Optional[List[str]] = None) -> TableAccess:
    """The user's TableAccess for one table (`scope` from get_data_scope)."""
    scope_sql = ""
    if scope is not None and not scope.unlimited:
        scope_sql = scope.table_sql(columns if columns is not None else table_columns(table_name))
    return TableAccess(table=table_name, scope_sql=scope_sql, rules=column_rules(db, table_name, user))
