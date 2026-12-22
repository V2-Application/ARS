#!/usr/bin/env python
"""
Migration 046 — FA & CONS pending in whole units (2026-11-30).

User 2026-11-30: "qty should be in round figure not decimal". The article split used to take an article's fractional
free warehouse stock (250.6), so a ref line of 370 became 250.6 + 119.4. The split now gives whole units (250 + 120).
This corrects the lines written before, ONLY while nothing has happened to them yet:

  For each FA / CONS line group in ARS_PEND_ALC (same SESSION_ID, store, ref article GEN_ART_NUMBER, ship-from RDC)
  that has a line with a decimal ALLOC_QTY, and where no line of the group is in a BDC, delivered or closed:
    every line → its whole part; the units left over go to the line whose article has the most free warehouse
    stock (in-use FA & CONS stock run), as the new split would; the group total stays exactly the same.
  The allocation session's article lines (ARS_FACONS_ALLOC_ART, session = the number in FACONS-<n>) get the same
  figures, so the session and Pending agree. A group whose total is not whole, or that is already actioned, is
  listed and left alone.

  python scripts/046_facons_whole_qty.py status          # what would change (read only)
  python scripts/046_facons_whole_qty.py apply --yes     # do it (one transaction)

Run from backend/ (its .env picks the database).
"""
import argparse
import math
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from app.database.session import get_data_engine  # noqa: E402

PEND = "ARS_PEND_ALC"
ART = "ARS_FACONS_ALLOC_ART"
PREFIX = "FACONS-"


def plan(c):
    """[(group key, [(ID, article, old, new)], note)] for every FA / CONS group with a decimal line."""
    rows = c.execute(text(f"""
        SELECT p.ID, p.SESSION_ID, p.ST_CD, p.GEN_ART_NUMBER, COALESCE(NULLIF(p.SRC_RDC, ''), p.RDC), p.ARTICLE_NUMBER,
               UPPER(p.ALLOC_TYPE), p.ALLOC_QTY, ISNULL(p.BDC_QTY, 0), ISNULL(p.DO_QTY, 0), CAST(p.IS_CLOSED AS INT)
        FROM {PEND} p WITH (NOLOCK)
        WHERE UPPER(ISNULL(p.ALLOC_TYPE, '')) IN ('FA', 'CONS')
          AND EXISTS (SELECT 1 FROM {PEND} d WITH (NOLOCK)
                      WHERE d.SESSION_ID = p.SESSION_ID AND d.ST_CD = p.ST_CD AND d.GEN_ART_NUMBER = p.GEN_ART_NUMBER
                        AND UPPER(ISNULL(d.ALLOC_TYPE, '')) IN ('FA', 'CONS') AND d.ALLOC_QTY <> FLOOR(d.ALLOC_QTY))
        ORDER BY p.SESSION_ID, p.ST_CD, p.GEN_ART_NUMBER, p.ID""")).fetchall()
    groups = defaultdict(list)
    for r in rows:
        groups[(r[1], r[2], r[3], r[4], r[6])].append(r)
    out = []
    from app.services import facons_alloc_service as A
    for key, lines in groups.items():
        sid, st, ref, rdc, typ = key
        total = sum(float(x[7]) for x in lines)
        if any(x[8] > 0 or x[9] > 0 or x[10] for x in lines):
            out.append((key, [], "left alone: a line is in a BDC, delivered or closed"))
            continue
        if abs(total - round(total)) > 1e-9:
            out.append((key, [], f"left alone: the total {total} is not whole"))
            continue
        stock = A._article_stock(c, [x[5] for x in lines], [typ], A._active_msa_slocs(c, [typ]))
        new = {x[0]: math.floor(float(x[7]) + 1e-9) for x in lines}
        left = int(round(total)) - sum(new.values())
        best = max(lines, key=lambda x: (stock.get((str(rdc).strip(), str(x[5]).strip()), 0.0), float(x[7])))
        new[best[0]] += left
        out.append((key, [(x[0], x[5], float(x[7]), new[x[0]]) for x in lines], ""))
    return out


def status(c) -> None:
    p = plan(c)
    if not p:
        print("no FA / CONS line with a decimal quantity")
    for (sid, st, ref, rdc, typ), lines, note in p:
        print(f"{sid} {typ} store {st} ref {ref} from {rdc}: {note or ''}")
        for i, art, old, new in lines:
            print(f"   line {i}  article {art}: {old:g} -> {new}")


def apply(c) -> None:
    c.execute(text("SET LOCK_TIMEOUT 5000"))
    n_p = n_a = 0
    for (sid, st, ref, rdc, typ), lines, note in plan(c):
        if note:
            continue
        sess = sid[len(PREFIX):] if sid.startswith(PREFIX) and sid[len(PREFIX):].isdigit() else None
        for i, art, old, new in lines:
            if abs(old - new) < 1e-9:
                continue
            n_p += c.execute(text(f"UPDATE {PEND} SET ALLOC_QTY = :q WHERE ID = :i AND ISNULL(BDC_QTY, 0) = 0 "
                                  f"AND ISNULL(DO_QTY, 0) = 0 AND IS_CLOSED = 0"), {"q": float(new), "i": i}).rowcount
            if sess:
                n_a += c.execute(text(f"UPDATE {ART} SET qty = :q WHERE session_id = :s AND st_cd = :st "
                                      f"AND LTRIM(RTRIM(ref_art)) = :r AND LTRIM(RTRIM(article_number)) = :a"),
                                 {"q": float(new), "s": int(sess), "st": st, "r": str(ref).strip(), "a": str(art).strip()}).rowcount
    print(f"pending lines corrected: {n_p}; session article lines corrected: {n_a}")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("status", "apply"))
    ap.add_argument("--yes", action="store_true", help="really do it (else: show the state only)")
    a = ap.parse_args()
    eng = get_data_engine()
    with eng.connect() as c:
        status(c)
    if a.action == "status" or not a.yes:
        return 0
    with eng.begin() as c:
        apply(c)
    print("done — apply")
    with eng.connect() as c:
        status(c)
    return 0


if __name__ == "__main__":
    sys.exit(main())
