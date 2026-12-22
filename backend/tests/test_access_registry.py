"""Access registry: it matches the sidebar, every permission the code checks is
declared on a page, and the startup sync creates / names / first-grants codes
the way Settings → Roles expects."""
import re
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.security import access_registry as reg

ROOT = Path(__file__).resolve().parents[2]
NAV = ROOT / "frontend" / "src" / "components" / "layout" / "navRegistry.js"
CODES = {r["code"] for r in reg.catalogue()}


# ── navRegistry.js → [(module, label, permission, superadmin_only)] ─────────
def _items(block):
    out = []
    for line in block.splitlines():
        m = re.search(r"label:\s*(['\"])(.*?)\1", line)
        if not m:
            continue
        perm = re.search(r"permission:\s*'(\w+)'", line)
        mod = re.search(r"module:\s*'(\w+)'", line)
        out.append(dict(label=m.group(2), view=perm.group(1) if perm else None,
                        module=mod.group(1) if mod else None, superadmin_only="superadminOnly: true" in line))
    return out


def _nav():
    js = NAV.read_text(encoding="utf-8")
    blocks = dict(re.findall(r"(?:export )?const (\w+) = \[(.*?)\n\]", js, re.S))
    pages = [(i["module"], i["label"], i["view"], False) for i in _items(blocks["navItems"])]
    for var, mod in re.findall(r"items:\s*(\w+),\s*permission:\s*'(\w+)'", blocks["SECTIONS"]):
        pages += [(mod, i["label"], i["view"], i["superadmin_only"]) for i in _items(blocks[var])]
    return js, pages


def test_registry_matches_the_sidebar_page_for_page():
    _, nav = _nav()
    menu = [(p.module, p.label, p.view, p.superadmin_only) for p in reg.PAGES if p.menu]
    assert menu == nav, ("Sidebar (navRegistry.js) and access_registry.PAGES differ — add / rename the "
                         "page in both, in the same order")


def test_modules_match_the_sidebar_father_menus():
    _, nav = _nav()
    seen = []
    for mod, *_ in nav:
        if mod not in seen:
            seen.append(mod)
    assert [c for c, _ in reg.MODULES] == seen


def _checked_codes():
    """Every permission code the backend or the frontend tests by name."""
    found = {}
    pats = [r"RequirePermissions\(\[([^\]]*)\]", r"_can\(\w+,\s*\"(\w+)\"\)"]
    for f in (ROOT / "backend" / "app").rglob("*.py"):
        s = f.read_text(encoding="utf-8", errors="ignore")
        for pat in pats:
            for m in re.finditer(pat, s):
                for code in re.findall(r"[\"'](\w+)[\"']", m.group(0).split("(", 1)[1]):
                    found.setdefault(code, f.name)
    for f in (ROOT / "frontend" / "src").rglob("*.js*"):
        s = f.read_text(encoding="utf-8", errors="ignore")
        for pat in (r"hasPermission\??\.?\(\s*'(\w+)'", r"permission=\"(\w+)\"", r"perms:\s*\[([^\]]*)\]"):
            for m in re.finditer(pat, s):
                for code in re.findall(r"(\w+)", m.group(1)) if "perms" in pat else [m.group(1)]:
                    found.setdefault(code, f.name)
    return found


def test_every_checked_permission_is_declared_on_a_page():
    missing = {c: f for c, f in _checked_codes().items() if c not in CODES}
    assert not missing, f"Checked in code but no page declares it in access_registry.PAGES: {missing}"


def test_require_access_calls_resolve():
    # RequireAccess(...) built from constants resolves when its module imports
    from app.api.v1.endpoints import auth, grid_hierarchy_report, roles, tables, users  # noqa: F401
    pats = (r"RequireAccess\(\s*\"(\w+)\"(?:,\s*\"(\w+)\")?",
            r"(?:require_access|has_access)\(\s*\w+,\s*\"(\w+)\"(?:,\s*\"(\w+)\")?")
    n = 0
    for f in (ROOT / "backend" / "app").rglob("*.py"):
        s = f.read_text(encoding="utf-8", errors="ignore")
        for pat in pats:
            for view, action in re.findall(pat, s):
                reg.code_for(view, action or "VIEW")     # raises when the page lacks it
                n += 1
    assert n >= 4


def test_page_ids_are_unique():
    ids = [p.id for p in reg.PAGES if p.id]
    dup = {i for i in ids if ids.count(i) > 1}
    assert not dup, f"Two pages share an id — give one a key=: {dup}"


def test_codes_are_unique_and_follows_exist():
    rows = reg.catalogue()
    assert len(rows) == len({r["code"] for r in rows})
    for r in rows:
        assert r["follow"] is None or r["follow"] in CODES, r
    for p in reg.PAGES:
        assert p.module in reg.MODULE_TITLES, p
        assert set(p.follow) <= set(p.actions), p
        assert set(p.codes) <= set(p.actions), p


def test_codes_for_grid_hierarchy():
    v = "PAGE_GRID_HIERARCHY_REPORT"
    assert reg.code_for(v) == v
    assert reg.code_for(v, "EDIT") == "ACT_GRID_HIER_EDIT"          # existing grants keep working
    assert reg.code_for(v, "CREATE") == f"{v}.CREATE"
    assert reg.code_for("ADMIN_USERS", "STATUS") == "ADMIN_USERS.STATUS"        # page key = id
    assert reg.code_for("ADMIN_USERS") == "ADMIN_USERS_READ"
    assert reg.code_for(v, "APPROVE") == f"{v}.APPROVE"               # approvals (approver mechanism)
    with pytest.raises(KeyError):
        reg.code_for("ADMIN_USERS", "APPROVE")
    with pytest.raises(KeyError):
        reg.code_for("NO_SUCH_PAGE")


def test_shared_view_code_is_named_after_every_page():
    names = {r["code"]: r["name"] for r in reg.catalogue()}
    assert names["GRID_VIEW"] == "Page: Listing & Alloc › Grid Builder / Merge Rules"
    assert names["ALLOC_READ"] == "Page: Reports › GAP Report"


def test_access_map():
    m = reg.access_map({"PAGE_GRID_HIERARCHY_REPORT", "ACT_GRID_HIER_EDIT", "GRID_VIEW"})
    assert m["PAGE_GRID_HIERARCHY_REPORT"] == ["VIEW", "EDIT"]
    assert m["GRID_BUILDER"][0] == "VIEW" and m["MERGE_RULES"][0] == "VIEW"   # one view code, two pages
    assert "ADMIN_USERS" not in m
    every = reg.access_map(set(), superadmin=True)
    assert every["PAGE_GRID_HIERARCHY_REPORT"] == ["VIEW", "CREATE", "EDIT", "DELETE", "UPLOAD", "APPROVE", "EXPORT"]
    assert every["ADMIN_USERS"] == ["VIEW", "CREATE", "EDIT", "DELETE", "STATUS", "FIELDS", "EXPORT"]


# ── User model: a switched-off role grants nothing ──────────────────────────
def test_inactive_role_grants_nothing():
    from app.models.rbac import Permission, Role, RolePermission, User, UserRole
    perm = Permission(permission_code="PAGE_LISTING", is_active=True)

    def role(code, active):
        r = Role(role_code=code, is_active=active)
        r.role_permissions = [RolePermission(permission=perm)]
        return r

    u = User(username="x")
    u.user_roles = [UserRole(role=role("ON", True), is_active=True),
                    UserRole(role=role("OFF", False), is_active=True)]
    assert u.role_codes == ["ON"]
    u.user_roles[0].role.is_active = False
    assert u.role_codes == [] and u.permissions == set()


# ── Startup sync on an in-memory DB ─────────────────────────────────────────
@pytest.fixture
def db():
    import app.models  # noqa: F401  (every mapper, for the relationships)
    from app.database.session import Base
    from app.models.rbac import Permission, Role, RolePermission, User, UserRole
    from app.models.rls import ColumnRestriction
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng, tables=[t.__table__ for t in
                                          (Role, Permission, RolePermission, User, UserRole, ColumnRestriction)])
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _held(db, role_code):
    from app.models.rbac import Permission, Role, RolePermission
    return {c for (c,) in db.query(Permission.permission_code).join(RolePermission,
            RolePermission.permission_id == Permission.id).join(Role, Role.id == RolePermission.role_id)
            .filter(Role.role_code == role_code).all()}


def test_startup_sync_creates_names_and_first_grants(db):
    from app.models.rbac import Permission, Role, RolePermission
    from app.services.auth_service import seed_permissions_if_needed
    old = {"MOD_REPORTS": "Module: Reports", "ACT_GRID_HIER_EDIT": "Edit Grid Hierarchy",
           "ADMIN_USERS_UPDATE": "Update Users", "MOD_TRAINING": "Module: Training Manual"}
    perms = {c: Permission(permission_code=c, permission_name=n, module="x", action="READ") for c, n in old.items()}
    roles = {c: Role(role_code=c, role_name=c, is_active=c != "OLD") for c in ("SUPER_ADMIN", "PLANNER", "OLD")}
    db.add_all(list(perms.values()) + list(roles.values()))
    db.flush()
    for code in ("MOD_REPORTS", "ACT_GRID_HIER_EDIT", "ADMIN_USERS_UPDATE"):
        db.add(RolePermission(role_id=roles["PLANNER"].id, permission_id=perms[code].id))
    db.commit()

    seed_permissions_if_needed(db)

    rows = {p.permission_code: p for p in db.query(Permission).all()}
    assert CODES <= set(rows)
    assert rows["MOD_TRAINING"].is_active and rows["MOD_TRAINING"].permission_name == "Module: Training Manual"
    assert rows["ADMIN_USERS_UPDATE"].permission_name == "Settings › Users: Edit details, roles, unlock"
    assert _held(db, "SUPER_ADMIN") == CODES - set(old)      # every code created this run
    p = _held(db, "PLANNER")
    gh = "PAGE_GRID_HIERARCHY_REPORT"
    assert {gh, f"{gh}.EXPORT", f"{gh}.CREATE", f"{gh}.DELETE", f"{gh}.UPLOAD",
            "ADMIN_USERS.STATUS", "ADMIN_USERS.FIELDS", "ADMIN_USERS.EXPORT", "MOD_SAP", "PAGE_SAP_PULLS"} <= p
    assert "ACT_BBA_APPROVE" not in p and "ADMIN_USERS_DELETE" not in p     # no follow: off
    # a follow chains through codes created in the same run (new MOD_SETTINGS → its pages → STATUS)
    assert {"MOD_SETTINGS", "ADMIN_ROLES_MANAGE", "ADMIN_ROLES.STATUS"} <= p
    assert _held(db, "OLD") == set()

    # idempotent, and an admin's untick is never re-granted
    n = db.query(RolePermission).count()
    db.query(RolePermission).filter(RolePermission.role_id == roles["PLANNER"].id,
                                    RolePermission.permission_id == rows[f"{gh}.UPLOAD"].id).delete()
    db.commit()
    seed_permissions_if_needed(db)
    assert db.query(RolePermission).count() == n - 1
    assert f"{gh}.UPLOAD" not in _held(db, "PLANNER")


# ── every write API names the action it needs ───────────────────────────────
GATES = ("RequireAccess(", "RequirePermissions(", "RequireRoles(", "require_access(", "has_access(", "SUPER_ADMIN")
WRITES = {"post", "put", "patch", "delete"}
NL = "\n"


def _ungated_writes():
    """file:line METHOD path — write routes with no access check and no `# access:` note."""
    import ast
    out = []
    for f in sorted((ROOT / "backend" / "app" / "api" / "v1" / "endpoints").glob("*.py")):
        src = f.read_text(encoding="utf-8")
        lines = src.splitlines()
        tree = ast.parse(src)

        def seg(n):
            return ast.get_source_segment(src, n) or ""

        def is_route(n):
            return any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                       and d.func.attr in WRITES | {"get"} for d in n.decorator_list)

        # module-level gates: X = RequireAccess(...), or a helper function that checks
        gate_names = set()
        for n in tree.body:
            if isinstance(n, ast.Assign) and any(t in seg(n.value) for t in GATES):
                gate_names |= {t.id for t in n.targets if isinstance(t, ast.Name)}
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not is_route(n) \
                    and any(t in seg(n) for t in GATES):
                gate_names.add(n.name)
        for n in ast.walk(tree):
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for d in n.decorator_list:
                if not (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in WRITES):
                    continue
                first = min(x.lineno for x in n.decorator_list)
                head = NL.join(lines[max(first - 2, 0):n.lineno])      # line above, decorators, def
                used = {x.id for x in ast.walk(n) if isinstance(x, ast.Name)} | \
                       {x.attr for x in ast.walk(n) if isinstance(x, ast.Attribute)}
                dec = NL.join(seg(x) for x in n.decorator_list)
                ok = ("# access:" in head or any(t in seg(n) or t in dec for t in GATES)
                      or used & gate_names
                      or any(isinstance(x, ast.Name) and x.id in gate_names for x in ast.walk(d)))
                if not ok:
                    path = seg(d.args[0]) if d.args else ""
                    out.append(f"{f.name}:{n.lineno} {d.func.attr.upper()} {path} {n.name}")
    return out


def test_every_write_api_declares_its_access():
    """POST / PUT / PATCH / DELETE routes check an action (RequireAccess / require_access /
    RequirePermissions / RequireRoles) or say why not with a `# access: <read|open> — why`
    comment right above the decorator."""
    missing = _ungated_writes()
    assert not missing, f"{len(missing)} write API(s) with no access check:{NL}" + NL.join(missing)


# ── every can(page, action) in the frontend names a declared page action ────
def _frontend_can_calls():
    """[(file, page_id, action)] for can(...) / act(...) calls whose page id is a literal
    or a const string in the frontend; ids passed in variables are skipped."""
    files = list((ROOT / "frontend" / "src").rglob("*.js*"))
    texts = {f: f.read_text(encoding="utf-8", errors="ignore") for f in files}
    const_re = r"\b(?:export\s+)?const\s+([A-Z][A-Z0-9_]*)\s*=\s*'([A-Z][A-Z0-9_.]*)'"
    exported = {}                                    # consts other files may import
    for s in texts.values():
        for name, val in re.findall(const_re, s):
            exported.setdefault(name, val)
    out = []
    for f, s in texts.items():
        local = dict(re.findall(const_re, s))         # a file's own const wins over a same-named one elsewhere
        for arg, action in re.findall(r"\b(?:can|act)\(\s*('[A-Z0-9_.]+'|[A-Z][A-Z0-9_]*)\s*,\s*'([A-Z_]+)'\s*\)", s):
            pid = arg.strip("'") if arg.startswith("'") else local.get(arg, exported.get(arg))
            if pid:
                out.append((f.name, pid, action))
    return out


def test_frontend_can_calls_name_declared_actions():
    calls = _frontend_can_calls()
    assert len(calls) > 100                              # the scan still finds them
    bad = sorted({c for c in calls if reg.page_for(c[1]) is None or reg.page_for(c[1]).code(c[2]) is None})
    assert not bad, f"can(page, action) with no such page / action in app/security/access_pages: {bad}"


# ── every download names the action it needs ────────────────────────────────
FILE_MARKS = ("StreamingResponse", "FileResponse", "text/csv", "spreadsheetml", "application/octet-stream",
              "Content-Disposition", "attachment")


def _ungated_downloads():
    """file:line GET path — GET routes that send a file, with no access check and no `# access:` note."""
    import ast
    out = []
    for f in sorted((ROOT / "backend" / "app" / "api" / "v1" / "endpoints").glob("*.py")):
        src = f.read_text(encoding="utf-8")
        lines = src.splitlines()
        tree = ast.parse(src)

        def seg(n):
            return ast.get_source_segment(src, n) or ""

        gate_names = {t.id for n in tree.body if isinstance(n, ast.Assign) and any(g in seg(n.value) for g in GATES)
                      for t in n.targets if isinstance(t, ast.Name)}
        for n in ast.walk(tree):
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for d in n.decorator_list:
                if not (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr == "get"):
                    continue
                body = seg(n)
                if not any(m in body for m in FILE_MARKS):
                    continue
                first = min(x.lineno for x in n.decorator_list)
                head = NL.join(lines[max(first - 2, 0):n.lineno])
                used = {x.id for x in ast.walk(n) if isinstance(x, ast.Name)}
                if not ("# access:" in head or any(g in body for g in GATES) or used & gate_names):
                    out.append(f"{f.name}:{n.lineno} GET {seg(d.args[0]) if d.args else ''} {n.name}")
    return out


def test_every_download_declares_its_access():
    """A GET that sends a file (Excel / CSV / template) checks the page's EXPORT (or another action),
    or says why not with `# access: open — why` (e.g. a blank upload template) above the decorator."""
    missing = _ungated_downloads()
    assert not missing, f"{len(missing)} download(s) with no access check:{NL}" + NL.join(missing)


# ── every export / download button in the frontend follows a permission ─────
EXPORT_CALLS = re.compile(r"(?<!function )\b(exportCsv|saveBlob|saveAs|downloadBlob|downloadCsv)\(|XLSX\.writeFile\(|"
                          r"URL\.createObjectURL\(|csvName=")


def _ungated_client_exports():
    """Frontend files that build or save a file (CSV / Excel / blob download) but never ask
    can(page, 'EXPORT') (or another action) and carry no `access: export-open — why` note."""
    out = []
    for f in sorted((ROOT / "frontend" / "src").rglob("*.js*")):
        s = f.read_text(encoding="utf-8", errors="ignore")
        if not EXPORT_CALLS.search(s):
            continue
        if ("'EXPORT'" in s and re.search(r"\bcan\b|\bact\(", s)) or "access: export-open" in s:
            continue
        out.append(str(f.relative_to(ROOT / "frontend" / "src")).replace("\\", "/"))
    return out


def test_every_client_export_follows_a_permission():
    missing = _ungated_client_exports()
    assert not missing, (f"{len(missing)} frontend file(s) export / download with no can(page, 'EXPORT') "
                         f"check:{NL}" + NL.join(missing))


if __name__ == "__main__":
    # python tests/test_access_registry.py [--downloads | --exports] [filters…] — the to-do list
    import sys
    args = sys.argv[1:]
    kind = "writes"
    if args and args[0] in ("--downloads", "--exports"):
        kind, args = args[0][2:], args[1:]
    rows = {"writes": _ungated_writes, "downloads": _ungated_downloads, "exports": _ungated_client_exports}[kind]()
    rows = [r for r in rows if not args or any(a in r for a in args)]
    print(NL.join(rows) or "none")
    print(len(rows), {"writes": "write API(s) without an access check",
                      "downloads": "download(s) without an access check",
                      "exports": "frontend file(s) exporting without can(page, 'EXPORT')"}[kind])
