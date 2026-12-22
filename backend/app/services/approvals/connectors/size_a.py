"""
Master › Size A Articles on the approval engine — every save (add, set period / reactivate, remove; page or
upload) is a request in the engine's own tables (approvals/requests.py). Lines = one per VAR_ART (KEY: one
open request per VAR_ART), ITEM = its MAJ_CAT (each approver approves the MAJ_CATs of their data scope; a
MAJ_CAT is written as soon as its engine needs nothing more). A row's SCOPE = the kind of change it holds
for (Add VAR_ARTs / Set period or reactivate / Remove VAR_ARTs — a request with several kinds matches a row
of any of them); conditions: Any change, more VAR_ARTs than N, MSA free stock added more than N pcs.
The checks and the write are services/sz_a_var_art.plan_save / save_changes (as the maker, with who approved
it in the history: REQ_ID, APPROVED_BY).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.services.approvals.connector import RequestConnector

KINDS = {"ADD": "Add VAR_ARTs", "PERIOD": "Set period / reactivate", "REMOVE": "Remove VAR_ARTs"}
WHAT = {"ADD": "Add", "CHANGE": "Set period", "REACTIVATE": "Reactivate", "REMOVE": "Remove"}


def _d(v) -> Optional[str]:
    return v.isoformat() if hasattr(v, "isoformat") else (str(v)[:10] if v else None)


def period_text(f, t, till) -> str:
    end = []
    if t:
        end.append(f"to {t}")
    if till:
        end.append("till stock end")
    return f"{f or 'now'} → " + (" or ".join(end) if end else "no end")


class SizeA(RequestConnector):
    KEY = "SIZE_A"
    NAME = "Size A Articles"
    PAGE = "PAGE_SZ_A_VAR_ART"
    APPROVE_CODE = "PAGE_SZ_A_VAR_ART.APPROVE"
    LINK = "/master/size-a-var-art"
    SCOPE_LABEL = "Change"
    SCOPE_ANY = "Every change"

    # ── rows ──
    def conditions(self) -> List[Dict[str, Any]]:
        return [{"KEY": "ALWAYS", "LABEL": "Any change", "THRESHOLD": None},
                {"KEY": "VAR_ARTS_GT", "LABEL": "More VAR_ARTs than", "THRESHOLD": "VAR_ARTs",
                 "FACT": "VAR_ARTS", "KIND": "number", "TEST": "VAR_ARTs"},
                {"KEY": "STOCK_GT", "LABEL": "MSA free stock added more than", "THRESHOLD": "pcs",
                 "FACT": "STOCK", "KIND": "number", "TEST": "MSA free stock added (pcs)"}]

    def scopes(self, conn) -> Optional[List[str]]:
        return list(KINDS)

    def scope_text(self, value: str) -> str:
        return KINDS.get(str(value or "").upper(), value)

    def when_text(self, row: Dict[str, Any]) -> str:
        txt = super().when_text(row)
        sc = str(row.get("SCOPE") or "*")
        return txt if sc == "*" else txt.replace(f"{self.SCOPE_LABEL} {row['SCOPE']}", KINDS.get(sc.upper(), sc), 1)

    def holds(self, when, threshold, facts: Dict[str, Any]) -> bool:
        w, th = str(when or "ALWAYS").upper(), float(threshold or 0)
        return (w == "ALWAYS" or (w == "VAR_ARTS_GT" and int(facts.get("VAR_ARTS") or 0) > th)
                or (w == "STOCK_GT" and float(facts.get("STOCK") or 0) > th))

    def sample_facts(self, form: Dict[str, Any]) -> Dict[str, Any]:
        kind = str(form.get("SCOPE") or "").strip().upper()
        return {"SCOPES": [kind] if kind else [], "VAR_ARTS": int(form.get("VAR_ARTS") or 1),
                "STOCK": float(form.get("STOCK") or 0), "MAJ_CATS": 1}

    # ── what a request means ──
    def rights(self, payload: Dict[str, Any]) -> List[str]:
        return ((["UPLOAD"] if str(payload.get("source") or "").upper() == "UPLOAD" else [])
                + (["CREATE"] if payload.get("add") else []) + (["DELETE"] if payload.get("remove") else [])
                + (["EDIT"] if payload.get("update") or (payload.get("add") and payload.get("update_existing")) else []))

    def facts_of(self, datas: List[Dict[str, Any]], items: List[str]) -> Dict[str, Any]:
        acts = {d.get("ACTION") for d in datas}
        return {"SCOPES": sorted({"ADD"} & acts | ({"PERIOD"} if acts & {"CHANGE", "REACTIVATE"} else set())
                                 | ({"REMOVE"} if "REMOVE" in acts else set())),
                "VAR_ARTS": len(datas), "MAJ_CATS": len(set(items)),
                "STOCK": sum(float(d.get("FNL_Q") or 0) for d in datas if d.get("ACTION") in ("ADD", "REACTIVATE"))}

    def prepare(self, conn, payload: Dict[str, Any], user: str, scope) -> Dict[str, Any]:
        from app.services import sz_a_var_art as sza
        from app.services.approvals.requests import Refused
        try:
            plan = sza.plan_save(conn, payload.get("add") or [], payload.get("remove") or [], payload.get("remarks") or "",
                                 scope, payload.get("period"), payload.get("update") or [],
                                 bool(payload.get("update_existing")), payload.get("source") or "PAGE")
        except sza.SaveErrors as e:
            raise Refused(str(e), e.errors)
        master, msa, cur = plan["master"], plan["msa"], plan["cur"]
        lines = []
        for n, act, rmk, per in plan["todo"] + [(n, "REMOVE", plan["remarks"][:1000], None) for n in plan["to_remove"]]:
            m, s, c0 = master.get(n) or {}, msa.get(n) or {}, cur.get(n) or {}
            f, t, till = per if per else (None, None, False)
            mc = m.get("MAJ_CAT") or c0.get("MAJ_CAT")
            was = period_text(_d(c0.get("FROM_DATE")), _d(c0.get("TO_DATE")), c0.get("TILL")) if c0 else None
            if c0 and c0.get("STATUS") == "ENDED":
                was = f"ended — {was}"
            lines.append({"KEY": str(n), "ITEM": mc or "NO MAJ_CAT", "DATA": {
                "VAR_ART": str(n), "ACTION": act, "MAJ_CAT": mc,
                "GEN_ART": str(m["GEN_ART_NUMBER"]) if m.get("GEN_ART_NUMBER") is not None else None,
                "CLR": m.get("CLR"), "SZ": m.get("SZ"), "FNL_Q": s.get("FNL_Q") or 0, "STK": s.get("STK") or 0,
                "FROM_DATE": _d(f), "TO_DATE": _d(t), "TILL_STOCK_END": bool(till), "REMARKS": rmk, "WAS": was}})
        datas = [x["DATA"] for x in lines]
        facts = self.facts_of(datas, [x["ITEM"] for x in lines])
        counts = {a: sum(1 for d in datas if d["ACTION"] == a) for a in WHAT}
        title = " · ".join(f"{v} {WHAT[a].lower()}" for a, v in counts.items() if v) or "nothing"
        if facts["STOCK"]:
            title += f" (MSA free stock {facts['STOCK']:,.0f} pcs)"
        return {"LINES": lines, "FACTS": facts, "TITLE": title,
                "SUMMARY": {**counts, "UNCHANGED": plan["unchanged"], "STOCK": round(facts["STOCK"])}}

    def payload_of(self, lines: List[Dict[str, Any]], req: Dict[str, Any]) -> Dict[str, Any]:
        add, update, remove = [], [], []
        for x in lines:
            d = x["DATA"]
            one = {"var_art": d["VAR_ART"], "from_date": d.get("FROM_DATE"), "to_date": d.get("TO_DATE"),
                   "till_stock_end": bool(d.get("TILL_STOCK_END")), "remarks": d.get("REMARKS")}
            if d["ACTION"] == "ADD":
                add.append(one)
            elif d["ACTION"] in ("CHANGE", "REACTIVATE"):
                update.append(one)
            else:
                remove.append(d["VAR_ART"])
        return {"add": add, "update": update, "remove": remove, "update_existing": True,
                "remarks": req.get("REMARKS") or "", "source": req.get("SOURCE") or "PAGE"}

    def write(self, conn, req: Dict[str, Any], lines: List[Dict[str, Any]], approved_by: str) -> Dict[str, Any]:
        from app.services import sz_a_var_art as sza
        p = self.payload_of(lines, req)
        try:
            out = sza.save_changes(None, p["add"], p["remove"], p["remarks"], req["CREATED_BY"], req.get("CREATED_NAME"),
                                   source=p["source"], scope=None, update=p["update"], update_existing=True, conn=conn,
                                   approved_by=approved_by, req_id=req["REQ_ID"])
        except sza.SaveErrors as e:
            raise ValueError("; ".join(f"{x.get('where')}: {x.get('error')}" for x in e.errors[:5])
                             + (f" (+{len(e.errors) - 5} more)" if len(e.errors) > 5 else ""))
        return {**out, "RESULT": out.get("change_id")}

    def written_text(self, out: Dict[str, Any]) -> str:
        bits = [f"{out['added']} added" if out.get("added") else None,
                f"{out['changed']} period changed" if out.get("changed") else None,
                f"{out['reactivated']} reactivated" if out.get("reactivated") else None,
                f"{out['removed']} removed" if out.get("removed") else None,
                f"{out['unchanged']} unchanged" if out.get("unchanged") else None]
        return ", ".join(b for b in bits if b) or "nothing changed"

    def line_columns(self) -> List[Dict[str, Any]]:
        return [{"key": "VAR_ART", "label": "VAR_ART"}, {"key": "CHANGE", "label": "CHANGE"},
                {"key": "MAJ_CAT", "label": "MAJ_CAT"}, {"key": "GEN_ART", "label": "GEN_ART"},
                {"key": "CLR", "label": "CLR"}, {"key": "SZ", "label": "SZ"},
                {"key": "PERIOD", "label": "NEW PERIOD"}, {"key": "WAS", "label": "NOW ON THE LIST"},
                {"key": "MSA_FNL_Q", "label": "MSA FREE STOCK", "align": "right"}, {"key": "REMARKS", "label": "REMARKS"}]

    def line_view(self, data: Dict[str, Any]) -> Dict[str, Any]:
        act = data.get("ACTION")
        return {"VAR_ART": data.get("VAR_ART"), "CHANGE": WHAT.get(act, act), "MAJ_CAT": data.get("MAJ_CAT"),
                "GEN_ART": data.get("GEN_ART"), "CLR": data.get("CLR"), "SZ": data.get("SZ"),
                "PERIOD": None if act == "REMOVE" else period_text(data.get("FROM_DATE"), data.get("TO_DATE"), data.get("TILL_STOCK_END")),
                "WAS": data.get("WAS") or ("not listed" if act == "ADD" else None),
                "MSA_FNL_Q": round(float(data.get("FNL_Q") or 0)), "REMARKS": data.get("REMARKS")}
