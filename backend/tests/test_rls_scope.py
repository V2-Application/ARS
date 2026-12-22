"""Row-level data scope: store / product hierarchy rules resolve to the stores and
MAJ_CATs a user may see, and give the right SQL / row filters."""
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.services import rls_scope as rs

STORES = [
    {"ST_CD": "S1", "ST_NM": "One", "ZONE": "EAST", "REG": "R1", "AREA": "A1", "STATE": "BIHAR", "RDC": "DW01", "HUB": "H1"},
    {"ST_CD": "S2", "ST_NM": "Two", "ZONE": "EAST", "REG": "R2", "AREA": "A2", "STATE": "WB", "RDC": "DW01", "HUB": "H2"},
    {"ST_CD": "S3", "ST_NM": "Three", "ZONE": "NORTH", "REG": "R4", "AREA": "E12", "STATE": "JHARKHAND", "RDC": "DH24", "HUB": "H2"},
    {"ST_CD": "S4", "ST_NM": "Four", "ZONE": "NORTH", "REG": "R4", "AREA": "E12", "STATE": "JHARKHAND", "RDC": "DH24", "HUB": "H3"},
]
PRODUCTS = [
    {"SEG": "APP", "DIV": "MENS", "SUB_DIV": "M-TOP", "MAJ_CAT": "M_TEES"},
    {"SEG": "APP", "DIV": "MENS", "SUB_DIV": "M-BTM", "MAJ_CAT": "M_JEANS"},
    {"SEG": "APP", "DIV": "KIDS", "SUB_DIV": "K-TOP", "MAJ_CAT": "K_TEES"},
    {"SEG": "GM", "DIV": "HF", "SUB_DIV": "BTH", "MAJ_CAT": "HF_TOWEL"},
]


@pytest.fixture(autouse=True)
def masters():
    rs.set_master_rows("STORE", STORES)
    rs.set_master_rows("PRODUCT", PRODUCTS)
    rs.clear_cache()
    yield


def rule(dim, level, value):
    return {"dimension": dim, "level": level, "value": value}


def test_rules_of_one_dimension_add_up():
    got = rs._resolve("STORE", [rule("STORE", "ZONE", "east"), rule("STORE", "HUB", "H3")], STORES)
    assert got == {"S1", "S2", "S4"}                      # zone EAST + hub H3, case-insensitive
    assert rs._resolve("PRODUCT", [rule("PRODUCT", "DIV", "MENS")], PRODUCTS) == {"M_TEES", "M_JEANS"}
    assert rs._resolve("PRODUCT", [rule("PRODUCT", "SEG", "GM"), rule("PRODUCT", "MAJ_CAT", "K_TEES")],
                       PRODUCTS) == {"HF_TOWEL", "K_TEES"}


def test_scope_sql_and_filters():
    s = rs.Scope(stores=frozenset({"S1", "S2"}), majcats=None)
    assert s.sql(store_col="ST_CD", product_col="MAJ_CAT") == " AND ST_CD IN ('S1', 'S2')"
    assert s.table_sql(["st_cd", "MAJ_CAT", "QTY"]) == " AND [st_cd] IN ('S1', 'S2')"
    assert s.limits(["ST_CD"]) and not s.limits(["MAJ_CAT", "QTY"])
    assert rs.Scope(stores=frozenset()).sql(store_col="ST_CD") == " AND 1 = 0"
    assert rs.UNLIMITED.sql(store_col="ST_CD", product_col="MAJ_CAT") == ""
    rows = [{"ST_CD": "S1", "MAJ_CAT": "X"}, {"ST_CD": " s3 ", "MAJ_CAT": "X"}]
    assert s.filter_rows(rows) == rows[:1]
    df = pd.DataFrame(rows)
    assert list(s.filter_df(df)["ST_CD"]) == ["S1"]
    both = rs.Scope(stores=frozenset({"S1", "S3"}), majcats=frozenset({"Y"}))
    assert both.filter_rows(rows) == []                    # dimensions AND-ed
    assert rs.Scope(stores=frozenset({"O'BRIEN"})).sql(store_col="c") == " AND c IN ('O''BRIEN')"


@pytest.fixture
def db():
    import app.models  # noqa: F401
    from app.database.session import Base
    from app.models.audit import AuditLog
    from app.models.rbac import Permission, Role, RolePermission, User, UserRole
    from app.models.rls import (ColumnRestriction, ScopeRule, UserCategoryAccess, UserRegionAccess,
                                UserStoreAccess)
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng, tables=[t.__table__ for t in (
        Role, Permission, RolePermission, User, UserRole, ColumnRestriction, ScopeRule,
        UserStoreAccess, UserRegionAccess, UserCategoryAccess, AuditLog)])
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _user(db, name, *role_codes, active_roles=True):
    from app.models.rbac import Role, User, UserRole
    u = User(username=name, mobile_no=name, password_hash="x", full_name=name)
    db.add(u)
    db.flush()
    for code in role_codes:
        r = db.query(Role).filter(Role.role_code == code).first()
        if not r:
            r = Role(role_code=code, role_name=code, is_active=active_roles)
            db.add(r)
            db.flush()
        db.add(UserRole(user_id=u.id, role_id=r.id, is_active=True))
    db.commit()
    db.refresh(u)
    return u


def test_scope_for_users_roles_and_older_grants(db):
    from app.models.rbac import Role
    from app.models.rls import ScopeRule, UserCategoryAccess, UserStoreAccess
    planner = _user(db, "p1", "PLANNER")
    role = db.query(Role).filter(Role.role_code == "PLANNER").one()
    db.add_all([
        ScopeRule(subject_type="ROLE", subject_id=role.id, dimension="STORE", level="ZONE", value="NORTH"),
        ScopeRule(subject_type="USER", subject_id=planner.id, dimension="PRODUCT", level="DIV", value="MENS"),
        ScopeRule(subject_type="USER", subject_id=planner.id, dimension="PRODUCT", level="SEG", value="GM",
                  is_active=False),
        UserStoreAccess(user_id=planner.id, store_code="S1"),                      # older grant
        UserCategoryAccess(user_id=planner.id, division="KIDS", major_category="K_TEES"),
    ])
    db.commit()
    s = rs.scope_for(db, planner)
    assert s.stores == {"S1", "S3", "S4"}                 # role zone NORTH + own older store S1
    assert s.majcats == {"M_TEES", "M_JEANS", "K_TEES"}    # DIV MENS + older MAJ_CAT; inactive SEG GM ignored
    assert {r[3] for r in s.rules} == {"user", "role PLANNER"}

    assert rs.scope_for(db, _user(db, "a1", "ADMIN")).unlimited
    assert rs.scope_for(db, _user(db, "v1", "VIEWER")).unlimited          # no rules = no limit


def test_admin_rules_are_kept_but_flagged_not_applied(db):
    from app.api.v1.endpoints import rls as ep
    from app.models.rbac import Role
    admin = _user(db, "ajay", "ADMIN")
    planner = _user(db, "p2", "PLANNER")
    admin_role = db.query(Role).filter(Role.role_code == "ADMIN").one()
    assert rs.never_limited(admin) and not rs.never_limited(planner)

    body = ep.ScopeRuleCreate(subject_type="USER", subject_id=admin.id, dimension="PRODUCT", level="DIV",
                              values=["MENS"])
    res = ep.add_scope_rules(body, db=db, current_user=planner)
    assert res.data["added"] == 1 and "never limited" in res.data["warning"]
    assert rs.scope_for(db, admin).unlimited                      # saved, but Admin is not limited

    body = ep.ScopeRuleCreate(subject_type="USER", subject_id=planner.id, dimension="PRODUCT", level="DIV",
                              values=["MENS"])
    res = ep.add_scope_rules(body, db=db, current_user=planner)
    assert res.data["warning"] is None
    assert rs.scope_for(db, planner).majcats == {"M_TEES", "M_JEANS"}

    summary = ep.scope_rules_summary(db=db, _=None).data
    assert summary["USER"] == {admin.id: 1, planner.id: 1}
    assert summary["never_limited"] == {"USER": {admin.id: "ADMIN"}, "ROLE": {admin_role.id: "ADMIN"}}
    assert "never limited" in ep._not_applied(db, "ROLE", admin_role.id)


def test_inactive_role_rules_do_not_apply(db):
    from app.models.rbac import Role
    from app.models.rls import ScopeRule
    u = _user(db, "x1", "OLDROLE", active_roles=False)
    role = db.query(Role).filter(Role.role_code == "OLDROLE").one()
    db.add(ScopeRule(subject_type="ROLE", subject_id=role.id, dimension="STORE", level="HUB", value="H1"))
    db.commit()
    assert rs.scope_for(db, u).unlimited
