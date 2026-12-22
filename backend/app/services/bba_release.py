"""
BIN2BIN ALC — the pure rules of Step 5 (approve and release): no database, so
tests/test_bba_release.py can prove them. bba_approve_service does the SQL and
calls these for every decision it makes in Python.

    parse_bins          a pasted / sent list of bin codes → clean, unique, in order
    unknown_bins        which of them are not bins of the session
    classify_change     pack content vs the latest LQUA, per bin → None | EMPTY | IN_MOTION | QTY | CONTENT
    walk_key            warehouse walking order of a bin code (aisle → bay → level → position, numbers as numbers)
    transfer_lines      aligned article rows → one line per bin in walking order + the article lines
    clean_reason        the reason a person gives for releasing a lock
    verdict             checks → ok / block titles / warn titles

Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §9 → frontend/public/docs/manual/bin2bin_alc.md §J.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from app.services.bba_keys import clean_code

# AP_BIN_CHANGED reasons, in the order they are decided (first match wins)
CHANGE_WORDS = {
    "EMPTY": "no stock in the bin any more (picked, moved or emptied)",
    "IN_MOTION": "a putaway or pick is open on the bin",
    "QTY": "the bin's total changed",
    "CONTENT": "same total, different articles or quantities",
}
_RUN = re.compile(r"\d+|\D+")


def parse_bins(value: Any) -> List[str]:
    """Bin codes from a list or pasted text (commas, spaces, new lines):
    upper case, trimmed, '…0.0' Excel noise removed, duplicates dropped, order kept."""
    if value is None:
        return []
    items: Iterable[Any] = value if isinstance(value, (list, tuple, set)) else re.split(r"[,;\s]+", str(value))
    out: Dict[str, None] = {}
    for x in items:
        c = clean_code(x)
        if c:
            out[c] = None
    return list(out)


def unknown_bins(asked: Sequence[str], known: Iterable[str]) -> List[str]:
    have = set(known)
    return [b for b in asked if b not in have]


def classify_change(pack_qty: float, now_qty: float, diff_rows: int, motion: bool) -> Optional[str]:
    """One bin: pack_qty = units the session sends (the pack's content), now_qty =
    units the latest LQUA shows in it, diff_rows = bin × article rows whose quantity
    differs (an article on one side only counts too), motion = an open putaway / pick.
    None = unchanged, else the reason (CHANGE_WORDS)."""
    if (now_qty or 0) <= 0:
        return "EMPTY"
    if motion:
        return "IN_MOTION"
    if round(float(pack_qty or 0)) != round(float(now_qty or 0)):
        return "QTY"
    if diff_rows:
        return "CONTENT"
    return None


def walk_key(code: Any) -> Tuple:
    """Natural order of a bin code: 'J4-1305-D5' → J, 4, 1305, D, 5 — numbers compare
    as numbers, so A2-0101 < A2-0102 < A10-0101. Separators are ignored."""
    parts = []
    for run in _RUN.findall(str(code or "").upper()):
        if run.isdigit():
            parts.append((0, int(run), ""))
        else:
            word = re.sub(r"[^A-Z]", "", run)
            if word:
                parts.append((1, 0, word))
    return tuple(parts)


def _num(v: Any) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def transfer_lines(rows: Sequence[Dict[str, Any]], excluded: Iterable[str] = (),
                   lock_status: Optional[Dict[str, str]] = None) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Aligned article rows (BIN, BIN_RDC, LGPLA, ST_CD, ST_NM, ST_RDC, CROSS_RDC, ART,
    MAJ_CAT, SZ, QTY, EXCESS, REQ_CONSUMED, CONT_PERCENT, THRESHOLD_USED …) → (bins, articles).

    bins: one line per bin — the bin moves whole — in walking order (BIN_RDC, then
    walk_key(LGPLA)), numbered WALK_SEQ 1… per warehouse. articles: the bin's article
    lines in the same order (for the STO). Excluded bins are left out of both."""
    skip = set(excluded or ())
    lock_status = lock_status or {}
    bins: Dict[str, Dict[str, Any]] = {}
    arts: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        b = str(r["BIN"])
        if b in skip:
            continue
        x = bins.get(b)
        if x is None:
            rdc = str(r.get("BIN_RDC") or "")
            lgpla = r.get("LGPLA") or (b[len(rdc) + 1:] if rdc and b.startswith(rdc + "-") else b)
            x = bins[b] = {"BIN_RDC": rdc, "BIN": b, "LGPLA": lgpla, "ST_CD": r.get("ST_CD"), "ST_NM": r.get("ST_NM"),
                           "ST_RDC": r.get("ST_RDC"), "CROSS_RDC": int(bool(r.get("CROSS_RDC"))), "UNITS": 0, "ARTICLES": 0,
                           "_cats": set(), "EXCESS": 0, "REQ_CONSUMED": 0, "CONT_PERCENT": r.get("CONT_PERCENT"),
                           "THRESHOLD_USED": r.get("THRESHOLD_USED"), "LOCK_STATUS": lock_status.get(b)}
            arts[b] = []
        x["UNITS"] += int(round(_num(r.get("QTY"))))
        x["ARTICLES"] += 1
        x["EXCESS"] += int(round(_num(r.get("EXCESS"))))
        x["REQ_CONSUMED"] += int(round(_num(r.get("REQ_CONSUMED"))))
        if r.get("MAJ_CAT"):
            x["_cats"].add(r["MAJ_CAT"])
        arts[b].append({"BIN": b, "ART": r.get("ART"), "MAJ_CAT": r.get("MAJ_CAT"), "SZ": r.get("SZ"),
                        "GEN_ART_NUMBER": r.get("GEN_ART_NUMBER"), "CLR": r.get("CLR"), "QTY": int(round(_num(r.get("QTY"))))})
    order = sorted(bins.values(), key=lambda x: (x["BIN_RDC"], walk_key(x["LGPLA"]), x["BIN"]))
    out_bins: List[Dict[str, Any]] = []
    out_arts: List[Dict[str, Any]] = []
    seq: Dict[str, int] = {}
    for x in order:
        seq[x["BIN_RDC"]] = seq.get(x["BIN_RDC"], 0) + 1
        cats = sorted(x.pop("_cats"))
        line = {"WALK_SEQ": seq[x["BIN_RDC"]], **x, "CATEGORIES": len(cats), "TOP_CATEGORIES": ", ".join(cats[:5])}
        out_bins.append(line)
        for a in sorted(arts[x["BIN"]], key=lambda a: (str(a["MAJ_CAT"] or ""), str(a["SZ"] or ""), str(a["ART"] or ""))):
            out_arts.append({"WALK_SEQ": line["WALK_SEQ"], "BIN_RDC": x["BIN_RDC"], "LGPLA": x["LGPLA"], "ST_CD": x["ST_CD"], **a})
    return out_bins, out_arts


def clean_reason(reason: Any) -> str:
    s = " ".join(str(reason or "").split())
    if len(s) < 3:
        raise ValueError("Say why the lock is released (a few words) — it is kept on the lock.")
    return s[:200]


def verdict(checks: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    block = [c["title"] for c in checks if c.get("level") == "block"]
    warn = [c["title"] for c in checks if c.get("level") == "warn"]
    return {"ok": not block, "block": block, "warn": warn}
