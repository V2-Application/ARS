"""
Table views kept on the server, per user and as an admin default (user, 2026-11-19: "only admin user can
set default layout … display setting and column hide / show as others can set user based; if not set by
user self then default"; "admin user if changes in table format then ask for implement this in global or
self; same format use every user; also user can change view as per their requirement and format save based
on user").

One row per (SCOPE, USER_ID, TABLE_ID) in the system DB table ARS_UI_TABLE_PREFS:
    SCOPE    'DEFAULT' (USER_ID 0, set by an admin — every user sees it unless they have their own)
             'USER'    (the user's own view — follows them to any PC / browser)
    TABLE_ID '*'                        the Display for all tables (rows, text, numbers … key by key)
             '<prefsPrefix><table id>'  one table's layout: hidden / order / widths / groups / sort / its own Display
    PREFS    the JSON the table saves (GhTable); filters and search stay in the browser
A table uses the user's own row, else the default, else its built-in look; the Display for all tables is
merged key by key (the user's own keys over the default's). Admin = role ADMIN or SUPER_ADMIN.
Times are IST (now_ist).

Named views (user, 2026-11-27: "is this possible to view format defined user wise so that can select as
required"): a user keeps several layouts of a table under names and picks one; an admin can publish a named
view for everyone. Kept in the same table, one row per table holding every name (so no new column):
    SCOPE    'VIEWS'   USER_ID = the user   the user's own named views of TABLE_ID
             'SVIEWS'  USER_ID 0            named views an admin published for everyone
    PREFS    {"views": {"<name>": {"prefs": {...layout...}, "by": "<username>", "at": "<IST iso>",
                                   "label": "<the table's name>", "page": "<the page it was saved on>"}}}
Older builds read only DEFAULT / USER rows, so these rows never change what they show.

Header names (user, 2026-11-30: "double click on header and change name as required and manage internally …
in complete application"; "build it with shown and default only"; "this feature only admin and superadmin";
"need directory … central all headers related this application … can manage from there also"): the system
DB table ARS_UI_TABLE_COLUMNS, one row per (TABLE_ID, COL_KEY):
    TABLE_ID       the table (GhTable prefsPrefix + id, the same id as its layout)
    COL_KEY        the column's internal name (its key in the code and the data) — never changes
    DEFAULT_LABEL  the header the page draws (as last seen), TABLE_LABEL / PAGE where the table is
    SHOWN_NAME     the name an admin gave it — every user's header shows it; NULL = the default
    LAST_SEEN      the last day a browser drew the table (the column directory grows as tables are opened)
Every signed-in user's browser reports the columns of the tables it draws (once per session per table);
only ADMIN / SUPER_ADMIN set or clear a shown name (Settings › Header names lists every column).
"""
from __future__ import annotations

import datetime as _dt
import json
import threading
from typing import Any, Dict, List, Optional

from sqlalchemy import (Column, DateTime, Integer, MetaData, Table, Unicode, UnicodeText, UniqueConstraint,
                        and_, delete, func, insert, select, update)

from app.core.ist_time import now_ist
from app.database.session import get_system_engine

ADMIN_ROLES = {"ADMIN", "SUPER_ADMIN"}
ALL_TABLES = "*"
MAX_JSON = 200_000          # one table's layout is a few KB; refuse anything absurd
MAX_ID = 300
VIEWS, SHARED_VIEWS = "VIEWS", "SVIEWS"   # named views: the user's own / published for everyone
MAX_VIEW_NAME = 60
MAX_VIEWS = 30              # named views per table, per user (and published)

meta = MetaData()
PREFS = Table(
    "ARS_UI_TABLE_PREFS", meta,
    Column("ID", Integer, primary_key=True, autoincrement=True),
    Column("SCOPE", Unicode(10), nullable=False),          # DEFAULT | USER
    Column("USER_ID", Integer, nullable=False),            # 0 for DEFAULT
    Column("USERNAME", Unicode(100)),
    Column("TABLE_ID", Unicode(MAX_ID), nullable=False),
    Column("LABEL", Unicode(300)),                         # what the table is called (its CSV name)
    Column("PAGE", Unicode(300)),                          # the page it was set on (/reports/alc-report)
    Column("PREFS", UnicodeText, nullable=False),
    Column("UPDATED_BY", Unicode(100)),
    Column("UPDATED_AT", DateTime),
    UniqueConstraint("SCOPE", "USER_ID", "TABLE_ID", name="UQ_ARS_UI_TABLE_PREFS"),
)
MAX_KEY = 200
MAX_NAME = 60               # a shown header name
MAX_COLS = 600              # columns one table may report
COLS = Table(
    "ARS_UI_TABLE_COLUMNS", meta,
    Column("ID", Integer, primary_key=True, autoincrement=True),
    Column("TABLE_ID", Unicode(MAX_ID), nullable=False),
    Column("COL_KEY", Unicode(MAX_KEY), nullable=False),
    Column("DEFAULT_LABEL", Unicode(300)),
    Column("TABLE_LABEL", Unicode(300)),
    Column("PAGE", Unicode(300)),
    Column("SHOWN_NAME", Unicode(MAX_NAME)),
    Column("UPDATED_BY", Unicode(100)),
    Column("UPDATED_AT", DateTime),
    Column("LAST_SEEN", DateTime),
    UniqueConstraint("TABLE_ID", "COL_KEY", name="UQ_ARS_UI_TABLE_COLUMNS"),
)

_engine_override = None     # tests / review server point this at their own engine
_ready: Dict[int, bool] = {}
_lock = threading.Lock()


def engine():
    return _engine_override or get_system_engine()


def ensure() -> None:
    """Create the table once per process (checkfirst — never touches an existing one)."""
    e = engine()
    if _ready.get(id(e)):
        return
    with _lock:
        if not _ready.get(id(e)):
            meta.create_all(e, checkfirst=True)
            _ready[id(e)] = True


def is_admin(user) -> bool:
    return bool(ADMIN_ROLES & set(getattr(user, "role_codes", None) or []))


def _check(table_id: str, prefs: Any) -> str:
    tid = (table_id or "").strip()
    if not tid or len(tid) > MAX_ID:
        raise ValueError("table_id must be 1–300 characters")
    if not isinstance(prefs, dict):
        raise ValueError("prefs must be an object")
    raw = json.dumps(prefs, separators=(",", ":"), default=str)
    if len(raw) > MAX_JSON:
        raise ValueError("layout too large")
    return raw


def _load_json(s: Optional[str]) -> Dict[str, Any]:
    try:
        v = json.loads(s or "{}")
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def _views_of(raw: Optional[str]) -> Dict[str, Any]:
    v = _load_json(raw).get("views")
    return v if isinstance(v, dict) else {}


def load(user) -> Dict[str, Any]:
    """Everything a signed-in user's tables need: the defaults, the user's own views, the user's named
    views and the named views published for everyone."""
    ensure()
    uid = int(user.id)
    with engine().connect() as c:
        rows = c.execute(select(PREFS).where(
            (PREFS.c.SCOPE.in_(["DEFAULT", SHARED_VIEWS]))
            | and_(PREFS.c.SCOPE.in_(["USER", VIEWS]), PREFS.c.USER_ID == uid))).mappings().all()
    defaults, mine, views, shared = {}, {}, {}, {}
    for r in rows:
        if r["SCOPE"] == "DEFAULT":
            defaults[r["TABLE_ID"]] = {"prefs": _load_json(r["PREFS"]), "label": r["LABEL"], "page": r["PAGE"],
                                       "updated_by": r["UPDATED_BY"], "updated_at": r["UPDATED_AT"]}
        elif r["SCOPE"] == "USER":
            mine[r["TABLE_ID"]] = _load_json(r["PREFS"])
        elif r["SCOPE"] == VIEWS:
            views[r["TABLE_ID"]] = _views_of(r["PREFS"])
        else:
            shared[r["TABLE_ID"]] = _views_of(r["PREFS"])
    return {"defaults": defaults, "mine": mine, "views": {k: v for k, v in views.items() if v},
            "shared_views": {k: v for k, v in shared.items() if v}, "col_names": col_names(),
            "admin": is_admin(user), "user": user.username}


# ── header names ────────────────────────────────────────────────────────────────────────────────────
def _short(v, n: int) -> Optional[str]:
    t = " ".join(str(v).split()) if v is not None else ""
    return t[:n] or None


def col_names() -> Dict[str, Dict[str, str]]:
    """{table_id: {col_key: shown name}} — every header an admin renamed (every user's tables read it)."""
    ensure()
    with engine().connect() as c:
        rows = c.execute(select(COLS.c.TABLE_ID, COLS.c.COL_KEY, COLS.c.SHOWN_NAME)
                         .where(COLS.c.SHOWN_NAME.isnot(None))).all()
    out: Dict[str, Dict[str, str]] = {}
    for tid, key, name in rows:
        if name:
            out.setdefault(tid, {})[key] = name
    return out


def report_columns(table_id: str, columns: List[Dict[str, Any]], table_label: Optional[str] = None,
                   page: Optional[str] = None) -> int:
    """A browser drew the table: add its columns to the directory (new ones), keep each default header and
    where the table is up to date, and mark the table seen today. Shown names are never touched here.
    Returns how many rows were added or changed."""
    tid = (table_id or "").strip()
    if not tid or len(tid) > MAX_ID:
        raise ValueError("table_id must be 1–300 characters")
    if len(columns or []) > MAX_COLS:
        raise ValueError(f"at most {MAX_COLS} columns")
    want: Dict[str, Optional[str]] = {}
    for c in columns or []:
        k = str((c or {}).get("key") or "").strip()
        if k and len(k) <= MAX_KEY:
            want[k] = _short(c.get("label"), 300)
    if not want:
        return 0
    ensure()
    now = now_ist()
    day = _dt.datetime(now.year, now.month, now.day)
    tl, pg = _short(table_label, 300), _short(page, 300)
    n = 0
    with engine().begin() as c:
        have = {r[0]: r for r in c.execute(select(COLS.c.COL_KEY, COLS.c.DEFAULT_LABEL, COLS.c.TABLE_LABEL, COLS.c.PAGE,
                                                  COLS.c.LAST_SEEN).where(COLS.c.TABLE_ID == tid)).all()}
        new = [{"TABLE_ID": tid, "COL_KEY": k, "DEFAULT_LABEL": lab, "TABLE_LABEL": tl, "PAGE": pg, "LAST_SEEN": now}
               for k, lab in want.items() if k not in have]
        if new:
            c.execute(insert(COLS), new)
            n += len(new)
        for k, lab in want.items():
            r = have.get(k)
            if r is None:
                continue
            ch = {}
            if lab and lab != r[1]:
                ch["DEFAULT_LABEL"] = lab
            if tl and tl != r[2]:
                ch["TABLE_LABEL"] = tl
            if pg and pg != r[3]:
                ch["PAGE"] = pg
            if r[4] is None or r[4] < day:
                ch["LAST_SEEN"] = now
            if ch:
                c.execute(update(COLS).where(and_(COLS.c.TABLE_ID == tid, COLS.c.COL_KEY == k)).values(**ch))
                n += 1
    return n


def set_col_names(user, items: List[Dict[str, Any]]) -> int:
    """Admin: give columns a shown name (empty / None = back to the default header). Each item:
    {table_id, col_key, name, default_label?, table_label?, page?}; a column not in the directory yet is
    added. Returns how many columns changed."""
    if not is_admin(user):
        raise PermissionError("Only an admin can rename headers")
    if not items:
        return 0
    if len(items) > 5000:
        raise ValueError("at most 5000 headers at a time")
    ensure()
    now = now_ist()
    n = 0
    with engine().begin() as c:
        for it in items:
            tid = str(it.get("table_id") or "").strip()
            key = str(it.get("col_key") or "").strip()
            if not tid or len(tid) > MAX_ID or not key or len(key) > MAX_KEY:
                raise ValueError("table_id and col_key are required")
            name = " ".join(str(it.get("name") or "").split())
            if len(name) > MAX_NAME:
                raise ValueError(f"a header name can have at most {MAX_NAME} characters")
            vals = {"SHOWN_NAME": name or None, "UPDATED_BY": user.username, "UPDATED_AT": now}
            key_w = and_(COLS.c.TABLE_ID == tid, COLS.c.COL_KEY == key)
            if c.execute(update(COLS).where(key_w).values(**vals)).rowcount:
                n += 1
                continue
            c.execute(insert(COLS).values(TABLE_ID=tid, COL_KEY=key, DEFAULT_LABEL=_short(it.get("default_label"), 300),
                                          TABLE_LABEL=_short(it.get("table_label"), 300), PAGE=_short(it.get("page"), 300),
                                          LAST_SEEN=now, **vals))
            n += 1
    return n


def list_columns() -> List[Dict[str, Any]]:
    """Settings › Header names: every column of every table drawn since the feature went live."""
    ensure()
    with engine().connect() as c:
        rows = c.execute(select(COLS).order_by(COLS.c.PAGE, COLS.c.TABLE_ID, COLS.c.ID)).mappings().all()
    return [{"table_id": r["TABLE_ID"], "col_key": r["COL_KEY"], "default_label": r["DEFAULT_LABEL"],
             "table_label": r["TABLE_LABEL"], "page": r["PAGE"], "shown_name": r["SHOWN_NAME"],
             "updated_by": r["UPDATED_BY"], "updated_at": r["UPDATED_AT"], "last_seen": r["LAST_SEEN"]} for r in rows]


def _upsert(scope: str, uid: int, username: Optional[str], table_id: str, prefs: Dict[str, Any],
            by: Optional[str], label: Optional[str] = None, page: Optional[str] = None) -> None:
    raw = _check(table_id, prefs)
    ensure()
    key = and_(PREFS.c.SCOPE == scope, PREFS.c.USER_ID == uid, PREFS.c.TABLE_ID == table_id.strip())
    vals = {"PREFS": raw, "UPDATED_BY": by, "UPDATED_AT": now_ist(), "USERNAME": username,
            "LABEL": (label or None) and str(label)[:300], "PAGE": (page or None) and str(page)[:300]}
    with engine().begin() as c:
        n = c.execute(update(PREFS).where(key).values(**vals)).rowcount
        if not n:
            c.execute(insert(PREFS).values(SCOPE=scope, USER_ID=uid, TABLE_ID=table_id.strip(), **vals))


def _delete(scope: str, uid: int, table_id: str) -> int:
    ensure()
    with engine().begin() as c:
        return c.execute(delete(PREFS).where(and_(PREFS.c.SCOPE == scope, PREFS.c.USER_ID == uid,
                                                   PREFS.c.TABLE_ID == (table_id or "").strip()))).rowcount


def save_mine(user, table_id: str, prefs: Dict[str, Any], label: Optional[str] = None, page: Optional[str] = None) -> None:
    _upsert("USER", int(user.id), user.username, table_id, prefs, user.username, label, page)


def clear_mine(user, table_id: str) -> int:
    """Back to default: the user's own view of the table goes."""
    return _delete("USER", int(user.id), table_id)


def save_default(user, table_id: str, prefs: Dict[str, Any], label: Optional[str] = None, page: Optional[str] = None) -> None:
    if not is_admin(user):
        raise PermissionError("Only an admin can set the default layout")
    _upsert("DEFAULT", 0, None, table_id, prefs, user.username, label, page)


def clear_default(user, table_id: str) -> int:
    if not is_admin(user):
        raise PermissionError("Only an admin can clear the default layout")
    return _delete("DEFAULT", 0, table_id)


def _view_name(name: str) -> str:
    n = " ".join(str(name or "").split())
    if not n or len(n) > MAX_VIEW_NAME:
        raise ValueError(f"a view name must be 1–{MAX_VIEW_NAME} characters")
    return n


def _edit_views(scope: str, uid: int, username: Optional[str], table_id: str, by: Optional[str], change,
                label: Optional[str] = None, page: Optional[str] = None) -> Dict[str, Any]:
    """Read the table's named views row, change it (change(views) edits the dict in place) and write it back
    in one transaction (row locked on SQL Server), so two saves never lose each other's view. No views left
    → the row goes. Returns the views after the change."""
    tid = (table_id or "").strip()
    if not tid or len(tid) > MAX_ID:
        raise ValueError("table_id must be 1–300 characters")
    ensure()
    key = and_(PREFS.c.SCOPE == scope, PREFS.c.USER_ID == uid, PREFS.c.TABLE_ID == tid)
    with engine().begin() as c:
        # SQL Server: hold the row (or the gap where it will go) until the write — the mssql dialect drops
        # with_for_update, so the hint says it; other databases ignore the hint
        row = c.execute(select(PREFS.c.ID, PREFS.c.PREFS).where(key)
                        .with_hint(PREFS, "WITH (UPDLOCK, HOLDLOCK)", "mssql")).first()
        views = _views_of(row[1]) if row else {}
        if change(views) is False:            # nothing changed: no write
            return views
        if not views:
            if row:
                c.execute(delete(PREFS).where(key))
            return {}
        raw = _check(tid, {"views": views})
        vals = {"PREFS": raw, "UPDATED_BY": by, "UPDATED_AT": now_ist(), "USERNAME": username}
        if label:
            vals["LABEL"] = str(label)[:300]
        if page:
            vals["PAGE"] = str(page)[:300]
        if row:
            c.execute(update(PREFS).where(key).values(**vals))
        else:
            c.execute(insert(PREFS).values(SCOPE=scope, USER_ID=uid, TABLE_ID=tid, **vals))
    return views


def save_view(user, table_id: str, name: str, prefs: Dict[str, Any], shared: bool = False,
              label: Optional[str] = None, page: Optional[str] = None) -> Dict[str, Any]:
    """Keep a layout under a name: the user's own, or (admin, shared=True) published for everyone. The same
    name again replaces that view."""
    if shared and not is_admin(user):
        raise PermissionError("Only an admin can publish a view for everyone")
    n = _view_name(name)
    _check(table_id, prefs)

    def change(views):
        if n not in views and len(views) >= MAX_VIEWS:
            raise ValueError(f"at most {MAX_VIEWS} views per table — delete one first")
        views[n] = {"prefs": prefs, "by": user.username, "at": now_ist().isoformat(timespec="seconds"),
                    **({"label": str(label)[:300]} if label else {}), **({"page": str(page)[:300]} if page else {})}
    if shared:
        return _edit_views(SHARED_VIEWS, 0, None, table_id, user.username, change, label, page)
    return _edit_views(VIEWS, int(user.id), user.username, table_id, user.username, change, label, page)


def delete_view(user, table_id: str, name: str, shared: bool = False) -> bool:
    """Delete a named view (a published one: admins only). True when it was there."""
    if shared and not is_admin(user):
        raise PermissionError("Only an admin can delete a view published for everyone")
    n = " ".join(str(name or "").split())
    found = []

    def change(views):
        if n not in views:
            return False
        del views[n]
        found.append(n)
    if shared:
        _edit_views(SHARED_VIEWS, 0, None, table_id, user.username, change)
    else:
        _edit_views(VIEWS, int(user.id), user.username, table_id, user.username, change)
    return bool(found)


def list_defaults() -> List[Dict[str, Any]]:
    """Settings › Table defaults: every default, who set it and when, and how many users keep their own."""
    ensure()
    with engine().connect() as c:
        own = dict(c.execute(select(PREFS.c.TABLE_ID, func.count()).where(PREFS.c.SCOPE == "USER")
                             .group_by(PREFS.c.TABLE_ID)).all())
        rows = c.execute(select(PREFS).where(PREFS.c.SCOPE == "DEFAULT").order_by(PREFS.c.UPDATED_AT.desc())).mappings().all()
    out = []
    for r in rows:
        p = _load_json(r["PREFS"])
        out.append({"table_id": r["TABLE_ID"], "label": r["LABEL"] or ("All tables" if r["TABLE_ID"] == ALL_TABLES else r["TABLE_ID"]),
                    "page": r["PAGE"], "what": summary(r["TABLE_ID"], p), "updated_by": r["UPDATED_BY"],
                    "updated_at": r["UPDATED_AT"], "users_own": int(own.get(r["TABLE_ID"], 0))})
    return out


WORDS = {"rows": "Rows", "text": "Text", "numbers": "Numbers", "width": "Width", "headers": "Headers",
         "longText": "Long text", "freeze": "Freeze", "zebra": "Zebra", "lines": "Lines", "height": "Height"}
VALUES = {"lcr": "L / Cr", "auto": "Auto k·L·Cr", "k": "k", "full": "full", "fit": "fit to screen",
          "content": "fit content", "wrap": "wrap", "line": "one line", "fill": "fill screen", "fixed": "fixed",
          "grid": "rows + columns"}


def summary(table_id: str, p: Dict[str, Any]) -> str:
    """The default in a few words ("Text L, Numbers Auto k·L·Cr" / "3 hidden, 2 moved to other groups")."""
    disp = p if table_id == ALL_TABLES else (p.get("display") or {})
    def word(v):   # True / False are yes-no choices; 1 is Freeze 1 (1 == True in a dict lookup)
        return ("on" if v else "off") if isinstance(v, bool) else VALUES.get(v, v) if isinstance(v, str) else v
    parts = [f"{WORDS.get(k, k)} {word(v)}" for k, v in disp.items() if k in WORDS and v is not None]
    if table_id != ALL_TABLES:
        if p.get("hidden"):
            parts.append(f"{len(p['hidden'])} hidden")
        if p.get("widths"):
            parts.append(f"{len(p['widths'])} widths")
        if p.get("bandMap"):
            parts.append(f"{len(p['bandMap'])} in other groups")
        if p.get("userBands"):
            parts.append(f"{len(p['userBands'])} new groups")
        if p.get("sort"):
            parts.append(f"sorted by {p['sort'].get('key')}")
    return ", ".join(parts) or "column order"
