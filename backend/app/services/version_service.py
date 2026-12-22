"""
Versions and features (2026-12-16): PROD records its own version at the first start after a code pull.

  check_at_start()   called once by main.py when the server starts. Only on the server whose .env says
                     VERSION_MASTER=true (Settings › Server, default off): the developer PCs use the same database and
                     would make versions of their own. Runs beside the start and never stops it.
  record()           compares the code with the versions on record:
                       same commit as running before     → nothing
                       a commit that came earlier       → "Back to version x" in the log, no new version
                       anything else                    → the next version (5.1, 5.2 …) with every note not seen before
  versions(), detail(), running()   what the pages show; they never create a table

Tables (Rep_Data): ARS_APP_VERSION, ARS_APP_VERSION_FEATURE, ARS_APP_VERSION_LOG. Feature texts come from
backend/release_notes/*.json (core/release_code.py); a super admin may correct them on the page, the files are read once.
Rules: frontend/public/docs/manual/start.md › Versions.
"""
import json
import threading
import time
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import bindparam, text

from app.core import release_code as code
from app.core import server_env
from app.core.ist_time import now_ist
from app.database.session import check_db_connection, get_data_engine

SWITCH_KEY = "VERSION_MASTER"
MAJOR = 5                   # ARS v5; a new major number starts at .1 again
VERSION = "ARS_APP_VERSION"
FEATURE = "ARS_APP_VERSION_FEATURE"
LOG = "ARS_APP_VERSION_LOG"
LOCK = "ars_app_version"
TRIES, WAIT_SECONDS = 5, 60     # the database may still be starting when the server does

# the daily work cannot run without these
CORE_TABLES = ("ET_MSA_STK", "ET_STORE_STOCK", "ARS_MSA_TOTAL", "ARS_MSA_GEN_ART", "ARS_MSA_VAR_ART", "ARS_GRID_HIERARCHY",
               "ARS_GRID_MJ", "Master_CONT_SZ", "ARS_LISTING", "ARS_LISTING_WORKING", "ARS_ALLOC_WORKING",
               "ARS_LISTING_SESSIONS", "ARS_PEND_ALC", "ARS_BDC_HISTORY")

DDL = f"""
IF OBJECT_ID('dbo.{VERSION}') IS NULL
CREATE TABLE dbo.{VERSION} (
    VERSION_ID  INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_{VERSION} PRIMARY KEY,
    MAJOR       INT            NOT NULL,
    MINOR       INT            NOT NULL,
    COMMIT_ID   VARCHAR(40)    NOT NULL,
    COMMIT_AT   DATETIME2(0)   NULL,
    BRANCH      NVARCHAR(200)  NULL,
    SERVER      NVARCHAR(100)  NULL,
    CREATED_AT  DATETIME2(0)   NOT NULL CONSTRAINT DF_{VERSION}_AT DEFAULT SYSDATETIME(),
    CHECKS      NVARCHAR(MAX)  NULL,
    CONSTRAINT UQ_{VERSION}_NO UNIQUE (MAJOR, MINOR),
    CONSTRAINT UQ_{VERSION}_COMMIT UNIQUE (COMMIT_ID)
);
IF OBJECT_ID('dbo.{FEATURE}') IS NULL
CREATE TABLE dbo.{FEATURE} (
    FEATURE_ID  INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_{FEATURE} PRIMARY KEY,
    VERSION_ID  INT            NOT NULL,
    NOTE_ID     VARCHAR(80)    NULL,
    NOTE_DATE   DATE           NULL,
    TYPE        VARCHAR(10)    NOT NULL,
    MODULE      NVARCHAR(80)   NOT NULL,
    TITLE       NVARCHAR(300)  NOT NULL,
    WHAT        NVARCHAR(2000) NULL,
    EXAMPLE     NVARCHAR(2000) NULL,
    WHERE_TO    NVARCHAR(500)  NULL,
    STATUS_NOTE NVARCHAR(500)  NULL,
    AFTER_NOTE  NVARCHAR(1000) NULL,
    HIDDEN      BIT            NOT NULL CONSTRAINT DF_{FEATURE}_HIDDEN DEFAULT 0,
    CHANGED_BY  NVARCHAR(100)  NULL,
    CHANGED_AT  DATETIME2(0)   NULL,
    INDEX IX_{FEATURE}_VERSION (VERSION_ID, MODULE)
);
IF OBJECT_ID('dbo.{LOG}') IS NULL
CREATE TABLE dbo.{LOG} (
    LOG_ID      INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_{LOG} PRIMARY KEY,
    AT          DATETIME2(0)   NOT NULL CONSTRAINT DF_{LOG}_AT DEFAULT SYSDATETIME(),
    KIND        VARCHAR(10)    NOT NULL,
    VERSION_ID  INT            NULL,
    COMMIT_ID   VARCHAR(40)    NOT NULL,
    SERVER      NVARCHAR(100)  NULL
);
"""

_has_tables = False
_run_lock = threading.Lock()
_running: Dict[str, Any] = {"at": 0.0, "value": None}
RUNNING_SECONDS = 60


# ── the switch (this server's .env) ──────────────────────────────────────────
def is_master() -> bool:
    return server_env.read_bool(SWITCH_KEY, False)


def has_tables() -> bool:
    global _has_tables
    if not _has_tables:
        with get_data_engine().connect() as c:
            _has_tables = all(c.execute(text("SELECT OBJECT_ID(:t)"), {"t": f"dbo.{t}"}).scalar() is not None
                              for t in (VERSION, FEATURE, LOG))
    return _has_tables


def number(row: Any) -> str:
    return f"{row['MAJOR']}.{row['MINOR']}"


# ── at the start of the server ───────────────────────────────────────────────
def check_at_start() -> Optional[threading.Thread]:
    """Beside the start, so a slow database or git never holds the server back."""
    if not is_master():
        logger.info(f"[version] not recorded here: {SWITCH_KEY} is off on {server_env.host_name()} (Settings > Server)")
        return None
    t = threading.Thread(target=_try_record, name="version-check", daemon=True)
    t.start()
    return t


def _try_record() -> None:
    for n in range(1, TRIES + 1):
        try:
            record()
            return
        except Exception as e:
            logger.warning(f"[version] try {n} of {TRIES}: {e}")
            if n < TRIES:
                time.sleep(WAIT_SECONDS)
    logger.error("[version] the version could not be recorded; it is tried again at the next start")


def record() -> Dict[str, Any]:
    """{kind: SAME | NEW | BACK | FORWARD, version}. One at a time, on this server and across servers."""
    global _has_tables
    with _run_lock:
        notes, covers, problems = code.load_notes()
        now = code.state(notes=notes)
        with get_data_engine().begin() as c:
            got = c.execute(text("DECLARE @r INT; EXEC @r = sp_getapplock @Resource = :r, @LockMode = 'Exclusive', "
                                 "@LockOwner = 'Transaction', @LockTimeout = 30000; SELECT @r"), {"r": LOCK}).scalar()
            if got is None or got < 0:
                raise RuntimeError("another server is recording a version right now")
            c.execute(text(DDL))
            out = _decide(c, now, notes, covers, problems)
        _has_tables = True
        _running["at"] = 0.0
    return out


def _decide(c, now: Dict[str, Any], notes, covers, problems) -> Dict[str, Any]:
    vs = [dict(r) for r in c.execute(text(
        f"SELECT VERSION_ID, MAJOR, MINOR, COMMIT_ID FROM dbo.{VERSION} ORDER BY VERSION_ID DESC")).mappings()]
    last = c.execute(text(f"SELECT TOP 1 VERSION_ID, COMMIT_ID FROM dbo.{LOG} ORDER BY LOG_ID DESC")).mappings().first()
    by_id = {v["VERSION_ID"]: v for v in vs}
    name = lambda v: number(v) if v else None       # noqa: E731
    if last and last["COMMIT_ID"] == now["commit"]:
        return {"kind": "SAME", "version": name(by_id.get(last["VERSION_ID"]))}

    # the newest version whose code is part of the code here
    mine = next((v for v in vs if v["COMMIT_ID"] == now["commit"] or
                 (now["git"] and code.is_ancestor(v["COMMIT_ID"], now["commit"]))), None)
    older = bool(vs) and any(v["COMMIT_ID"] == now["commit"] or (now["git"] and code.is_ancestor(now["commit"], v["COMMIT_ID"]))
                             for v in vs)
    if older:
        was = last["VERSION_ID"] if last else None
        kind = "FORWARD" if mine and was is not None and mine["VERSION_ID"] > was else "BACK"
        _log(c, kind, mine["VERSION_ID"] if mine else None, now["commit"])
        logger.warning(f"[version] older code is running: {'version ' + number(mine) if mine else 'from before version ' + number(vs[-1])}")
        return {"kind": kind, "version": name(mine)}

    known = set(c.execute(text(f"SELECT NOTE_ID FROM dbo.{FEATURE} WHERE NOTE_ID IS NOT NULL")).scalars())
    fresh = [n for n in notes if n["id"] not in known]
    base = mine or (vs[0] if vs else None)
    missing = code.merges(base["COMMIT_ID"] if base else None, now["commit"], covers) if now["git"] else []
    checks = _checks(c, now, notes, missing, problems)
    top = max((v["MINOR"] for v in vs if v["MAJOR"] == MAJOR), default=0)
    vid = int(c.execute(text(f"""
        INSERT INTO dbo.{VERSION} (MAJOR, MINOR, COMMIT_ID, COMMIT_AT, BRANCH, SERVER, CHECKS)
        OUTPUT INSERTED.VERSION_ID VALUES (:ma, :mi, :c, :ca, :b, :s, :k)"""),
        {"ma": MAJOR, "mi": top + 1, "c": now["commit"], "ca": now["commit_at"], "b": now["branch"][:200],
         "s": server_env.host_name()[:100], "k": json.dumps(checks, ensure_ascii=False)}).scalar())
    for n in fresh:
        _insert_feature(c, vid, n)
    _log(c, "NEW", vid, now["commit"])
    warn = [k["label"] for k in checks if k["state"] != "ok"]
    logger.info(f"[version] {MAJOR}.{top + 1} recorded: {len(fresh)} feature(s)" + (f"; look at: {', '.join(warn)}" if warn else ""))
    return {"kind": "NEW", "version": f"{MAJOR}.{top + 1}", "features": len(fresh), "warnings": warn}


def _log(c, kind: str, version_id: Optional[int], commit: str) -> None:
    c.execute(text(f"INSERT INTO dbo.{LOG} (KIND, VERSION_ID, COMMIT_ID, SERVER) VALUES (:k, :v, :c, :s)"),
              {"k": kind, "v": version_id, "c": commit, "s": server_env.host_name()[:100]})


def _cut(v: Any, n: int) -> Optional[str]:
    s = str(v or "").strip()
    return s[:n] or None


def _insert_feature(c, version_id: int, n: Dict[str, Any], user: Optional[str] = None) -> int:
    return int(c.execute(text(f"""
        INSERT INTO dbo.{FEATURE} (VERSION_ID, NOTE_ID, NOTE_DATE, TYPE, MODULE, TITLE, WHAT, EXAMPLE, WHERE_TO, STATUS_NOTE,
                                   AFTER_NOTE, CHANGED_BY, CHANGED_AT)
        OUTPUT INSERTED.FEATURE_ID
        VALUES (:v, :id, :d, :t, :m, :ti, :w, :e, :wh, :st, :a, :u, CASE WHEN :u2 IS NULL THEN NULL ELSE SYSDATETIME() END)"""),
        {"v": version_id, "id": n.get("id"), "d": n.get("date"), "t": n["type"], "m": _cut(n["module"], 80),
         "ti": _cut(n["title"], 300), "w": _cut(n.get("what"), 2000), "e": _cut(n.get("example"), 2000),
         "wh": _cut(n.get("where"), 500), "st": _cut(n.get("status"), 500), "a": _cut(n.get("after"), 1000),
         "u": user, "u2": user}).scalar())


# ── the checks of a new version ──────────────────────────────────────────────
def _checks(c, now, notes, missing, problems) -> List[Dict[str, Any]]:
    """[{key, label, state: ok | warn, text, items}] — shown to super admins next to the version."""
    out = []

    def add(key, label, items, good, bad):
        out.append({"key": key, "label": label, "state": "warn" if items else "ok", "text": bad if items else good,
                    "items": items[:200]})

    add("database", "Database", [] if check_db_connection() else ["The users database did not answer"],
        "Both databases answer.", "A database did not answer.")
    need = sorted(set(CORE_TABLES) | {t for n in notes for t in n.get("tables", [])}, key=str.lower)
    have = {str(x).lower() for x in c.execute(text(
        "SELECT name FROM sys.objects WHERE type IN ('U','V','SN') AND name IN :n").bindparams(
        bindparam("n", expanding=True)), {"n": need}).scalars()}
    add("tables", "Tables", [t for t in need if t.lower() not in have], f"All {len(need)} needed tables are there.",
        "Some needed tables are missing.")
    add("notes", "Feature notes",
        [f"{m['title']} ({' · '.join(x for x in (m['branch'], m['commit']) if x)})" for m in missing] + problems,
        "Every change has a note.", f"{len(missing)} change(s) have no note." if missing else "A note file has a mistake.")
    add("files", "Files changed by hand", now["changed_files"],
        "No file was changed by hand." if now["git"] else "Not checked: this folder has no git.",
        f"{len(now['changed_files'])} file(s) on this server are not as in git.")
    return out


# ── what the pages show ──────────────────────────────────────────────────────
def running(fresh: bool = False) -> Optional[Dict[str, Any]]:
    """The version PROD runs: {id, version, at, kind, features}. None = none recorded yet or the database is busy.
    Kept for a minute: every sign-in asks it."""
    if not fresh and time.monotonic() - _running["at"] < RUNNING_SECONDS and _running["at"]:
        return _running["value"]
    value = None
    try:
        if has_tables():
            with get_data_engine().connect() as c:
                r = c.execute(text(f"""
                    SELECT TOP 1 L.KIND, L.AT, V.VERSION_ID, V.MAJOR, V.MINOR,
                           (SELECT COUNT(*) FROM dbo.{FEATURE} F WHERE F.VERSION_ID = V.VERSION_ID AND F.HIDDEN = 0) AS N
                    FROM dbo.{LOG} L LEFT JOIN dbo.{VERSION} V ON V.VERSION_ID = L.VERSION_ID ORDER BY L.LOG_ID DESC""")).mappings().first()
            if r:
                value = {"id": r["VERSION_ID"], "version": number(r) if r["VERSION_ID"] else None, "at": r["AT"],
                         "kind": r["KIND"], "features": r["N"] or 0}
    except Exception as e:
        logger.warning(f"[version] the running version could not be read: {e}")
        value = _running["value"]
    _running.update(at=time.monotonic(), value=value)
    return value


def versions() -> Dict[str, Any]:
    """Every version, newest first, with its counts, and the going-back entries of the log."""
    if not has_tables():
        return {"versions": [], "log": [], "running": None}
    with get_data_engine().connect() as c:
        vs = [dict(r) for r in c.execute(text(f"SELECT VERSION_ID, MAJOR, MINOR, COMMIT_ID, COMMIT_AT, BRANCH, SERVER, CREATED_AT "
                                              f"FROM dbo.{VERSION} ORDER BY VERSION_ID DESC")).mappings()]
        n = c.execute(text(f"SELECT VERSION_ID, TYPE, COUNT(*) AS N FROM dbo.{FEATURE} WHERE HIDDEN = 0 "
                           f"GROUP BY VERSION_ID, TYPE")).mappings().all()
        log = c.execute(text(f"SELECT TOP 50 KIND, AT, VERSION_ID, COMMIT_ID, SERVER FROM dbo.{LOG} "
                             f"WHERE KIND <> 'NEW' ORDER BY LOG_ID DESC")).mappings().all()
    names = {v["VERSION_ID"]: number(v) for v in vs}
    return {
        "versions": [{"id": v["VERSION_ID"], "version": number(v), "at": v["CREATED_AT"], "commit": v["COMMIT_ID"][:7],
                      "commit_at": v["COMMIT_AT"], "branch": v["BRANCH"], "server": v["SERVER"],
                      "counts": {x["TYPE"]: x["N"] for x in n if x["VERSION_ID"] == v["VERSION_ID"]}} for v in vs],
        "log": [{"kind": r["KIND"], "at": r["AT"], "version": names.get(r["VERSION_ID"]), "commit": r["COMMIT_ID"][:7],
                 "server": r["SERVER"]} for r in log],
        "running": running(fresh=True)}


def detail(version_id: int, admin: bool) -> Optional[Dict[str, Any]]:
    """One version's features; its checks and what is still to be done after the deploy for super admins only."""
    if not has_tables():
        return None
    with get_data_engine().connect() as c:
        v = c.execute(text(f"SELECT VERSION_ID, MAJOR, MINOR, CREATED_AT, CHECKS FROM dbo.{VERSION} WHERE VERSION_ID = :v"),
                      {"v": version_id}).mappings().first()
        if not v:
            return None
        rows = c.execute(text(f"""
            SELECT FEATURE_ID, NOTE_DATE, TYPE, MODULE, TITLE, WHAT, EXAMPLE, WHERE_TO, STATUS_NOTE, AFTER_NOTE, CHANGED_BY
            FROM dbo.{FEATURE} WHERE VERSION_ID = :v AND HIDDEN = 0
            ORDER BY MODULE, CASE TYPE WHEN 'New' THEN 0 WHEN 'Better' THEN 1 ELSE 2 END, NOTE_DATE DESC, FEATURE_ID"""),
            {"v": version_id}).mappings().all()
    items = [{"id": r["FEATURE_ID"], "date": r["NOTE_DATE"], "type": r["TYPE"], "module": r["MODULE"], "title": r["TITLE"],
              "what": r["WHAT"], "example": r["EXAMPLE"], "where": r["WHERE_TO"], "status": r["STATUS_NOTE"],
              **({"after": r["AFTER_NOTE"], "changed_by": r["CHANGED_BY"]} if admin else {})} for r in rows]
    return {"id": v["VERSION_ID"], "version": number(v), "at": v["CREATED_AT"], "features": items,
            "checks": json.loads(v["CHECKS"] or "[]") if admin else None}


def waiting() -> List[Dict[str, Any]]:
    """Notes in the code here that PROD has not recorded yet: the next version, seen from a test copy."""
    notes, _, _ = code.load_notes()
    known = set()
    if has_tables():
        with get_data_engine().connect() as c:
            known = set(c.execute(text(f"SELECT NOTE_ID FROM dbo.{FEATURE} WHERE NOTE_ID IS NOT NULL")).scalars())
    return [{"id": n["id"], "date": n["date"], **{k: n.get(k) for k in ("type", "module", "title", "what", "example", "where", "status", "after")}}
            for n in notes if n["id"] not in known]


# ── corrections by a super admin ─────────────────────────────────────────────
def _clean(d: Dict[str, Any]) -> Dict[str, Any]:
    if d.get("type") not in code.TYPES:
        raise ValueError(f"Type must be one of {', '.join(code.TYPES)}")
    for k, label in (("module", "Module"), ("title", "Title"), ("what", "What changed")):
        if not str(d.get(k) or "").strip():
            raise ValueError(f"{label} is required")
    return d


def add_feature(version_id: int, d: Dict[str, Any], user: str) -> int:
    d = _clean(d)
    with get_data_engine().begin() as c:
        if not c.execute(text(f"SELECT 1 FROM dbo.{VERSION} WHERE VERSION_ID = :v"), {"v": version_id}).scalar():
            raise LookupError("This version does not exist")
        return _insert_feature(c, version_id, {**d, "id": None, "date": now_ist().date()}, user[:100])


def update_feature(feature_id: int, d: Dict[str, Any], user: str) -> None:
    d = _clean(d)
    with get_data_engine().begin() as c:
        n = c.execute(text(f"""
            UPDATE dbo.{FEATURE} SET TYPE = :t, MODULE = :m, TITLE = :ti, WHAT = :w, EXAMPLE = :e, WHERE_TO = :wh,
                   STATUS_NOTE = :st, AFTER_NOTE = :a, CHANGED_BY = :u, CHANGED_AT = SYSDATETIME()
            WHERE FEATURE_ID = :id AND HIDDEN = 0"""),
            {"id": feature_id, "t": d["type"], "m": _cut(d["module"], 80), "ti": _cut(d["title"], 300), "w": _cut(d["what"], 2000),
             "e": _cut(d.get("example"), 2000), "wh": _cut(d.get("where"), 500), "st": _cut(d.get("status"), 500),
             "a": _cut(d.get("after"), 1000), "u": user[:100]}).rowcount
    if not n:
        raise LookupError("This feature does not exist any more")


def hide_feature(feature_id: int, user: str) -> None:
    """Off the page. The row stays, so its note file does not bring it back with the next version."""
    with get_data_engine().begin() as c:
        n = c.execute(text(f"UPDATE dbo.{FEATURE} SET HIDDEN = 1, CHANGED_BY = :u, CHANGED_AT = SYSDATETIME() "
                           f"WHERE FEATURE_ID = :id AND HIDDEN = 0"), {"id": feature_id, "u": user[:100]}).rowcount
    if not n:
        raise LookupError("This feature does not exist any more")
