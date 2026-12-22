"""
Pending Allocation › Manual Entry on the approval engine (user, 2026-12-11: "would like to implement approval
mechanism"). Settings › Approvals decides who approves a manual upload, with the approver mechanism of every
module (docs/obsidian/Approver Mechanism.md):

  * NO Manual Entry row in Settings › Approvals = approval OFF: the page saves as before (Submit / Approve &
    Submit, /pend-alc/manual-upload). Adding a row switches it on — one place, nothing in .env.
  * ON: an ADMIN / SUPER_ADMIN still saves at once (/manual-upload). Anyone else sends the checked rows as ONE
    request (/approvals/r/MANUAL_PEND/submit); nothing reaches ARS_PEND_ALC until it is approved. The set's
    top-level approver, or a "No approval" row, writes at once (as a request with its log; the admins are told
    about a top-level approver's own upload).
  * What goes: the rows that pass the stock + MAJ_CAT need check, and — when the maker asks (include_over) — the
    rows refused ONLY by that check (manual_pend_check.APPROVE_ERRORS: the approver approves them as they are).
    A row with a data error never goes.
  * Lines = the rows grouped by MAJ_CAT (ITEM — each approver approves the MAJ_CATs of their data scope, and a
    MAJ_CAT is written as soon as its engine needs nothing more), up to LINE_ROWS rows per line, so a
    150k-row upload is a few hundred lines, not 150k. A line's DATA keeps its rows (compact lists) and the
    figures of the check at submit; the screens and mails show one line per MAJ_CAT (rows, pcs, over the check).
    LINE_KEY is unique per send: rows waiting in another request do not block this one (as two uploads today).
  * A row's SCOPE = the Alloc_Type(s) (FRESH / GRT / FA / CONS — a request with several types matches a row of
    any of them); conditions: any change, rows over the check more than N, rows more than N, pcs more than N.

Writing (an approval, or a direct send) = the same check again under the Manual Entry app lock: a data error now
→ nothing written (ValueError; return it to the maker); a row over the stock / need check now is written as
approved as it is (the approver holds "Approve without correction" — the engine's Approve right), unless the
request was written WITHOUT an approver and its maker may not approve rows as they are (then nothing is written).
The insert, MSA + grid delta and one MANUAL operations-log row (revert as one unit in Operations Log) run in the
engine's transaction (NoCommit), so a line is marked written in the same commit as its pending rows.
SESSION_ID = MANUAL-<yyyymmdd>-REQ<n>-<first line id>; REMARKS "REQ-<n>[ APPROVED AS IS (<reasons>)][: own]".
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from app.services.approvals.connector import RequestConnector

LINE_ROWS = 20000                  # rows of one MAJ_CAT per request line (a line's DATA stays a few MB at most)
TYPES = ("FRESH", "GRT", "FA", "CONS")
# a row in a line's DATA["R"]: [row, src_rdc, st_cd, article, type, qty, remarks, why over the check ('' = OK)]
R_ROW, R_SRC, R_ST, R_ART, R_TYPE, R_QTY, R_RMK, R_WHY = range(8)


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def rows_of(lines: List[Dict[str, Any]]) -> List[list]:
    """Every row of these request lines (DATA["R"]), in the order they were sent."""
    out = [r for x in lines for r in ((x.get("DATA") or {}).get("R") or [])]
    return sorted(out, key=lambda r: int(r[R_ROW] or 0))


def as_payload_row(r: list) -> Dict[str, Any]:
    return {"row": r[R_ROW], "src_rdc": r[R_SRC], "st_cd": r[R_ST], "article_number": r[R_ART],
            "alloc_qty": r[R_QTY], "alloc_type": r[R_TYPE], "remarks": r[R_RMK] or None}


def reasons_text(counts: Dict[str, int], top: int = 3) -> str:
    """{'NO_NEED': 40, …} → 'NO NEED 40, NEED SHORT 16'."""
    xs = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return ", ".join(f"{k.replace('_', ' ')} {v:,}" for k, v in xs[:top]) + (f" (+{len(xs) - top} more)" if len(xs) > top else "")


class ManualPend(RequestConnector):
    KEY = "MANUAL_PEND"
    NAME = "Manual Entry"
    PAGE = "PAGE_PEND_MANUAL_ENTRY"
    APPROVE_CODE = "PAGE_PEND_MANUAL_ENTRY.APPROVE"
    LINK = "/pend-alc/manual-entry"
    SCOPE_LABEL = "Type"
    SCOPE_ANY = "Every type"
    ITEMS = "MAJ_CAT(s)"
    OFF_WITHOUT_ROWS = True       # no Manual Entry row in Settings › Approvals = approval off (the page saves as before)

    # ── rows ──
    def conditions(self) -> List[Dict[str, Any]]:
        return [{"KEY": "ALWAYS", "LABEL": "Any upload", "THRESHOLD": None},
                {"KEY": "OVER_GT", "LABEL": "Rows over the stock / MAJ_CAT need check more than", "THRESHOLD": "rows",
                 "FACT": "OVER_ROWS", "KIND": "number", "TEST": "Rows over the check"},
                {"KEY": "ROWS_GT", "LABEL": "More rows than", "THRESHOLD": "rows",
                 "FACT": "ROWS", "KIND": "number", "TEST": "Rows"},
                {"KEY": "QTY_GT", "LABEL": "More pcs than", "THRESHOLD": "pcs",
                 "FACT": "QTY", "KIND": "number", "TEST": "Pcs"}]

    def scopes(self, conn) -> Optional[List[str]]:
        return list(TYPES)

    def holds(self, when, threshold, facts: Dict[str, Any]) -> bool:
        w, th = str(when or "ALWAYS").upper(), _f(threshold)
        return (w == "ALWAYS" or (w == "OVER_GT" and int(facts.get("OVER_ROWS") or 0) > th)
                or (w == "ROWS_GT" and int(facts.get("ROWS") or 0) > th)
                or (w == "QTY_GT" and _f(facts.get("QTY")) > th))

    def sample_facts(self, form: Dict[str, Any]) -> Dict[str, Any]:
        typ = str(form.get("SCOPE") or "").strip().upper()
        return {"SCOPES": [typ] if typ else [], "ROWS": int(form.get("ROWS") or 1), "QTY": _f(form.get("QTY")),
                "OVER_ROWS": int(form.get("OVER_ROWS") or 0), "MAJ_CATS": 1}

    # ── what a request means ──
    def rights(self, payload: Dict[str, Any]) -> List[str]:
        return ["CREATE"]

    def facts_of(self, datas: List[Dict[str, Any]], items: List[str]) -> Dict[str, Any]:
        rows = [r for d in datas for r in (d.get("R") or [])]
        over = [r for r in rows if r[R_WHY]]
        return {"SCOPES": sorted({str(r[R_TYPE] or "FRESH").upper() for r in rows}), "ROWS": len(rows),
                "QTY": sum(_f(r[R_QTY]) for r in rows), "OVER_ROWS": len(over),
                "OVER_QTY": sum(_f(r[R_QTY]) for r in over), "MAJ_CATS": len(set(items))}

    @staticmethod
    def facts_of_check(res: Dict[str, Any], include_over: bool) -> Dict[str, Any]:
        """The facts of the rows a send would hold, from a /manual-check result (the page's route preview)."""
        keep = [x for x in res["lines"] if x["status"] == "OK" or (include_over and x.get("can_approve"))]
        over = [x for x in keep if x["status"] != "OK"]
        return {"SCOPES": sorted({x["stock_type"] for x in keep}), "ROWS": len(keep),
                "QTY": sum(_f(x["alloc_qty"]) for x in keep), "OVER_ROWS": len(over),
                "OVER_QTY": sum(_f(x["alloc_qty"]) for x in over),
                "MAJ_CATS": len({x["maj_cat"] for x in keep}), "ITEMS": sorted({x["maj_cat"] or "NO MAJ_CAT" for x in keep})}

    def prepare(self, conn, payload: Dict[str, Any], user: str, scope) -> Dict[str, Any]:
        """The rows checked exactly as /manual-upload checks them (nothing written): a data error, or a row over the
        check when include_over is off, refuses the whole send with the rows."""
        from app.services import manual_pend_check as mpc
        from app.services.approvals.requests import Refused
        rows = payload.get("rows") or []
        if not rows:
            raise Refused("No rows to send.")
        include_over = bool(payload.get("include_over"))
        res = mpc.check_manual_rows(conn, rows, default_alloc_type=payload.get("default_alloc_type"))
        bad = [x for x in res["lines"] if x["status"] != "OK" and not (include_over and x["can_approve"])]
        if bad:
            fix = [x for x in bad if not x["can_approve"]]
            what = (f"{len(fix):,} row(s) have a data error to correct" if fix else
                    f"{len(bad):,} row(s) no longer pass the stock / MAJ_CAT need check")
            raise Refused(f"{what} — nothing sent. Press Check again to see why.",
                          [{"where": f"row {x['row']}", "error": x["error_text"]} for x in bad[:200]])
        by_mc: Dict[str, List[list]] = {}
        for x in res["lines"]:
            why = "" if x["status"] == "OK" else f"{','.join(x['errors'])}|{x['error_text']}"[:400]
            by_mc.setdefault(x["maj_cat"] or "NO MAJ_CAT", []).append(
                [x["row"], x["src_rdc"], x["st_cd"], x["article_number"], x["stock_type"], _f(x["alloc_qty"]),
                 (x["remarks"] or "")[:300], why])
        token = uuid.uuid4().hex[:10]
        lines = []
        for mc in sorted(by_mc):
            rs = by_mc[mc]
            parts = [rs[i:i + LINE_ROWS] for i in range(0, len(rs), LINE_ROWS)]
            for k, part in enumerate(parts, 1):
                lines.append({"KEY": f"{token}:{mc}:{k}", "ITEM": mc,
                              "DATA": {"MAJ_CAT": mc, "PART": k if len(parts) > 1 else None, "R": part}})
        facts = self.facts_of([x["DATA"] for x in lines], [x["ITEM"] for x in lines])
        f = str(payload.get("file_name") or "").strip()
        title = (f"{facts['ROWS']:,} row(s) · {facts['QTY']:,.0f} pcs"
                 + (f" · {facts['OVER_ROWS']:,} over the check" if facts["OVER_ROWS"] else "")
                 + f" · {'/'.join(facts['SCOPES'])}" + (f" · {f}" if f else ""))
        return {"LINES": lines, "FACTS": facts, "TITLE": title[:400],
                "SUMMARY": {"ROWS": facts["ROWS"], "QTY": round(facts["QTY"]), "OVER_ROWS": facts["OVER_ROWS"],
                            "OVER_QTY": round(facts["OVER_QTY"]), "TYPES": facts["SCOPES"],
                            "MAJ_CATS": facts["MAJ_CATS"], "FILE": f or None}}

    def payload_of(self, lines: List[Dict[str, Any]], req: Dict[str, Any]) -> Dict[str, Any]:
        """Resend: the same rows; rows over the check may go again (the approver decides), the check runs again."""
        import json
        summ = req.get("SUMMARY")
        summ = json.loads(summ) if isinstance(summ, str) and summ else (summ or {})
        return {"rows": [as_payload_row(r) for r in rows_of(lines)], "include_over": True,
                "remarks": req.get("REMARKS") or "", "source": req.get("SOURCE") or "PAGE", "file_name": summ.get("FILE")}

    @staticmethod
    def session_of(req: Dict[str, Any], lines: List[Dict[str, Any]]) -> str:
        from app.core.ist_time import now_ist
        first = min((int(x["ID"]) for x in lines if x.get("ID") is not None), default=0)
        return f"MANUAL-{now_ist().strftime('%Y%m%d')}-REQ{int(req['REQ_ID'])}-{first}"[:100]

    def maker_may_approve(self, req: Dict[str, Any]) -> bool:
        from app.services.approvals import people as ap
        p = self.person(req.get("CREATED_BY") or "", req.get("CREATED_MOBILE") or "")
        return bool(p and p["ACTIVE"] and (p["CAN_APPROVE"] or ap.is_admin(p.get("ROLES") or [])))

    def write(self, conn, req: Dict[str, Any], lines: List[Dict[str, Any]], approved_by: str) -> Dict[str, Any]:
        """Check these rows again, then insert them + MSA / grid delta + one MANUAL operations-log row, all in the
        engine's transaction (nothing commits here). ValueError = nothing written."""
        from app.services import manual_pend_check as mpc
        from app.services import pend_alc_service as pas
        from app.services.sz1_approve_service import NoCommit, assert_txn_alive

        def alive():
            try:
                assert_txn_alive(conn)
            except RuntimeError as e:          # a doomed transaction: nothing is written (the engine rolls back)
                raise ValueError(str(e))
        rid = int(req["REQ_ID"])
        rows = [as_payload_row(r) for r in rows_of(lines)]
        if not rows:
            raise ValueError("no rows in these lines")
        sid = self.session_of(req, lines)
        if not mpc.take_lock(conn):
            raise ValueError("another manual upload is being saved — try again in a minute")
        try:
            chk = mpc.check_manual_rows(conn, rows)
            bad = [x for x in chk["lines"] if x["status"] != "OK" and not x["can_approve"]]
            if bad:
                raise ValueError(f"{len(bad):,} row(s) have a data error now — e.g. row {bad[0]['row']}: "
                                 f"{bad[0]['error_text']}")
            over = [x for x in chk["lines"] if x["status"] != "OK"]
            if over and req.get("DIRECT") and not self.maker_may_approve(req):
                raise ValueError(f"{len(over):,} row(s) are over the stock / MAJ_CAT need check and nobody approved "
                                 f"them — this upload is written without an approver ({req['DIRECT']}), and its maker "
                                 f"has no 'Approve without correction'. Send them for approval (Settings › Approvals: a "
                                 f"'Rows over the check' row above the No approval row), or correct them")
            out_rows = []
            for r, ln in zip(rows, chk["lines"]):
                own = str(r.get("remarks") or "").strip()
                tag = f"REQ-{rid}" + (f" APPROVED AS IS ({mpc.approve_note(ln['errors'])})" if ln["status"] != "OK" else "")
                out_rows.append({**r, "src_rdc": ln["src_rdc"], "rdc": ln["src_rdc"], "article_number": ln["article_number"],
                                 "st_cd": ln["st_cd"], "maj_cat": ln["maj_cat"] or None,
                                 "gen_art_number": ln["gen_art_number"] or None, "clr": ln["clr"] or None,
                                 "alloc_type": ln["stock_type"], "alloc_qty": _f(ln["alloc_qty"]),
                                 "remarks": (tag + (f": {own}" if own else ""))[:500]})
            nc = NoCommit(conn)
            res = pas.write_manual_pend_alc(nc, out_rows, session_id=sid)
            alive()
            qty = sum(r["alloc_qty"] for r in out_rows)
            reasons: Dict[str, int] = {}
            for x in over:
                for e in x["errors"]:
                    reasons[e] = reasons.get(e, 0) + 1
            pas.log_operation(nc, op_type="MANUAL", op_key=sid,
                              payload={"session_id": sid, "inserted_ids": res["inserted_ids"], "req_id": rid,
                                       "approved_by": approved_by, "over_rows": len(over),
                                       "article_rdc_pairs": [{"rdc": r["src_rdc"], "article_number": r["article_number"]}
                                                             for r in out_rows]},
                              summary=(f"Manual Entry REQ-{rid} — {approved_by}"
                                       + (f"; {len(over):,} row(s) approved as they are" if over else "")),
                              rows_affected=res["inserted"], qty_total=qty, created_by=req.get("CREATED_BY"))
            alive()
        finally:
            mpc.release_lock(conn)
        return {"inserted": res["inserted"], "qty": qty, "over": len(over), "over_reasons": reasons_text(reasons),
                "session_id": sid, "RESULT": sid, "delta_error": (res.get("msa_adjusted") or {}).get("error")}

    def written_text(self, out: Dict[str, Any]) -> str:
        if not out.get("inserted"):
            return "nothing saved"
        return (f"{out['inserted']:,} row(s) / {_f(out.get('qty')):,.0f} pcs saved to pending (session {out.get('session_id')})"
                + (f", {out['over']:,} of them over the check approved as they are ({out.get('over_reasons')})"
                   if out.get("over") else ""))

    # ── how a line reads (one per MAJ_CAT, or a part of a big one) ──
    def line_columns(self) -> List[Dict[str, Any]]:
        return [{"key": "MAJ_CAT", "label": "MAJ_CAT"}, {"key": "ROWS", "label": "ROWS", "align": "right"},
                {"key": "PCS", "label": "PCS", "align": "right"},
                {"key": "OVER_ROWS", "label": "OVER THE CHECK (ROWS)", "align": "right"},
                {"key": "OVER_PCS", "label": "OVER THE CHECK (PCS)", "align": "right"},
                {"key": "WHY_OVER", "label": "WHY OVER"}, {"key": "STORES", "label": "STORES", "align": "right"},
                {"key": "SRC_RDC", "label": "SRC_RDC"}, {"key": "TYPE", "label": "TYPE"}]

    def line_view(self, data: Dict[str, Any]) -> Dict[str, Any]:
        rs = data.get("R") or []
        over = [r for r in rs if r[R_WHY]]
        reasons: Dict[str, int] = {}
        for r in over:
            for e in str(r[R_WHY]).split("|", 1)[0].split(","):
                if e:
                    reasons[e] = reasons.get(e, 0) + 1
        mc = data.get("MAJ_CAT") or ""
        return {"MAJ_CAT": mc + (f" (part {data['PART']})" if data.get("PART") else ""), "ROWS": len(rs),
                "PCS": round(sum(_f(r[R_QTY]) for r in rs)), "OVER_ROWS": len(over),
                "OVER_PCS": round(sum(_f(r[R_QTY]) for r in over)), "WHY_OVER": reasons_text(reasons) if over else "",
                "STORES": len({r[R_ST] for r in rs}), "SRC_RDC": ", ".join(sorted({str(r[R_SRC]) for r in rs})),
                "TYPE": ", ".join(sorted({str(r[R_TYPE] or "FRESH") for r in rs}))}
