"""
Users › extra fields (Settings › Users › Fields).

Business rules (user, 2026-11-10):
  * Email is not unique — only the mobile number and the login username are. Several users may
    share one mail box. `ensure_schema` drops the old UNIQUE on rbac_users.email on live DBs and
    adds UQ_rbac_users_username when it is missing (only if no two users share a username).
  * The business can add its own details for every user (Department, Designation, Location …)
    without a code change: one row per field in rbac_user_fields, one row per user + field in
    rbac_user_field_values.
  * Uniform values: typing in a text field suggests the values already saved for that field (with
    how many users have each), a value that differs from a saved one only in capitals / spaces is
    saved in the saved spelling, a choice field takes only its listed values, and a saved value
    can be renamed for every user at once.
"""
from __future__ import annotations

import re
from datetime import datetime, date
from typing import Dict, List, Optional, Tuple

from loguru import logger
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.audit.service import AuditService
from app.core.ist_time import utc_iso
from app.models.audit import AuditLog
from app.models.rbac import UserField, UserFieldValue

TYPES = {
    "text": "Text — suggests the values already saved",
    "choice": "Choice — only the listed values",
    "number": "Number",
    "date": "Date",
}
MAX_LEN = 500
MAX_OPTIONS = 200
# a new field may not take the name of a column every user already has
STANDARD = {"username", "user name", "full name", "name", "email", "e mail", "mobile", "mobile no",
            "mobile number", "employee code", "emp code", "password", "role", "roles", "status",
            "active", "phone"}
DEFAULT_FIELDS = [   # first start only (table empty and never changed)
    ("DEPARTMENT", "Department"),
    ("DESIGNATION", "Designation"),
    ("LOCATION", "Location"),
]


# ── schema ──────────────────────────────────────────────────────────────────

_DROP_EMAIL_UNIQUE = """
SET NOCOUNT ON;
DECLARE @sql NVARCHAR(MAX) = N'';
-- UNIQUE constraints on email alone
SELECT @sql += N'ALTER TABLE dbo.rbac_users DROP CONSTRAINT ' + QUOTENAME(kc.name) + N'; '
FROM sys.key_constraints kc
JOIN sys.index_columns ic ON ic.object_id = kc.parent_object_id AND ic.index_id = kc.unique_index_id
JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
WHERE kc.parent_object_id = OBJECT_ID('dbo.rbac_users') AND kc.type = 'UQ' AND c.name = 'email'
  AND (SELECT COUNT(*) FROM sys.index_columns x
       WHERE x.object_id = kc.parent_object_id AND x.index_id = kc.unique_index_id) = 1;
-- unique indexes on email alone (e.g. SQLAlchemy's ix_rbac_users_email)
SELECT @sql += N'DROP INDEX ' + QUOTENAME(i.name) + N' ON dbo.rbac_users; '
FROM sys.indexes i
JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
WHERE i.object_id = OBJECT_ID('dbo.rbac_users') AND i.is_unique = 1 AND i.is_primary_key = 0
  AND i.is_unique_constraint = 0 AND c.name = 'email'
  AND (SELECT COUNT(*) FROM sys.index_columns x WHERE x.object_id = i.object_id AND x.index_id = i.index_id) = 1;
IF @sql <> N'' EXEC sp_executesql @sql;
SELECT @sql;
"""


# The login username is unique in the database too (user, 2026-11-10) — the app checks it on create,
# but rbac_users only had UNIQUE on mobile_no. Added once, only when no two rows share a username
# (the DB collation ignores capitals and trailing spaces, so 'Ajay' / 'ajay ' count as the same).
_ADD_USERNAME_UNIQUE = """
SET NOCOUNT ON;
DECLARE @r NVARCHAR(MAX) = N'';
IF EXISTS (
    SELECT 1 FROM sys.indexes i
    JOIN sys.index_columns ic ON ic.object_id = i.object_id AND ic.index_id = i.index_id
    JOIN sys.columns c ON c.object_id = ic.object_id AND c.column_id = ic.column_id
    WHERE i.object_id = OBJECT_ID('dbo.rbac_users') AND i.is_unique = 1 AND c.name = 'username'
      AND (SELECT COUNT(*) FROM sys.index_columns x WHERE x.object_id = i.object_id AND x.index_id = i.index_id) = 1)
    SET @r = N'';
ELSE IF EXISTS (SELECT username FROM dbo.rbac_users GROUP BY username HAVING COUNT(*) > 1)
    SELECT @r = N'DUPLICATES: ' + STRING_AGG(CONVERT(NVARCHAR(MAX), d.username) + N' x' + CAST(d.n AS NVARCHAR(10)), N', ')
    FROM (SELECT MIN(username) AS username, COUNT(*) AS n FROM dbo.rbac_users GROUP BY username HAVING COUNT(*) > 1) d;
ELSE
BEGIN
    ALTER TABLE dbo.rbac_users ADD CONSTRAINT UQ_rbac_users_username UNIQUE (username);
    SET @r = N'ADDED UQ_rbac_users_username';
END
SELECT @r;
"""


def _run_batch(engine, sql: str):
    """Run one of the batches above and return its last SELECT.

    They start with SET NOCOUNT ON (else pyodbc stops at the first row-count message), and that
    setting stays on the pooled connection after the batch. The next user of the connection then
    gets row count -1, and the ORM refuses its UPDATE: the login 500 of 2026-11-18 ("UPDATE
    statement on table 'rbac_users' expected to update 1 row(s); -1 were matched"). So it is
    always set back here, also when the batch fails."""
    with engine.connect() as conn:
        try:
            with conn.begin():
                return conn.execute(text(sql)).scalar()
        finally:
            try:
                conn.exec_driver_sql("SET NOCOUNT OFF")
            except Exception:   # a broken connection is dropped from the pool anyway
                pass


def ensure_schema(engine) -> None:
    """Startup, after create_all (SQL Server): email no longer unique, username unique; default
    fields once."""
    if engine.dialect.name == "mssql":
        try:
            done = _run_batch(engine, _DROP_EMAIL_UNIQUE)
            if done:
                logger.info(f"user_fields: rbac_users.email is no longer unique ({done.strip()})")
        except Exception as e:   # never stops the start
            logger.warning(f"user_fields: could not drop the UNIQUE on rbac_users.email: {e}")
        try:
            got = _run_batch(engine, _ADD_USERNAME_UNIQUE) or ""
            if got.startswith("ADDED"):
                logger.info("user_fields: rbac_users.username is now unique in the DB (UQ_rbac_users_username)")
            elif got:
                logger.warning(f"user_fields: rbac_users.username NOT made unique — two or more users share a "
                               f"username ({got[len('DUPLICATES: '):]}); rename them, the next start adds it")
        except Exception as e:   # never stops the start
            logger.warning(f"user_fields: could not add the UNIQUE on rbac_users.username: {e}")
    try:
        with engine.begin() as conn:
            n = conn.execute(select(func.count()).select_from(UserField.__table__)).scalar() or 0
            touched = conn.execute(select(func.count()).select_from(AuditLog.__table__)
                                   .where(AuditLog.__table__.c.table_name == "rbac_user_fields")).scalar() or 0
            if n == 0 and touched == 0:
                now = datetime.utcnow()
                conn.execute(UserField.__table__.insert(), [
                    {"field_key": k, "label": lbl, "field_type": "text", "is_required": False,
                     "show_in_table": True, "sort_order": i + 1, "is_active": True,
                     "created_at": now, "created_by": "system", "updated_at": now, "updated_by": "system"}
                    for i, (k, lbl) in enumerate(DEFAULT_FIELDS)])
                logger.info("user_fields: added the default fields Department, Designation, Location")
    except Exception as e:
        logger.warning(f"user_fields: default fields skipped: {e}")


# ── helpers ─────────────────────────────────────────────────────────────────

def _clean(raw) -> str:
    """Trim and fold runs of spaces: '  Supply   chain ' → 'Supply chain'."""
    return " ".join(str(raw).split()) if raw is not None else ""


def _options(field: UserField) -> List[str]:
    out, seen = [], set()
    for line in re.split(r"[\r\n]+", field.options or ""):
        v = _clean(line)
        if v and v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    return out


def _parse_options(raw) -> Optional[str]:
    if raw is None:
        return None
    items = raw if isinstance(raw, list) else re.split(r"[\r\n]+", str(raw))
    out, seen = [], set()
    for it in items:
        v = _clean(it)
        if not v:
            continue
        if len(v) > MAX_LEN:
            raise ValueError(f"A choice is longer than {MAX_LEN} characters")
        if v.lower() not in seen:
            seen.add(v.lower())
            out.append(v)
    if len(out) > MAX_OPTIONS:
        raise ValueError(f"At most {MAX_OPTIONS} choices")
    return "\n".join(out) or None


def _fmt_number(raw: str) -> str:
    try:
        n = float(raw.replace(",", ""))
    except ValueError:
        raise ValueError("is not a number")
    if n != n or n in (float("inf"), float("-inf")):
        raise ValueError("is not a number")
    return str(int(n)) if n == int(n) else f"{n:.6f}".rstrip("0").rstrip(".")


def _fmt_date(raw: str) -> str:
    for f in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d-%b-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(raw, f).date().isoformat()
        except ValueError:
            continue
    raise ValueError("is not a date (use YYYY-MM-DD or DD-MM-YYYY)")


def _saved_spelling(db: Session, field: UserField, value: str, not_user: Optional[int] = None) -> Optional[str]:
    """The spelling most OTHER users already have for this value (capitals / spaces aside)."""
    q = (db.query(UserFieldValue.value, func.count(UserFieldValue.id).label("n"))
         .filter(UserFieldValue.field_id == field.id,
                 func.lower(UserFieldValue.value) == value.lower()))
    if not_user is not None:
        q = q.filter(UserFieldValue.user_id != not_user)
    row = (q.group_by(UserFieldValue.value)
           .order_by(func.count(UserFieldValue.id).desc(), UserFieldValue.value)
           .first())
    return row[0] if row else None


def normalize(db: Session, field: UserField, raw, snap: bool = True, user_id: Optional[int] = None) -> Optional[str]:
    """The value as it is saved, or None for blank. ValueError names the field."""
    v = _clean(raw)
    if not v:
        return None
    if len(v) > MAX_LEN:
        raise ValueError(f"{field.label}: longer than {MAX_LEN} characters")
    t = field.field_type or "text"
    try:
        if t == "number":
            return _fmt_number(v)
        if t == "date":
            return _fmt_date(v)
    except ValueError as e:
        raise ValueError(f"{field.label}: '{v}' {e}")
    if t == "choice":
        opts = _options(field)
        for o in opts:
            if o.lower() == v.lower():
                return o
        shown = ", ".join(opts[:12]) + (" …" if len(opts) > 12 else "")
        raise ValueError(f"{field.label}: '{v}' is not one of the choices ({shown or 'none set yet'})")
    if snap:
        return _saved_spelling(db, field, v, user_id) or v
    return v


def active_fields(db: Session) -> List[UserField]:
    return (db.query(UserField).filter(UserField.is_active == True)   # noqa: E712
            .order_by(UserField.sort_order, UserField.id).all())


def values_of(user) -> Dict[str, Optional[str]]:
    """{field_key: value} of the user's shown (active) fields."""
    out = {}
    for fv in user.field_values or []:
        if fv.field is not None and fv.field.is_active and fv.value not in (None, ""):
            out[fv.field.field_key] = fv.value
    return out


def save_values(db: Session, user, values: Optional[Dict], by: str, creating: bool = False
                ) -> Dict[str, Tuple[Optional[str], Optional[str]]]:
    """Write the user's extra fields from {field_key: value}. A key left out keeps its value;
    keys of hidden / unknown fields are ignored. Every problem is reported at once before
    anything is written. Returns {field_key: (old, new)} of what changed."""
    if values is None and not creating:
        return {}
    values = values or {}
    fields = active_fields(db)
    current = {fv.field_id: fv for fv in (user.field_values or [])}
    plan, errors = [], []
    for f in fields:
        old = current[f.id].value if f.id in current else None
        if f.field_key in values:
            try:
                new = normalize(db, f, values[f.field_key], user_id=user.id)
            except ValueError as e:
                errors.append(str(e))
                continue
        else:
            new = old
        if f.is_required and not new:
            errors.append(f"{f.label} is required")
            continue
        if new != old:
            plan.append((f, old, new))
    if errors:
        raise ValueError("; ".join(errors))
    changes = {}
    for f, old, new in plan:
        row = current.get(f.id)
        if new is None:
            if row is not None:
                user.field_values.remove(row)
                db.delete(row)
        elif row is not None:
            row.value, row.updated_by, row.updated_at = new, by, datetime.utcnow()
        else:
            user.field_values.append(UserFieldValue(field_id=f.id, field=f, value=new, updated_by=by,
                                                    updated_at=datetime.utcnow()))
        changes[f.field_key] = (old, new)
    return changes


# ── field list, suggestions ────────────────────────────────────────────────

def _field_dict(f: UserField, used: int) -> dict:
    return {
        "id": f.id, "field_key": f.field_key, "label": f.label, "field_type": f.field_type or "text",
        "options": _options(f), "is_required": bool(f.is_required), "show_in_table": bool(f.show_in_table),
        "sort_order": f.sort_order or 0, "is_active": bool(f.is_active), "used_by": used,
        "updated_by": f.updated_by, "updated_at": utc_iso(f.updated_at) if f.updated_at else None,
    }


def list_fields(db: Session) -> dict:
    """Every field (hidden too) + the saved values of each with how many users have them."""
    fields = db.query(UserField).order_by(UserField.sort_order, UserField.id).all()
    rows = (db.query(UserFieldValue.field_id, UserFieldValue.value, func.count(UserFieldValue.id))
            .filter(UserFieldValue.value.isnot(None), UserFieldValue.value != "")
            .group_by(UserFieldValue.field_id, UserFieldValue.value).all())
    saved: Dict[int, List[dict]] = {}
    for fid, val, n in rows:
        saved.setdefault(fid, []).append({"value": val, "count": int(n)})
    out, suggestions = [], {}
    for f in fields:
        vals = sorted(saved.get(f.id, []), key=lambda x: (-x["count"], x["value"].lower()))
        out.append(_field_dict(f, sum(v["count"] for v in vals)))
        if (f.field_type or "text") == "choice":   # every choice, in its order, with its users
            counts = {v["value"].lower(): v["count"] for v in vals}
            vals = [{"value": o, "count": counts.get(o.lower(), 0)} for o in _options(f)]
        suggestions[f.field_key] = vals
    return {"fields": out, "suggestions": suggestions, "types": TYPES}


# ── add / change / remove a field ──────────────────────────────────────────

def _key_for(db: Session, label: str) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_").upper()[:50] or "FIELD"
    key, i = base, 2
    while db.query(UserField.id).filter(UserField.field_key == key).first():
        key, i = f"{base}_{i}", i + 1
    return key


def _check_label(db: Session, label: str, field_id: Optional[int] = None) -> str:
    lbl = _clean(label)
    if len(lbl) < 2:
        raise ValueError("Give the field a name of 2 characters or more")
    if len(lbl) > 100:
        raise ValueError("Field name: at most 100 characters")
    if re.sub(r"[^a-z0-9]+", " ", lbl.lower()).strip() in STANDARD:
        raise ValueError(f"'{lbl}' is already a standard user detail")
    clash = db.query(UserField).filter(func.lower(UserField.label) == lbl.lower())
    if field_id:
        clash = clash.filter(UserField.id != field_id)
    clash = clash.first()
    if clash:
        hidden = "" if clash.is_active else " (hidden — show it again instead)"
        raise ValueError(f"A field named '{clash.label}' already exists{hidden}")
    return lbl


def _check_type(t) -> str:
    t = (t or "text").strip().lower()
    if t not in TYPES:
        raise ValueError(f"Field type must be one of: {', '.join(TYPES)}")
    return t


def create_field(db: Session, data: dict, by: str) -> dict:
    label = _check_label(db, data.get("label", ""))
    t = _check_type(data.get("field_type"))
    options = _parse_options(data.get("options"))
    if t == "choice" and not options:
        raise ValueError("A choice field needs at least one choice (one per line)")
    last = db.query(func.max(UserField.sort_order)).scalar() or 0
    f = UserField(field_key=_key_for(db, label), label=label, field_type=t,
                  options=options if t == "choice" else None,
                  is_required=bool(data.get("is_required")), show_in_table=data.get("show_in_table", True) is not False,
                  sort_order=last + 1, is_active=True, created_by=by, updated_by=by)
    db.add(f)
    db.flush()
    AuditService(db).log(table_name="rbac_user_fields", action_type="INSERT", changed_by=by,
                         record_primary_key=str(f.id), new_data=_field_dict(f, 0),
                         notes=f"User field added: {label}")
    db.commit()
    return _field_dict(f, 0)


def _used(db: Session, field_id: int) -> int:
    return db.query(func.count(UserFieldValue.id)).filter(UserFieldValue.field_id == field_id).scalar() or 0


def update_field(db: Session, field_id: int, data: dict, by: str) -> dict:
    f = db.query(UserField).filter(UserField.id == field_id).first()
    if not f:
        raise LookupError("Field not found")
    old = _field_dict(f, _used(db, f.id))
    if "label" in data and data["label"] is not None:
        f.label = _check_label(db, data["label"], f.id)
    new_type = _check_type(data["field_type"]) if data.get("field_type") else (f.field_type or "text")
    new_opts = _parse_options(data["options"]) if "options" in data else f.options
    if new_type == "choice" and not new_opts:
        raise ValueError("A choice field needs at least one choice (one per line)")
    if new_type != (f.field_type or "text") or (new_type == "choice" and new_opts != f.options):
        # every value already saved must still be valid — else say which, change nothing
        probe = UserField(id=f.id, label=f.label, field_type=new_type, options=new_opts)
        bad = []
        for (val,) in db.query(UserFieldValue.value).filter(UserFieldValue.field_id == f.id).distinct():
            try:
                fixed = normalize(db, probe, val, snap=False)
            except ValueError:
                bad.append(val)
                continue
            if fixed != val:   # e.g. a date typed 05/11/2026 saved as 2026-11-05, a choice's capitals
                db.query(UserFieldValue).filter(UserFieldValue.field_id == f.id, UserFieldValue.value == val) \
                  .update({UserFieldValue.value: fixed, UserFieldValue.updated_by: by}, synchronize_session=False)
        if bad:
            db.rollback()
            ex = ", ".join(f"'{b}'" for b in bad[:6]) + (" …" if len(bad) > 6 else "")
            raise ValueError(f"{len(bad)} saved value(s) of {f.label} don't fit {new_type}: {ex} — "
                             f"rename them (Saved values) or add them as choices first")
    f.field_type = new_type
    f.options = new_opts if new_type == "choice" else None
    for k in ("is_required", "show_in_table", "is_active"):
        if k in data and data[k] is not None:
            setattr(f, k, bool(data[k]))
    if "sort_order" in data and data["sort_order"] is not None:
        f.sort_order = int(data["sort_order"])
    f.updated_by, f.updated_at = by, datetime.utcnow()
    db.flush()
    new = _field_dict(f, old["used_by"])
    changed = [k for k in new if k not in ("updated_by", "updated_at") and new[k] != old[k]]
    if changed:
        AuditService(db).log(table_name="rbac_user_fields", action_type="UPDATE", changed_by=by,
                             record_primary_key=str(f.id), old_data=old, new_data=new, changed_columns=changed,
                             notes=f"User field changed: {f.label}")
    db.commit()
    return new


def reorder_fields(db: Session, ids: List[int], by: str) -> None:
    fields = {f.id: f for f in db.query(UserField).all()}
    order = [i for i in ids if i in fields] + [i for i in fields if i not in ids]
    for n, fid in enumerate(order, start=1):
        fields[fid].sort_order = n
    db.flush()
    AuditService(db).log(table_name="rbac_user_fields", action_type="UPDATE", changed_by=by,
                         new_data={"order": [fields[i].field_key for i in order]}, changed_columns=["sort_order"],
                         notes="User fields re-ordered")
    db.commit()


def delete_field(db: Session, field_id: int, by: str) -> int:
    """Removes the field and every user's value of it. Returns how many values went."""
    f = db.query(UserField).filter(UserField.id == field_id).first()
    if not f:
        raise LookupError("Field not found")
    old = _field_dict(f, _used(db, f.id))
    n = db.query(UserFieldValue).filter(UserFieldValue.field_id == f.id).delete(synchronize_session=False)
    db.delete(f)
    db.flush()
    AuditService(db).log(table_name="rbac_user_fields", action_type="DELETE", changed_by=by,
                         record_primary_key=str(field_id), old_data=old, row_count=max(n, 1),
                         notes=f"User field deleted: {old['label']} ({n} user value(s) removed)")
    db.commit()
    return n


def rename_value(db: Session, field_id: int, old_value: str, new_value: str, by: str) -> int:
    """One saved value → another for every user who has it (capital / space variants too).
    Merges into an existing value when the new one is already saved. Returns users changed."""
    f = db.query(UserField).filter(UserField.id == field_id).first()
    if not f:
        raise LookupError("Field not found")
    src = _clean(old_value)
    if not src:
        raise ValueError("Pick the saved value to rename")
    dst = normalize(db, f, new_value, snap=False)
    if not dst:
        raise ValueError("Type the new value")
    if (f.field_type or "text") == "text":
        same = _saved_spelling(db, f, dst)
        if same and same.lower() != src.lower():
            dst = same           # merging into a value other users already have — keep its spelling
    rows = (db.query(UserFieldValue)
            .filter(UserFieldValue.field_id == f.id, func.lower(UserFieldValue.value) == src.lower()).all())
    if not rows:
        raise ValueError(f"No user has '{src}' in {f.label}")
    now = datetime.utcnow()
    for r in rows:
        r.value, r.updated_by, r.updated_at = dst, by, now
    db.flush()
    AuditService(db).log(table_name="rbac_user_field_values", action_type="UPDATE", changed_by=by,
                         record_primary_key=str(f.id), old_data={f.field_key: src}, new_data={f.field_key: dst},
                         changed_columns=["value"], row_count=len(rows),
                         notes=f"{f.label}: '{src}' renamed to '{dst}' for {len(rows)} user(s)")
    db.commit()
    return len(rows)
