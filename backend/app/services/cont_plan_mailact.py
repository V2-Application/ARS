"""
CONT% Plan — decide a request from the e-mail (services/cont_plan.py, cont_plan_notify.py).

Every approver of the level a request waits for gets their own mail with a personal link. The
link opens a small page outside the app (no login): the request, the comparison of today's plan
with the request's, and Approve / Return / Reject. The decision is a button on that page (a POST),
never the link itself — mail scanners open links on their own and must not approve anything.

The link carries a signed token (HMAC-SHA256 with the app's secret): request, level, the
approver's mobile, when the request was submitted, and an expiry (TTL_DAYS). It works only while
the request still waits for that level of that submission, and only for that person: at the click
the person is checked again exactly as in the app (cont_plan_people.why_not — active, the Approve
right, a data scope covering every plan, not the maker — and named at the level). Then
cont_plan.decide runs as that person, so the log, the history and the mails to the maker and the
next level are the same as a decision made in the app (the log comment says it came by e-mail).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Dict, Optional, Tuple

from app.services import cont_plan as cp
from app.services import cont_plan_people as cpp

TTL_DAYS = 7
PATH = "/api/v1/cont-plan/mail/decide"


class BadLink(ValueError):
    """The link cannot be used (tampered, expired, or the request moved on). done = it needs nothing
    any more because someone decided it (the page says who, in green)."""

    def __init__(self, msg: str, done: bool = False):
        super().__init__(msg)
        self.done = done


def _secret() -> bytes:
    """The installation's own key (APP_ENC_KEY in backend/.env, made once) — not the JWT secret,
    whose default is a placeholder in the source."""
    from app.core.crypto import _load_or_create_key
    return b"cont-plan-mail:" + _load_or_create_key()


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _stamp(submitted_at) -> str:
    return submitted_at.strftime("%Y%m%d%H%M%S%f") if submitted_at is not None else ""


def make_token(req_id: int, level: int, mobile: str, submitted_at, now: Optional[float] = None) -> str:
    body = json.dumps({"r": int(req_id), "l": int(level), "m": cpp.mobile_key(mobile), "s": _stamp(submitted_at),
                       "x": int((now or time.time()) + TTL_DAYS * 86400)}, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(_secret(), body, hashlib.sha256).digest()
    return f"{_b64(body)}.{_b64(sig)}"


def read_token(token: str, now: Optional[float] = None) -> Dict[str, Any]:
    """{r, l, m, s, x} of a genuine, unexpired token; BadLink otherwise."""
    try:
        b, s = str(token or "").split(".", 1)
        body, sig = _unb64(b), _unb64(s)
    except Exception:
        raise BadLink("This link is not complete — open it from the e-mail again.")
    if not hmac.compare_digest(sig, hmac.new(_secret(), body, hashlib.sha256).digest()):
        raise BadLink("This link is not genuine.")
    t = json.loads(body.decode("utf-8"))
    if int(t["x"]) < (now or time.time()):
        raise BadLink(f"This link has expired (links last {TTL_DAYS} days) — open the request in ARS.")
    return t


def link(base: str, req_id: int, level: int, mobile: str, submitted_at) -> str:
    return f"{base}{PATH}?t={make_token(req_id, level, mobile, submitted_at)}" if base else ""


def check(conn, t: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """(request, its waiting level, the person) when the token's person may decide it now; BadLink
    with the reason otherwise."""
    try:
        r = cp._req(conn, t["r"])
    except ValueError:
        raise BadLink(f"Request {t['r']} no longer exists.")
    lvl = cp.next_level(r)
    if not lvl:                                         # decided: say by whom and when (the link is inactive)
        dec = cp.decided(conn, r)
        if dec:
            raise BadLink(f"REQ-{r['REQ_ID']} {r['GRID']}: {dec['TEXT']} on {dec['AT']}"
                          + (f" — {dec['COMMENT']}" if dec["ACTION"] in ("RETURN", "REJECT") and dec.get("COMMENT") else "")
                          + ". Nothing to do.", done=True)
        raise BadLink(f"REQ-{r['REQ_ID']} is {r['STATUS'].lower()} — it is not waiting for approval any more.", done=True)
    if _stamp(r["SUBMITTED_AT"]) != t["s"]:
        raise BadLink(f"REQ-{r['REQ_ID']} was submitted again since this mail — use the newest mail.")
    if int(lvl["LEVEL"]) != int(t["l"]):
        raise BadLink(f"REQ-{r['REQ_ID']} has moved on to level {lvl['LEVEL']} ({lvl['NAME']}) — this link was for level {t['l']}.")
    p = cpp.people([t["m"]]).get(t["m"])
    plans = [(s, m) for s, m in conn.execute(cp.text(f"SELECT DISTINCT ST_CD, MAJ_CAT FROM [{cp.LINE}] WHERE REQ_ID = :r"),
                                             {"r": r["REQ_ID"]}).fetchall()]
    why = cpp.why_not(p, plans, r["CREATED_BY"])
    if why:
        raise BadLink(f"You cannot decide REQ-{r['REQ_ID']}: {why}.")
    ok, why = cp.may_decide(conn, r, p["USERNAME"], p["ROLES"], p["MOBILE"])
    if not ok:
        raise BadLink(why, done="nothing to do" in why or why.startswith("You approved your part"))
    return r, lvl, p


def decide(engine, token: str, action: str, comment: str = "") -> Dict[str, Any]:
    """Approve / return / reject from the mail's page, as the token's person (checked again now).
    Return / reject need a comment, as in the app; the log comment says it came by e-mail."""
    action, comment = str(action or "").upper(), str(comment or "").strip()
    if action not in ("APPROVE", "RETURN", "REJECT"):
        raise ValueError("Pick Approve, Return or Reject.")
    if action != "APPROVE" and not comment:
        raise ValueError("Say why in the comment — the maker reads it.")
    t = read_token(token)
    with engine.connect() as conn:
        _, _, p = check(conn, t)
    out = cp.decide(engine, p["USERNAME"], p["NAME"] or p["USERNAME"], p["ROLES"], int(t["r"]), action,
                    "by e-mail" + (f": {comment}" if comment else ""), p["MOBILE"])
    return {**out, "BY_LABEL": cpp.label(p)}


# ── the review page (plain HTML, outside the app) ────────────────────────────
_CSS = ("body{font-family:Segoe UI,Arial,sans-serif;font-size:13px;color:#1f2937;background:#f3f4f6;margin:0}"
        ".box{max-width:980px;margin:16px auto;background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:16px 20px}"
        "h1{font-size:17px;margin:0 0 4px}.muted{color:#6b7280}.bad{color:#b91c1c}.ok{color:#047857}"
        "textarea{width:100%;box-sizing:border-box;min-height:56px;border:1px solid #d1d5db;border-radius:4px;padding:6px;font:inherit}"
        "button{padding:8px 16px;border-radius:4px;border:1px solid transparent;font-weight:600;font-size:13px;cursor:pointer;margin-right:6px}"
        ".ap{background:#059669;color:#fff}.rt{background:#fff;color:#92400e;border-color:#fcd34d}"
        ".rj{background:#fff;color:#b91c1c;border-color:#fca5a5}a.btn{display:inline-block;padding:7px 14px;border-radius:4px;"
        "border:1px solid #c7d2fe;color:#4f46e5;text-decoration:none;font-weight:600}"
        "@media(max-width:640px){.box{margin:0;border-radius:0}table{font-size:11px}}")


def _html(title: str, inner: str) -> str:
    import html as h
    return (f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<meta name='referrer' content='no-referrer'><title>{h.escape(title)}</title><style>{_CSS}</style></head>"
            f"<body><div class='box'>{inner}</div></body></html>")


def _open_link(req_id: int) -> str:
    import html as h
    from app.services import cont_plan_notify as notify
    base = notify.base_url()
    return f"<a class='btn' href='{h.escape(base)}/reports/cont-plan?tab=approve&req={int(req_id)}'>Open in ARS</a>" if base else ""


def page(engine, token: str) -> Tuple[str, str, int]:
    """(title, html, status) of the review page a mail link opens: the request, the comparison, and
    the Approve / Return / Reject form — or why the link cannot be used."""
    import html as h
    from app.services import cont_plan_notify as notify
    try:
        t = read_token(token)
        with engine.connect() as conn:
            r, lvl, p = check(conn, t)
            d = notify.detail_of(conn, r["REQ_ID"])     # a big request without its plans (2026-12-15)
    except BadLink as e:
        req = None
        try:
            req = read_token(token)["r"]
        except BadLink:
            pass
        if e.done:                                      # someone decided: who and when, nothing to do
            return "Nothing to do", _html("CONT% Plan", f"<h1 class='ok'>&#10003; Nothing to do</h1><p>{h.escape(str(e))}</p>"
                                          + (_open_link(req) if req else "")), 200
        return "Link cannot be used", _html("CONT% Plan", f"<h1>This link cannot be used</h1><p class='bad'>{h.escape(str(e))}</p>"
                                            + (_open_link(req) if req else "")), 410
    rows = [("Request", f"REQ-{d['REQ_ID']} · {d['GRID']} · {d['PLANS']} plan(s), {d['STORES']} store(s)"
                        f"{' + CO (national)' if d.get('HAS_CO') else ''}, {d['MAJ_CATS']} MAJ_CAT"),
            ("Made by", d.get("CREATED_NAME") or d["CREATED_BY"]),
            ("Kind", "For good" if d.get("KIND") != cp.DATED else f"Dated: {d.get('VALID_FROM')} → {d.get('VALID_TO') or 'no end (stays)'}"),
            ("Remarks", d.get("REMARKS") or ""),
            ("Your level", f"Level {lvl['LEVEL']} — {lvl['NAME']}"),
            ("You", cpp.label(p))]
    view = notify.Comparison(engine, d)
    every = view.plans
    part = every if cpp.is_admin(p.get("ROLES") or []) else cpp.part(p, every)
    whole = len(part) >= len(every)
    if not whole:                                        # the level is split by data scope: show this person's part
        rows.append(("Your part", f"{cpp.part_text(part)} of {len(every)} — the other approvers of the level approve the rest"))
    stale = d.get("out_of_date") or 0
    inner = (f"<h1>REQ-{d['REQ_ID']} {h.escape(d['GRID'])} — waiting for your approval</h1>"
             f"<p class='muted'>Check what changes, then approve, return it to the maker, or reject it.</p>"
             "<table cellpadding='4'>" + "".join(f"<tr><td class='muted'>{h.escape(k)}</td><td>{h.escape(str(v))}</td></tr>" for k, v in rows)
             + "</table>" + view.table(None if whole else part, limit=500)
             + (f"<p class='bad'><b>{stale} plan(s) changed in the table since the request was made</b> — approving the last "
                f"level will be refused; return it so the maker updates it.</p>" if stale else "")
             + f"<form method='post' style='margin-top:14px'><input type='hidden' name='t' value='{h.escape(token)}'>"
             "<label class='muted'>Comment (needed to return or reject)</label><textarea name='comment' maxlength='900'></textarea>"
             "<p><button class='ap' name='action' value='APPROVE'>Approve</button>"
             "<button class='rt' name='action' value='RETURN'>Return to the maker</button>"
             "<button class='rj' name='action' value='REJECT'>Reject</button></p></form>"
             f"<p>{_open_link(d['REQ_ID'])}</p><p class='muted' style='font-size:11px'>This page is only for {h.escape(cpp.label(p))}. "
             f"Your decision is logged as yours, the same as in ARS.</p>")
    return f"REQ-{d['REQ_ID']} — review", _html(f"REQ-{d['REQ_ID']} — CONT% Plan", inner), 200


def decide_page(engine, token: str, action: str, comment: str) -> Tuple[str, str, int]:
    """(title, html, status) after a button of the review page: what happened, or why not."""
    import html as h
    try:
        d = decide(engine, token, action, comment)
    except (BadLink, PermissionError, ValueError) as e:     # cont_plan.OutOfDate is a ValueError
        if isinstance(e, BadLink) and e.done:            # someone decided it meanwhile
            return "Nothing to do", _html("CONT% Plan", f"<h1 class='ok'>&#10003; Nothing to do</h1><p>{h.escape(str(e))}</p>"), 200
        back = f"<p><a class='btn' href='?t={h.escape(token)}'>Back to the request</a></p>"
        return "Not done", _html("CONT% Plan", f"<h1>Not done</h1><p class='bad'>{h.escape(str(e))}</p>{back}"), 400
    a = d.get("applied") or {}
    what = {"APPROVE": "approved", "RETURN": "returned to the maker", "REJECT": "rejected"}[str(action).upper()]
    if a:
        what = (f"approved and applied — {a.get('values')} value(s) of {a.get('plans')} plan(s) written" if "scheduled" not in a
                else f"approved — dated change from {a.get('from')} to {a.get('to') or 'no end'}")
    elif d.get("STATUS") == "PARKED" and d.get("NEXT_LEVEL") and int(d["NEXT_LEVEL"]["LEVEL"]) == int(read_token(token)["l"]):
        rest = ", ".join(f"{x['LABEL']} ({x['PART']})" for x in d.get("PARTS") or [] if not x["DONE"])
        what = f"— your part approved; {d.get('PLANS_LEFT', '')} plan(s) wait for {rest or 'the other approvers'}"
    elif d.get("STATUS") == "PARKED" and d.get("NEXT_LEVEL"):
        what += f" — now waiting for level {d['NEXT_LEVEL']['LEVEL']} ({d['NEXT_LEVEL']['NAME']})"
    from app.services.approvals import engines
    pool = any(engines.everyone_at_once(x) for x in d.get("LEVELS") or [])
    told = ("The maker and the other approvers get an e-mail" if pool
            else "The maker gets an e-mail" if d.get("STATUS") != "PARKED" or "your part" in what
            else "The maker and the next level get an e-mail")
    inner = (f"<h1 class='ok'>REQ-{d['REQ_ID']} {h.escape(d['GRID'])} {h.escape(what)}</h1>"
             f"<p>By {h.escape(d['BY_LABEL'])}. {told} and see it in ARS.</p><p>{_open_link(d['REQ_ID'])}</p>")
    return f"REQ-{d['REQ_ID']} {what}", _html(f"REQ-{d['REQ_ID']} — CONT% Plan", inner), 200
