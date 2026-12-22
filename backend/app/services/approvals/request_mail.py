"""
Approvals — the e-mails of the shared request store (approvals/requests.py) and the review page their
links open (the shared page of approvals/mail.py hands the token to the module's connector, which calls
page / decide_page here). Sent after the commit, from a background thread; logged in ARS_APPROVAL_NOTIFY.

    SUBMIT / RESUBMIT / NEXT_LEVEL   each approver of the entry the request waits at: an own mail — the lines of
                                     their part (and an Excel), a personal review link; the maker: an info mail
    APPROVE_PART / APPLY / RETURN / REJECT
                                     the maker and the other approvers so far: who decided, at what time
    WITHDRAW                         the approvers (their links stop working), cc the maker
    TOP_DIRECT                       every active Admin / Super Admin: a top-level approver wrote a change
The lines read as the module shows them (connector.line_columns / line_view).
"""
from __future__ import annotations

import html
import io
from typing import Any, Dict, Iterable, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.core.ist_time import now_ist
from app.services.approvals import mail as amail
from app.services.approvals import requests as rq
from app.services.approvals.people import ADMIN_ROLES, label, mobile_key

SYNC = False                     # tests: send inline instead of in a thread
TITLE = {"SUBMIT": "waiting for your approval", "RESUBMIT": "resent by the maker — waiting for your approval",
         "NEXT_LEVEL": "approved at one level — waiting for the next level", "APPROVE_PART": "part approved — the rest waits",
         "APPLY": "approved and written", "RETURN": "returned to the maker", "REJECT": "rejected",
         "WITHDRAW": "withdrawn by the maker", "TOP_DIRECT": "written without approval by the top-level approver"}
OWN_MAILS = ("SUBMIT", "RESUBMIT", "NEXT_LEVEL")
COMPARE_LINES = 80
BadLink = amail.BadLink


def emit(engine, c, events: List[Dict[str, Any]]) -> None:
    amail.queue(f"approvals-{c.KEY.lower()}", engine, events, lambda eng, ev: _one(eng, c, ev), SYNC,
                "approvals", c.KEY)


def deliver(to: List[str], cc: List[str], subject: str, body: str,
            attachments: Optional[List[Tuple[str, bytes]]] = None) -> Tuple[str, Optional[str]]:
    """(SENT / FAILED / NOT_SENT, why) — Settings › Email. Tests and review servers replace this."""
    return amail.deliver(to, cc, subject, body, attachments)


def app_link(c, req_id: int, tab: str = "approve") -> str:
    base = amail.base_url()
    return f"{base}{c.LINK}?tab={tab}&req={int(req_id)}" if base else ""


# ── who ──────────────────────────────────────────────────────────────────────
def _people_of(c, aps: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    return c.people([a["MOBILE"] for a in aps if a.get("MOBILE")])


def waiting_people(c, d: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return _people_of(c, (a for a in d.get("approvers") or [] if a.get("WAITING")))


def audience(c, ev: Dict[str, Any], d: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any], Optional[str]]:
    e = ev["EVENT"]
    maker = c.people_by(usernames=[d["CREATED_BY"]])
    if e == "TOP_DIRECT":
        admins = {k: p for k, p in c.people_by(roles=sorted(ADMIN_ROLES)).items()
                  if p["ACTIVE"] and p["USERNAME"].lower() != d["CREATED_BY"].lower()}
        return admins, {}, None if admins else "no active admin to tell"
    seen = _people_of(c, (a for a in d.get("approvers") or [] if a.get("WAITING") or a.get("DONE_STEP")))
    deciders = {mobile_key(x.get("BY_MOBILE")) for x in d.get("log") or [] if x["ACTION"] in ("APPROVE", "RETURN", "REJECT")}
    others = {m: p for m, p in seen.items() if m != ev.get("BY_MOBILE") and (e != "APPROVE_PART" or m not in deciders)}
    if e == "WITHDRAW":
        return others, maker, None
    if e in OWN_MAILS:
        return {}, maker, None
    return maker, {m: p for m, p in others.items() if p["USERNAME"].lower() != d["CREATED_BY"].lower()}, None


# ── what ─────────────────────────────────────────────────────────────────────
def _rows(d: Dict[str, Any], only: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    keep = {m.upper() for m in only} if only is not None else None
    return [x for x in d["lines"] if keep is None or str(x["ITEM"]).upper() in keep]


def compare_html(d: Dict[str, Any], only: Optional[Iterable[str]] = None, limit: int = COMPARE_LINES) -> str:
    esc = html.escape
    rows = _rows(d, only)
    cols = d.get("columns") or []
    th = "padding:4px 8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;font-size:12px"
    td = "padding:3px 8px;border:1px solid #e5e7eb;font-size:12px"
    head = (f"<p style='margin:12px 0 4px'><b>What changes</b> — {len(rows)} line(s) on "
            f"{len({x['ITEM'] for x in rows})} {esc(d.get('ITEM_NAME') or 'item(s)')}</p>")
    body = "".join("<tr>" + "".join(f"<td style='{td}'>{esc('' if x.get(col['key']) is None else str(x.get(col['key'])))}</td>"
                                    for col in cols) + "</tr>" for x in rows[:limit])
    more = (f"<p style='color:#6b7280;font-size:12px;margin:4px 0'>… and {len(rows) - limit} more — "
            f"{amail.rest_text(len(rows), 'line')}.</p>") if len(rows) > limit else ""
    return (head + "<table style='border-collapse:collapse'><tr>" + "".join(f"<th style='{th}'>{esc(col['label'])}</th>" for col in cols)
            + "</tr>" + body + "</table>" + more)


def compare_xlsx(d: Dict[str, Any], only: Optional[Iterable[str]] = None) -> bytes:
    from openpyxl import Workbook
    cols = d.get("columns") or []
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Lines")
    ws.append([col["label"] for col in cols] + ["WRITTEN"])
    for x in _rows(d, only):
        ws.append([x.get(col["key"]) for col in cols] + ["yes" if x.get("WRITTEN") else ""])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def compose(c, ev: Dict[str, Any], d: Dict[str, Any], note: Optional[str] = None, decide_link: str = "",
            reader: Optional[Dict[str, Any]] = None, part: Optional[List[str]] = None) -> Tuple[str, str]:
    e = ev["EVENT"]
    what = TITLE.get(e, e.lower())
    direct = e == "APPLY" and bool(ev.get("DIRECT"))
    if e == "RESUBMIT":
        what = f"resent (round {d.get('ROUND')}) — waiting for {'your ' if decide_link else ''}approval"
    elif e == "NEXT_LEVEL":
        step = f"step {d.get('STEP')} of {d.get('STEPS')}" if d.get("STEPS") else "the next level"
        what = (f"approved at the level before — waiting for your approval ({step})" if decide_link
                else f"approved by {ev.get('BY')} — waiting for {step}")
    elif e == "SUBMIT" and not decide_link:
        what = "submitted — waiting for approval"
    elif direct:
        what = f"written — no approval needed ({str(ev.get('COMMENT') or '').split(' — ')[0]})"
    elif e == "TOP_DIRECT":
        what = f"{what}: {ev.get('BY')}"
    elif e in ("APPLY", "RETURN", "REJECT", "APPROVE_PART") and ev.get("BY"):
        wrote = e == "APPROVE_PART" and (ev.get("INFO") or {}).get("ITEMS")
        verb = {"APPLY": "approved", "RETURN": "returned", "REJECT": "rejected",
                "APPROVE_PART": "part approved and written" if wrote else "part approved"}[e]
        what = f"{verb} by {ev['BY']}" + (" — written" if e == "APPLY" else "")
    subject = f"[ARS {c.NAME}] REQ-{d['REQ_ID']} — {what}"
    esc = html.escape
    rows = [("Request", f"REQ-{d['REQ_ID']} · {d.get('TITLE') or ''}"),
            ("Made by", d.get("CREATED_NAME") or d["CREATED_BY"]), ("Submitted", d.get("SUBMITTED_AT"))]
    if d.get("SET_TEXT") or d.get("ENGINE_NAME"):
        rows.append(("Approval", " · ".join(x for x in (f"set {d['SET_TEXT']}" if d.get("SET_TEXT") else None,
                                                        d.get("ENGINE_NAME"), d.get("RULE")) if x)))
    if e == "RESUBMIT" and d.get("RETURNED_BY"):
        rows.append(("Returned by", f"{d['RETURNED_BY']} on {d.get('RETURNED_AT')}: {d.get('RETURN_COMMENT') or ''}"))
    if ev.get("BY") and e not in ("SUBMIT", "RESUBMIT"):
        rows.append(("By", f"{ev['BY']} at {now_ist().strftime('%d-%m-%Y %H:%M')} IST"))
    if part is not None and len(part) < len(d["MCS"]):
        rows.append(("Your part", f"{c.part_text(part)} of {len(d['MCS'])} — the other approvers approve the rest"))
    if e == "APPROVE_PART" and ev.get("INFO"):
        info0 = ev["INFO"]
        rows.append(("Still waiting", (c.part_text(info0["left"]) if info0.get("left") else "")
                     + (f" — {', '.join(info0['levels'])}" if info0.get("levels") else "")))
    if d.get("WAITING_FOR") and d.get("STATUS") == "PARKED":
        rows.append(("Waiting for", d["WAITING_FOR"]))
    if note:
        rows.append(("Note", note))
    if d.get("REMARKS"):
        rows.append(("Remarks", d["REMARKS"]))
    if ev.get("COMMENT"):
        rows.append(("Maker's reply" if e == "RESUBMIT" else "Comment", ev["COMMENT"]))
    info = ev.get("INFO") or {}
    if e in ("APPLY", "APPROVE_PART") and info.get("ITEMS"):
        rows.append(("Written", f"{', '.join(info['ITEMS'])}: {c.written_text(info)}"))
    btn = ("display:inline-block;padding:8px 16px;border-radius:4px;text-decoration:none;font-weight:600;"
           "background:{bg};color:{fg};border:1px solid {bd}")
    url = app_link(c, d["REQ_ID"], "approve" if e in OWN_MAILS and decide_link else "mine")
    if decide_link:
        link = (f"<p style='margin:16px 0 4px'><a href='{esc(decide_link)}' style='{btn.format(bg='#059669', fg='#ffffff', bd='#059669')}'>"
                f"Review and approve REQ-{d['REQ_ID']}</a>"
                + (f" &nbsp; <a href='{esc(url)}' style='{btn.format(bg='#ffffff', fg='#4f46e5', bd='#c7d2fe')}'>Open in ARS</a>" if url else "")
                + f"</p><p style='color:#6b7280;font-size:11px;margin:0'>No login needed. The link is only for "
                f"{esc(label(reader) if reader else 'you')}, lasts {amail.TTL_DAYS} days and works while REQ-{d['REQ_ID']} "
                f"waits for you. Do not forward this mail.</p>")
    else:
        link = (f"<p style='margin-top:16px'><a href='{esc(url)}' style='{btn.format(bg='#4f46e5', fg='#ffffff', bd='#4f46e5')}'>"
                f"Open REQ-{d['REQ_ID']} in ARS</a></p>" if url else f"<p>Open ARS › {esc(c.NAME)} › request REQ-{d['REQ_ID']}.</p>")
    body = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:13px;color:#1f2937'>"
            f"<p style='font-size:15px'><b>{esc(c.NAME)} REQ-{d['REQ_ID']}</b> — {esc(what)}</p>"
            "<table cellpadding='4' style='border-collapse:collapse'>"
            + "".join(f"<tr><td style='color:#6b7280;vertical-align:top'>{esc(k)}</td><td>{esc(str(v))}</td></tr>" for k, v in rows)
            + f"</table>{compare_html(d, part)}{link}"
            f"<p style='color:#9ca3af;font-size:11px'>Sent by ARS after every {esc(c.NAME)} approval step.</p></div>")
    return subject, body


# ── sending ──────────────────────────────────────────────────────────────────
def _log_mail(engine, ev: Dict[str, Any], subject: str, to: List[str], cc: List[str], status: str, err: Optional[str]) -> None:
    with engine.begin() as conn:
        rq.ensure_tables(conn)
        conn.execute(text(f"INSERT INTO [{rq.NOTIFY}] (REQ_ID, EVENT, SUBJECT, TO_LIST, CC_LIST, STATUS, ERROR, AT) "
                          f"VALUES (:r, :e, :s, :t, :c, :st, :er, :at)"),
                     {"r": ev["REQ_ID"], "e": ev["EVENT"], "s": subject[:400], "t": ", ".join(to) or None,
                      "c": ", ".join(cc) or None, "st": status, "er": (err or None) and err[:400],
                      "at": now_ist().replace(microsecond=0)})
    logger.info(f"[approvals] e-mail {ev['EVENT']} REQ-{ev['REQ_ID']} to {', '.join(to) or '-'}: {status}{' — ' + err if err else ''}")


def _one(engine, c, ev: Dict[str, Any]) -> None:
    with engine.connect() as conn:
        d = rq.request_detail(conn, c, ev["REQ_ID"])
        submitted = rq._req(conn, ev["REQ_ID"])["SUBMITTED_AT"]
    if ev["EVENT"] in OWN_MAILS:
        made: Dict[Any, Any] = {}                       # the Excel of each part, once however many approvers share it
        for m, p in sorted(waiting_people(c, d).items()):
            why = c.why_not(p, d["MCS"], d["CREATED_BY"])
            if why:
                _log_mail(engine, ev, f"REQ-{d['REQ_ID']}", [], [], "NOT_SENT", why)
                continue
            mine = c.part(p, d["MCS"])
            part = None if len(mine) >= len(d["MCS"]) else mine
            att = amail.excel_once(made, part, len(_rows(d, part)), f"REQ-{d['REQ_ID']}_{c.KEY.lower()}"
                                   f"{'' if part is None else '_your_part'}.xlsx", lambda: compare_xlsx(d, part))
            subject, body = compose(c, ev, d, None, amail.review_link(c.KEY, d["REQ_ID"], m, submitted), p, mine)
            if not p.get("EMAIL"):
                _log_mail(engine, ev, subject, [], [], "NOT_SENT", f"{label(p)} has no e-mail address")
                continue
            _log_mail(engine, ev, subject, [p["EMAIL"]], [], *deliver([p["EMAIL"]], [], subject, body, att))
    to_u, cc_u, note = audience(c, ev, d)
    to = sorted({p["EMAIL"] for p in to_u.values() if p.get("EMAIL")})
    cc = sorted({p["EMAIL"] for p in cc_u.values() if p.get("EMAIL")} - set(to))
    if ev["EVENT"] in OWN_MAILS:                        # the maker's info mail
        to, cc = cc, []
    if not to and not cc:
        if ev["EVENT"] not in OWN_MAILS or note:
            _log_mail(engine, ev, f"REQ-{d['REQ_ID']} {ev['EVENT']}", [], [], "NOT_SENT", note or "nobody to tell has an e-mail address")
        return
    subject, body = compose(c, ev, d, note)
    if not to:
        to, cc = cc, []
    _log_mail(engine, ev, subject, to, cc, *deliver(to, cc, subject, body))


# ── the review page (drawn for the shared page of approvals/mail.py) ─────────
def check(conn, c, t: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(request, person) when the token's person may decide it now; BadLink with the reason otherwise."""
    try:
        r = rq._req(conn, t["r"], c)
    except ValueError:
        raise BadLink(f"Request {t['r']} no longer exists.")
    if r["STATUS"] != "PARKED":
        _, why, _ = rq.can_decide(c, r, [], "", [], "", None)
        raise BadLink(why, done=True)
    if amail.stamp(r["SUBMITTED_AT"]) != t["s"]:
        raise BadLink(f"REQ-{r['REQ_ID']} was sent again since this mail (resent or re-routed) — use the newest mail.")
    p = c.people([t["m"]]).get(t["m"])
    if not p:
        raise BadLink("No ARS user has the mobile number of this link any more.")
    ok, why, _ = rq.may_decide(conn, c, r, p["USERNAME"], p["ROLES"], p["MOBILE"])
    if not ok:
        raise BadLink(why, done="approved already" in why)
    return r, p


def page(engine, c, t: Dict[str, Any], token: str) -> Tuple[str, str, int]:
    esc = html.escape
    try:
        with engine.connect() as conn:
            r, p = check(conn, c, t)
            d = rq.request_detail(conn, c, r["REQ_ID"], p["USERNAME"], p["ROLES"], p["MOBILE"])
    except BadLink as e:
        cls, head = ("ok", "Nothing to do") if e.done else ("bad", "This link cannot be used")
        return "Link cannot be used", amail.page_html(c.NAME, f"<h1>{head}</h1><p class='{cls}'>{esc(str(e))}</p>"
                                                      + amail.open_button(app_link(c, t["r"]))), 200 if e.done else 410
    mine = c.part(p, d["MCS"])
    rows = [("Request", f"REQ-{d['REQ_ID']} · {d.get('TITLE') or ''}"), ("Made by", d.get("CREATED_NAME") or d["CREATED_BY"]),
            ("Remarks", d.get("REMARKS") or ""),
            ("Approval", " · ".join(x for x in (f"set {d['SET_TEXT']}" if d.get("SET_TEXT") else None, d.get("ENGINE_NAME")) if x)),
            ("Waiting for", d.get("WAITING_FOR") or ""), ("You", label(p)), ("Your part now", d.get("YOUR_PART") or "")]
    if d["APPROVED_BY"]:
        rows.append(("Approved so far", "; ".join(f"{x['BY']}: {x['PART']} ({x['AT']})" for x in d["APPROVED_BY"])))
    inner = (f"<h1>{esc(c.NAME)} REQ-{d['REQ_ID']} — waiting for your approval</h1>"
             "<p class='muted'>Check what changes, then approve, return it to the maker, or reject it.</p>"
             "<table cellpadding='4'>" + "".join(f"<tr><td class='muted'>{esc(k)}</td><td>{esc(str(v))}</td></tr>" for k, v in rows if v)
             + "</table>" + compare_html(d, None if len(mine) >= len(d["MCS"]) else mine, limit=1000)
             + amail.decide_form(token)
             + f"<p>{amail.open_button(app_link(c, d['REQ_ID']))}</p><p class='muted' style='font-size:11px'>This page is only for "
             f"{esc(label(p))}. Your decision is logged as yours, the same as in ARS.</p>")
    return f"REQ-{d['REQ_ID']} — review", amail.page_html(f"REQ-{d['REQ_ID']} — {c.NAME}", inner), 200


def decide_page(engine, c, t: Dict[str, Any], token: str, action: str, comment: str) -> Tuple[str, str, int]:
    esc = html.escape
    action, comment = str(action or "").upper(), str(comment or "").strip()
    try:
        if action not in ("APPROVE", "RETURN", "REJECT"):
            raise ValueError("Pick Approve, Return or Reject.")
        if action != "APPROVE" and not comment:
            raise ValueError("Say why in the comment — the maker reads it.")
        with engine.connect() as conn:
            _, p = check(conn, c, t)
        d = rq.decide(engine, c, p["USERNAME"], p["NAME"] or p["USERNAME"], p["ROLES"], int(t["r"]), action,
                      "by e-mail" + (f": {comment}" if comment else ""), p["MOBILE"])
    except BadLink as e:
        cls, head = ("ok", "Nothing to do") if e.done else ("bad", "Not done")
        return "Not done", amail.page_html(c.NAME, f"<h1>{head}</h1><p class='{cls}'>{esc(str(e))}</p>"), 200 if e.done else 400
    except (PermissionError, ValueError) as e:
        back = f"<p><a class='btn' href='?t={esc(token)}'>Back to the request</a></p>"
        return "Not done", amail.page_html(c.NAME, f"<h1>Not done</h1><p class='bad'>{esc(str(e))}</p>{back}"), 400
    a = d.get("applied")
    if a and d.get("STATUS") == "APPLIED":
        what = "approved and written"
    elif a:
        what = f"— your part approved and written ({', '.join(a.get('ITEMS') or [])}); {c.part_text(a.get('LEFT') or [])} waits"
    elif d.get("STATUS") == "PARKED" and action == "APPROVE":
        what = "— approved; " + (f"it waits for {d['WAITING_FOR']}" if d.get("WAITING_FOR") else "the rest waits")
    else:
        what = {"RETURN": "returned to the maker", "REJECT": "rejected"}.get(action, "done")
    inner = (f"<h1 class='ok'>{esc(c.NAME)} REQ-{d['REQ_ID']} {esc(what)}</h1>"
             f"<p>By {esc(label(p))}. The maker and the other approvers get an e-mail and see it in ARS.</p>"
             f"<p>{amail.open_button(app_link(c, d['REQ_ID']))}</p>")
    return f"REQ-{d['REQ_ID']} {what}", amail.page_html(f"REQ-{d['REQ_ID']} — {c.NAME}", inner), 200
