"""Users: email is not unique (only the mobile number), extra fields (Department …) with uniform
values, and a failing user change is no longer reported as saved (the audit logger used to
swallow it)."""
import pytest
from sqlalchemy import BigInteger, create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker

from app.services import user_fields as uf


@compiles(BigInteger, "sqlite")
def _bigint_sqlite(type_, compiler, **kw):   # audit_log.id BIGINT → SQLite numbers only INTEGER keys
    return "INTEGER"


@pytest.fixture
def eng():
    import app.models  # noqa: F401
    from app.database.session import Base
    from app.models.audit import AuditLog
    from app.models.rbac import Permission, Role, RolePermission, User, UserField, UserFieldValue, UserRole, UserSession
    from app.models.rls import UserCategoryAccess, UserRegionAccess, UserStoreAccess
    e = create_engine("sqlite://")
    Base.metadata.create_all(e, tables=[t.__table__ for t in (
        Role, Permission, RolePermission, User, UserRole, UserField, UserFieldValue, UserSession,
        UserStoreAccess, UserRegionAccess, UserCategoryAccess, AuditLog)])
    return e


@pytest.fixture
def db(eng):
    s = sessionmaker(bind=eng)()
    yield s
    s.close()


def _svc(db):
    from app.services.auth_service import AuthService
    return AuthService(db)


def _new(db, name, mobile, email=None, fields=None):
    from app.schemas.auth import UserCreate
    return _svc(db).create_user(UserCreate(username=name, mobile_no=mobile, email=email, password="Secret#123",
                                           full_name=name.title(), fields=fields), created_by="admin")


def _upd(db, uid, **kw):
    from app.schemas.auth import UserUpdate
    return _svc(db).update_user(uid, UserUpdate(**kw), updated_by="admin")


def test_email_may_repeat_mobile_may_not(db):
    a = _new(db, "superadmin", "9310537260", email="santosh@v2kart.com")
    b = _new(db, "ajay", "9990690011", email="ajayk@v2kart.com")
    got = _upd(db, b.id, email="  santosh@v2kart.com ")
    assert got.email == "santosh@v2kart.com"                       # saved, trimmed, shared with superadmin
    assert _new(db, "third", "9000000003", email="santosh@v2kart.com").email == "santosh@v2kart.com"
    assert _upd(db, b.id, email="").email is None                   # blank = no email
    with pytest.raises(ValueError, match="already exists"):
        _upd(db, b.id, mobile_no=a.mobile_no)
    with pytest.raises(ValueError, match="already exists"):
        _new(db, "fourth", "9310537260")


def test_audit_no_longer_hides_a_failed_change(db):
    """The caller's own change that the DB refuses must raise, not roll back silently while the
    API answers 'User updated' (2026-11-10)."""
    from app.models.rbac import User
    _new(db, "one", "9000000001")
    _new(db, "two", "9000000002")
    two = db.query(User).filter(User.username == "two").one()
    two.mobile_no = "9000000001"                                    # breaks the UNIQUE on mobile_no
    with pytest.raises(IntegrityError):
        _svc(db).audit.log(table_name="rbac_users", action_type="UPDATE", changed_by="admin")


def test_default_fields_added_once(eng, db):
    uf.ensure_schema(eng)
    uf.ensure_schema(eng)
    keys = [f["field_key"] for f in uf.list_fields(db)["fields"]]
    assert keys == ["DEPARTMENT", "DESIGNATION", "LOCATION"]
    for f in uf.list_fields(db)["fields"]:
        uf.delete_field(db, f["id"], "admin")
    uf.ensure_schema(eng)                                           # deleted on purpose → not brought back
    assert uf.list_fields(db)["fields"] == []


def test_values_saved_uniform(eng, db):
    uf.ensure_schema(eng)
    a = _new(db, "amit", "9000000001", fields={"DEPARTMENT": "IT", "DESIGNATION": "Manager"})
    b = _new(db, "vishnu", "9000000002", fields={"DEPARTMENT": "  it  ", "LOCATION": "Delhi"})
    assert b.fields["DEPARTMENT"] == "IT"                           # saved spelling wins over 'it'
    assert a.fields == {"DEPARTMENT": "IT", "DESIGNATION": "Manager"}
    got = _upd(db, b.id, fields={"LOCATION": ""})                   # "" clears, other keys kept
    assert got.fields == {"DEPARTMENT": "IT"}
    got = _upd(db, b.id, fields={"DESIGNATION": "supply   chain lead"})
    assert got.fields["DESIGNATION"] == "supply chain lead"         # spaces folded
    sug = uf.list_fields(db)["suggestions"]
    assert sug["DEPARTMENT"] == [{"value": "IT", "count": 2}]
    assert {s["value"] for s in sug["DESIGNATION"]} == {"Manager", "supply chain lead"}
    # the only user with a value may change its capitals (own value is not 'saved spelling')
    assert _upd(db, b.id, fields={"DESIGNATION": "Supply Chain Lead"}).fields["DESIGNATION"] == "Supply Chain Lead"
    # hidden / unknown keys are ignored
    assert _upd(db, a.id, fields={"NOPE": "x"}).fields == a.fields


def test_required_choice_number_date(db):
    dept = uf.create_field(db, {"label": "Dept", "field_type": "choice", "options": "Planning\nIT\nit\n\n",
                                "is_required": True}, "admin")
    assert dept["options"] == ["Planning", "IT"]                    # blanks and repeats dropped
    uf.create_field(db, {"label": "Joining date", "field_type": "date"}, "admin")
    uf.create_field(db, {"label": "Grade", "field_type": "number"}, "admin")
    with pytest.raises(ValueError, match="Dept is required"):
        _new(db, "nofield", "9000000009")
    with pytest.raises(ValueError) as e:
        _new(db, "bad", "9000000008", fields={"DEPT": "Sales", "JOINING_DATE": "31/31/2026", "GRADE": "x"})
    msg = str(e.value)                                              # every problem at once
    assert "not one of the choices" in msg and "not a date" in msg and "not a number" in msg
    u = _new(db, "good", "9000000007", fields={"DEPT": "planning", "JOINING_DATE": "05-11-2026", "GRADE": "1,200.50"})
    assert u.fields == {"DEPT": "Planning", "JOINING_DATE": "2026-11-05", "GRADE": "1200.5"}
    with pytest.raises(ValueError, match="Dept is required"):
        _upd(db, u.id, fields={"DEPT": ""})
    assert _upd(db, u.id, full_name="Good Two").fields["DEPT"] == "Planning"   # no fields sent → not checked


def test_field_names_and_type_changes(eng, db):
    uf.ensure_schema(eng)
    with pytest.raises(ValueError, match="standard user detail"):
        uf.create_field(db, {"label": "E-mail"}, "admin")
    with pytest.raises(ValueError, match="already exists"):
        uf.create_field(db, {"label": " department "}, "admin")
    dept = next(f for f in uf.list_fields(db)["fields"] if f["field_key"] == "DEPARTMENT")
    _new(db, "amit", "9000000001", fields={"DEPARTMENT": "IT"})
    _new(db, "vishnu", "9000000002", fields={"DEPARTMENT": "Accounts"})
    with pytest.raises(ValueError, match="don't fit choice: 'Accounts'"):
        uf.update_field(db, dept["id"], {"field_type": "choice", "options": ["it", "Planning"]}, "admin")
    got = uf.update_field(db, dept["id"], {"field_type": "choice", "options": "it\nAccounts", "label": "Dept."}, "admin")
    assert got["label"] == "Dept." and got["field_type"] == "choice" and got["options"] == ["it", "Accounts"]
    vals = {s["value"]: s["count"] for s in uf.list_fields(db)["suggestions"]["DEPARTMENT"]}
    assert vals == {"it": 1, "Accounts": 1}                         # saved 'IT' took the choice's spelling
    hidden = uf.update_field(db, dept["id"], {"is_active": False}, "admin")
    assert hidden["is_active"] is False
    from app.models.rbac import User
    amit = db.query(User).filter(User.username == "amit").one()
    assert _svc(db)._to_user_response(amit).fields == {}            # hidden field not shown …
    uf.update_field(db, dept["id"], {"is_active": True}, "admin")
    db.expire_all()
    assert _svc(db)._to_user_response(amit).fields == {"DEPARTMENT": "it"}   # … but kept


def test_rename_value_merges_and_delete_removes(eng, db):
    uf.ensure_schema(eng)
    _new(db, "acc1", "9000000001", fields={"DEPARTMENT": "Accts"})
    _new(db, "acc2", "9000000002", fields={"DEPARTMENT": "accts"})    # snapped to 'Accts' already
    _new(db, "acc3", "9000000003", fields={"DEPARTMENT": "Accounts"})
    dept = next(f for f in uf.list_fields(db)["fields"] if f["field_key"] == "DEPARTMENT")
    assert uf.rename_value(db, dept["id"], "ACCTS", "accounts", "admin") == 2
    assert uf.list_fields(db)["suggestions"]["DEPARTMENT"] == [{"value": "Accounts", "count": 3}]
    with pytest.raises(ValueError, match="No user has"):
        uf.rename_value(db, dept["id"], "Nope", "x", "admin")
    uf.reorder_fields(db, [dept["id"]], "admin")
    assert uf.list_fields(db)["fields"][0]["field_key"] == "DEPARTMENT"
    assert uf.delete_field(db, dept["id"], "admin") == 3
    from app.models.rbac import UserFieldValue
    assert db.query(UserFieldValue).count() == 0


def test_login_with_username_or_mobile(db):
    """Login takes the username OR the mobile number (user, 2026-11-10); a login name points at
    exactly one user — no username may be another user's mobile number and vice versa."""
    from app.schemas.auth import LoginRequest
    _new(db, "ajay", "9990690011")
    _new(db, "harsh", "8896474739")
    svc = _svc(db)
    assert svc.find_login_user("ajay").username == "ajay"
    assert svc.find_login_user("9990690011").username == "ajay"
    assert svc.find_login_user("+91 99906-90011").username == "ajay"           # +91 / spaces / dashes
    assert svc.find_login_user("8896474739").username == "harsh"
    assert svc.find_login_user("1234567890") is None
    assert svc.find_login_user("ajay@x") is None
    tok = svc.authenticate(LoginRequest(username="8896474739", password="Secret#123"))
    assert tok.access_token
    with pytest.raises(ValueError, match="Invalid credentials"):
        svc.authenticate(LoginRequest(username="8896474739", password="wrong-pass"))
    # a username that is someone's mobile, a mobile that is someone's username → refused
    with pytest.raises(ValueError, match="mobile number of user 'ajay'"):
        _new(db, "9990690011", "9000000005")
    _new(db, "9111111111", "9000000006")                                      # a number as username is fine …
    with pytest.raises(ValueError, match="username of user '9111111111'"):
        _new(db, "other", "9111111111")                                       # … but not as another's mobile
    harsh = next(u for u in svc.list_users()["users"] if u.username == "harsh")
    with pytest.raises(ValueError, match="username of user '9111111111'"):
        _upd(db, harsh.id, mobile_no="9111111111")


def test_new_username_and_mobile_are_trimmed(db):
    u = _new(db, "  deepak  ", " 7903104919 ")
    assert (u.username, u.mobile_no) == ("deepak", "7903104919")
    with pytest.raises(ValueError, match="already exists"):
        _new(db, "deepak ", "7000000001")
    with pytest.raises(ValueError, match="at least 3"):
        _new(db, " ab   ", "7000000002")
