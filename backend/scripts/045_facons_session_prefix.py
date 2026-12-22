#!/usr/bin/env python
"""
Migration 045 — FA & CONS session codes read FACONS-<n>, and every FA & CONS approval has its Operations log row
(central pending, 2026-11-30).

User 2026-11-30: "session no mark with prefix facons so that easily understandable" and "operation log also manage for
each and every thing as like normal process of app and gm". From this branch on, an approved FA & CONS session's lines
carry SESSION_ID FACONS-<n> (was FC-<n>), a manual add FACONS-MANUAL-<day>, a Manual Entry FA / CONS row
FACONS-<upload session>; and each approval writes one row in Pending Allocation › Operations log (APPROVE_FACONS /
MANUAL_FACONS) that can be reverted there.

This brings the lines written before that up to date:
  1. ARS_PEND_ALC: SESSION_ID 'FC-…' → 'FACONS-…' on FA / CONS lines only (no clothing line has that prefix; nothing
     else in a line changes; ARS_BDC_HISTORY / the ops log hold no FA & CONS session code today).
  2. Operations log: an APPROVE_FACONS row for each APPROVED FA & CONS session whose lines are in Pending and that has
     none, and a MANUAL_FACONS row for each approved manual-add request that has none — dated when it was approved,
     by who approved it, so it can be reverted from the Operations log like a new one.

  python scripts/045_facons_session_prefix.py status          # what would change (read only)
  python scripts/045_facons_session_prefix.py apply --yes     # do it (one transaction)
  python scripts/045_facons_session_prefix.py undo --yes      # codes back to FC-… (log rows added by 045 are marked reverted)

Run from backend/ (its .env picks the database).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.database.session import get_data_engine  # noqa: E402

PEND = "ARS_PEND_ALC"
OPS = "ARS_PEND_ALC_OPERATIONS"
SESS = "ARS_FACONS_ALLOC_SESSION"
REQ = "ARS_FACONS_PEND"
OLD, NEW = "FC-", "FACONS-"
FA_CONS = "UPPER(ISNULL(ALLOC_TYPE, '')) IN ('FA', 'CONS')"
MARK = "added by migration 045"


def _exists(c, t) -> bool:
    return bool(c.execute(text("SELECT OBJECT_ID(:t, 'U')"), {"t": t}).scalar())


def old_codes(c):
    return c.execute(text(f"""
        SELECT SESSION_ID, UPPER(ALLOC_TYPE), COUNT(*), SUM(ALLOC_QTY), SUM(BDC_QTY), SUM(DO_QTY), SUM(CAST(IS_CLOSED AS INT))
        FROM {PEND} WITH (NOLOCK) WHERE SESSION_ID LIKE '{OLD}%' AND {FA_CONS}
        GROUP BY SESSION_ID, UPPER(ALLOC_TYPE) ORDER BY 1""")).fetchall()


def missing_approve_ops(c):
    """APPROVED sessions with lines in Pending (either code) and no active APPROVE_FACONS row."""
    if not _exists(c, SESS):
        return []
    return [dict(r) for r in c.execute(text(f"""
        SELECT s.id, s.decided_by, s.approved_at, s.decided_at
        FROM {SESS} s
        WHERE s.status = 'APPROVED'
          AND EXISTS (SELECT 1 FROM {PEND} p WITH (NOLOCK)
                      WHERE p.SESSION_ID IN ('{OLD}' + CAST(s.id AS NVARCHAR(20)), '{NEW}' + CAST(s.id AS NVARCHAR(20)))
                        AND p.SOURCE = 'FACONS')
          AND NOT EXISTS (SELECT 1 FROM {OPS} o WITH (NOLOCK)
                          WHERE o.OP_TYPE = 'APPROVE_FACONS' AND o.REVERTED_AT IS NULL
                            AND o.OP_KEY IN ('{OLD}' + CAST(s.id AS NVARCHAR(20)), '{NEW}' + CAST(s.id AS NVARCHAR(20))))
        ORDER BY s.id""")).mappings().all()]


def missing_manual_ops(c):
    """Approved manual-add requests whose line is in Pending and that no active MANUAL_FACONS row lists."""
    if not _exists(c, REQ):
        return []
    rows = c.execute(text(f"""
        SELECT r.id, r.central_id, r.decided_by, r.decided_at FROM {REQ} r
        WHERE r.status = 'APPROVED' AND r.central_id IS NOT NULL
          AND EXISTS (SELECT 1 FROM {PEND} p WITH (NOLOCK) WHERE p.ID = r.central_id)""")).mappings().all()
    listed = set()
    for (p,) in c.execute(text(f"SELECT PAYLOAD FROM {OPS} WITH (NOLOCK) WHERE OP_TYPE = 'MANUAL_FACONS' AND REVERTED_AT IS NULL")):
        try:
            listed |= {int(i) for i in json.loads(p or "{}").get("inserted_ids") or []}
        except Exception:
            pass
    return [dict(r) for r in rows if int(r["central_id"]) not in listed]


def status(c) -> None:
    oc = old_codes(c)
    print(f"FA / CONS lines still coded {OLD}…:", "none" if not oc else "")
    for sid, t, n, q, b, d, cl in oc:
        print(f"  {sid:<24} {t:<5} {n:>6,} lines {q or 0:>12,.0f} units  BDC {b or 0:,.0f}  DO {d or 0:,.0f}  closed {cl or 0}")
    new = c.execute(text(f"SELECT COUNT(*) FROM {PEND} WITH (NOLOCK) WHERE SESSION_ID LIKE '{NEW}%'")).scalar()
    print(f"lines coded {NEW}…: {new:,}")
    ma = missing_approve_ops(c)
    print("approved sessions without an APPROVE_FACONS log row:", ", ".join(f"#{m['id']}" for m in ma) or "none")
    mm = missing_manual_ops(c)
    print("approved manual-add requests without a MANUAL_FACONS log row:", ", ".join(f"#{m['id']}" for m in mm) or "none")


def apply(c) -> None:
    from app.services import facons_pend_service as F
    from app.services import pend_alc_service as P
    from app.services.sz1_approve_service import NoCommit
    c.execute(text("SET LOCK_TIMEOUT 5000"))
    n = c.execute(text(f"UPDATE {PEND} SET SESSION_ID = '{NEW}' + SUBSTRING(SESSION_ID, {len(OLD) + 1}, 50) "
                       f"WHERE SESSION_ID LIKE '{OLD}%' AND {FA_CONS}")).rowcount
    print(f"renamed {n:,} line(s) {OLD}… → {NEW}…")
    for m in missing_approve_ops(c):
        code = F.central_code(m["id"])
        where, prm = "SESSION_ID = :c AND SOURCE = :src", {"c": code, "src": F.SRC_ALLOC}
        lines, units = c.execute(text(f"SELECT COUNT(*), ISNULL(SUM(ALLOC_QTY), 0) FROM {PEND} WHERE {where}"), prm).first()
        txt, stores, by = F._type_text(c, where, prm)
        op = P.log_operation(NoCommit(c), F.OP_APPROVE, code,
                             {"session_id": code, "facons_session_id": int(m["id"]), "lines": int(lines), "units": float(units),
                              "stores": stores, "by_type": by, "note": MARK},
                             summary=f"FA & CONS session {code} approved: {txt}, {stores} store(s) ({MARK})",
                             rows_affected=int(lines), qty_total=float(units), created_by=m["decided_by"])
        c.execute(text(f"UPDATE {OPS} SET OP_DATE = :d WHERE OP_ID = :i"), {"d": m["approved_at"] or m["decided_at"], "i": op})
        print(f"Operations log #{op}: APPROVE_FACONS {code} — {txt}")
    for m in missing_manual_ops(c):
        where = f"ID = {int(m['central_id'])}"
        txt, stores, by = F._type_text(c, where, {})
        units = c.execute(text(f"SELECT ISNULL(SUM(ALLOC_QTY), 0) FROM {PEND} WHERE {where}")).scalar()
        op = P.log_operation(NoCommit(c), F.OP_MANUAL, f"{NEW}REQ-{int(m['id'])}",
                             {"inserted_ids": [int(m["central_id"])], "request_ids": [int(m["id"])], "by_type": by, "note": MARK},
                             summary=f"FA & CONS manual add approved: request(s) #{int(m['id'])} → {txt}, {stores} store(s) ({MARK})",
                             rows_affected=1, qty_total=float(units or 0), created_by=m["decided_by"])
        c.execute(text(f"UPDATE {OPS} SET OP_DATE = :d WHERE OP_ID = :i"), {"d": m["decided_at"], "i": op})
        print(f"Operations log #{op}: MANUAL_FACONS request #{m['id']}")


def undo(c) -> None:
    c.execute(text("SET LOCK_TIMEOUT 5000"))
    n = c.execute(text(f"UPDATE {PEND} SET SESSION_ID = '{OLD}' + SUBSTRING(SESSION_ID, {len(NEW) + 1}, 50) "
                       f"WHERE SESSION_ID LIKE '{NEW}%' AND {FA_CONS}")).rowcount
    k = c.execute(text(f"UPDATE {OPS} SET REVERTED_AT = GETDATE(), REVERTED_BY = 'migration 045 undo', "
                       f"REVERT_NOTE = 'codes back to {OLD}' WHERE OP_TYPE IN ('APPROVE_FACONS', 'MANUAL_FACONS') "
                       f"AND REVERTED_AT IS NULL AND SUMMARY LIKE '%{MARK}%'")).rowcount
    print(f"renamed {n:,} line(s) back to {OLD}…; {k} log row(s) added by 045 marked reverted")


def main() -> int:
    # a Windows console (cp1252) cannot print → / … — and a failed print inside the transaction rolled the whole run back
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("status", "apply", "undo"))
    ap.add_argument("--yes", action="store_true", help="really do it (else: show the state only)")
    a = ap.parse_args()
    eng = get_data_engine()
    with eng.connect() as c:
        status(c)
    if a.action == "status" or not a.yes:
        return 0
    with eng.begin() as c:
        (apply if a.action == "apply" else undo)(c)
    print("done —", a.action)
    with eng.connect() as c:
        status(c)
    return 0


if __name__ == "__main__":
    sys.exit(main())
