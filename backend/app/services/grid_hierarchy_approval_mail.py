"""
Reports › Grid Hierarchy approvals — the e-mails of every step and the review page their links open
(grid_hierarchy_approval.py), on the approval engine's shared mail pieces (services/approvals/mail.py:
signed link, review page, sending).

Sent after the change is committed, from a background thread (a mail problem never stops a change);
every mail is logged in ARS_GRID_HIER_NOTIFY (SENT / FAILED / NOT_SENT with why). SMTP = Settings › Email,
only with a server and "Enable Notifications" ticked.

    SUBMIT        each approver of the entry the request waits at (Settings › Approvals: set + engine):
                  an own mail — the cells of their part (and an Excel), a personal review link; the maker:
                  an info mail. A re-route by an admin sends it again to the new approvers.
    RESUBMIT      the same, for a returned request the maker sent again (round N, with their reply and the
                  return it answers); the links of earlier rounds stop working
    NEXT_LEVEL    Step by step: a level is done — the next level's approvers get their own mails, the maker
                  an info mail
    APPROVE_PART  the maker and the other approvers: part approved (and written) by X (mobile) at …, what waits
    APPLY / RETURN / REJECT
                  the maker and the other approvers: approved / returned / rejected by X (mobile) at …;
                  their links stop working and show who decided
    WITHDRAW      the approvers (their links stop working), cc the maker
    TOP_DIRECT    every active Admin / Super Admin: a top-level approver wrote a change without approval
The review page (no login, GET /api/v1/approvals/mail/decide?t=…): the request, the cells, Approve / Return /
Reject — the decision is a button (POST), never the link itself (mail scanners open links). The token names
the module (GRID_HIER), the request, the approver's mobile, the submission and an expiry; at the click the
person is checked again exactly as in the app, then grid_hierarchy_approval.decide runs as them.
"""
from __future__ import annotations

import html
from typing import Any, Dict, Iterable, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.core.ist_time import now_ist
from app.services import grid_hierarchy_approval as gha
from app.services.approvals import mail as amail

SYNC = False                     # tests: send inline instead of in a thread
TTL_DAYS = amail.TTL_DAYS
APP = "/reports/grid-hierarchy"
TITLE = {"SUBMIT": "waiting for your approval", "RESUBMIT": "resent by the maker — waiting for your approval",
         "NEXT_LEVEL": "approved at one level — waiting for the next level",
         "APPROVE_PART": "part approved — the rest waits",
         "APPLY": "approved and written", "RETURN": "returned to the maker", "REJECT": "rejected",
         "WITHDRAW": "withdrawn by the maker", "TOP_DIRECT": "written without approval by the top-level approver"}
OWN_MAILS = ("SUBMIT", "RESUBMIT", "NEXT_LEVEL")     # each waiting approver gets an own mail with a link
COMPARE_LINES = 80
BadLink = amail.BadLink


def emit(engine, events: List[Dict[str, Any]]) -> None:
    """Queue the e-mails of a committed transaction."""
    amail.queue("grid-hier-approval", engine, events, _one, SYNC, "grid_hier")


# ── links ────────────────────────────────────────────────────────────────────
def base_url() -> str:
    """Settings › Email app_url, else the address users open ARS on (remembered from the page's calls)."""
    return amail.base_url()


def app_link(req_id: int, tab: str = "approve") -> str:
    base = base_url()
    return f"{base}{APP}?tab={tab}&req={int(req_id)}" if base else ""


def make_token(req_id: int, mobile: str, submitted_at, now: Optional[float] = None) -> str:
    return amail.make_token(gha.MODULE, req_id, mobile, submitted_at, now=now)


def read_token(token: str, now: Optional[float] = None) -> Dict[str, Any]:
    """{k, r, m, s, x} of a genuine, unexpired Grid Hierarchy token; BadLink otherwise."""
    t = amail.read(token, now=now)
    if t.get("k") != gha.MODULE:
        raise BadLink("This link is not for a Grid Hierarchy request.")
    return t


def review_link(req_id: int, mobile: str, submitted_at) -> str:
    return amail.review_link(gha.MODULE, req_id, mobile, submitted_at)


def check(conn, t: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(request, person) when the token's person may decide it now; BadLink with the reason otherwise —
    "approved and written by X on …" (done: nothing to do) when it is decided (the link is dead)."""
    try:
        r = gha._req(conn, t["r"])
    except ValueError:
        raise BadLink(f"Request {t['r']} no longer exists.")
    if r["STATUS"] != "PARKED":
        ok, why, _ = gha.can_decide(r, [], "", [], "", None)
        raise BadLink(why, done=True)
    if amail.stamp(r["SUBMITTED_AT"]) != t["s"]:
        raise BadLink(f"REQ-{r['REQ_ID']} was sent again since this mail (resent or re-routed) — use the newest mail.")
    p = gha.people([t["m"]]).get(t["m"])
    if not p:
        raise BadLink("No ARS user has the mobile number of this link any more.")
    ok, why, _ = gha.may_decide(conn, r, p["USERNAME"], p["ROLES"], p["MOBILE"])
    if not ok:
        raise BadLink(why, done="approved already" in why)
    return r, p


def decide(engine, t: Dict[str, Any], action: str, comment: str = "") -> Dict[str, Any]:
    """Approve / return / reject from the review page, as the token's person (checked again now)."""
    action, comment = str(action or "").upper(), str(comment or "").strip()
    if action not in ("APPROVE", "RETURN", "REJECT"):
        raise ValueError("Pick Approve, Return or Reject.")
    if action != "APPROVE" and not comment:
        raise ValueError("Say why in the comment — the maker reads it.")
    with engine.connect() as conn:
        _, p = check(conn, t)
    out = gha.decide(engine, p["USERNAME"], p["NAME"] or p["USERNAME"], p["ROLES"], int(t["r"]), action,
                     "by e-mail" + (f": {comment}" if comment else ""), p["MOBILE"])
    return {**out, "BY_LABEL": gha.label(p)}


# ── who ──────────────────────────────────────────────────────────────────────
def _people_of(aps: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    return gha.people([a["MOBILE"] for a in aps if a.get("MOBILE")])


def waiting_people(d: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """The approvers of the entry the request waits at now."""
    return _people_of(a for a in d.get("approvers") or [] if a.get("WAITING"))


def audience(ev: Dict[str, Any], d: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any], Optional[str]]:
    """(to, cc, note) as {key: person}; SUBMIT's approvers get own mails (handled by _one)."""
    e = ev["EVENT"]
    maker = gha.people(usernames=[d["CREATED_BY"]])
    if e == "TOP_DIRECT":
        admins = {k: p for k, p in gha.people(roles=sorted(gha.ADMIN_ROLES)).items() if p["ACTIVE"]
                  and p["USERNAME"].lower() != d["CREATED_BY"].lower()}
        return admins, {}, None if admins else "no active admin to tell"
    seen = _people_of(a for a in d.get("approvers") or [] if a.get("WAITING") or a.get("DONE_STEP"))  # up to this level
    deciders = {gha.mobile_key(x.get("BY_MOBILE")) for x in d.get("log") or [] if x["ACTION"] in ("APPROVE", "RETURN", "REJECT")}
    others = {m: p for m, p in seen.items() if m != ev.get("BY_MOBILE") and (e != "APPROVE_PART" or m not in deciders)}
    if e == "WITHDRAW":
        return others, maker, None
    if e in OWN_MAILS:                                  # the approvers got their own mails; the maker an info one
        return {}, maker, None
    return maker, {m: p for m, p in others.items() if p["USERNAME"].lower() != d["CREATED_BY"].lower()}, None


# ── what ─────────────────────────────────────────────────────────────────────
def _when(c: Dict[str, Any]) -> str:
    return f"{c['VALID_FROM']} → " + ("continue (no end)" if c["NO_END"] else str(c["VALID_TO"]))


def compare_html(d: Dict[str, Any], only: Optional[Iterable[str]] = None, limit: int = COMPARE_LINES) -> str:
    esc = html.escape
    keep = {m.upper() for m in only} if only is not None else None
    rows = [c for c in d["cells"] if keep is None or c["MAJ_CAT"].upper() in keep]
    stale = sum(1 for c in rows if c["OUT_OF_DATE"])
    head = (f"<p style='margin:12px 0 4px'><b>What changes</b> — {len(rows)} cell(s) on "
            f"{len({c['MAJ_CAT'] for c in rows})} MAJ_CAT(s)"
            + (f"; <span style='color:#b91c1c'><b>{stale} changed since</b> — return it to the maker</span>" if stale else "") + "</p>")
    th = "padding:4px 8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:left;font-size:12px"
    td = "padding:3px 8px;border:1px solid #e5e7eb;font-size:12px"
    cols = ["MAJ_CAT", "Column", "Today", "New", "When"]
    body = "".join(
        "<tr>" + "".join(f"<td style='{td}'>{v}</td>" for v in (
            esc(c["MAJ_CAT"]), esc(c["COLUMN"]), esc(str(c["NOW"] if c["NOW"] is not None else "blank")),
            f"<b style='color:#b45309'>{esc(str(c['NEW']))}</b>", esc(_when(c)))) + "</tr>" for c in rows[:limit])
    more = (f"<p style='color:#6b7280;font-size:12px;margin:4px 0'>… and {len(rows) - limit} more — "
            f"{amail.rest_text(len(rows), 'cell')}.</p>") if len(rows) > limit else ""
    return (head + "<table style='border-collapse:collapse'><tr>" + "".join(f"<th style='{th}'>{c}</th>" for c in cols)
            + "</tr>" + body + "</table>" + more)


def compare_xlsx(d: Dict[str, Any], only: Optional[Iterable[str]] = None) -> bytes:
    import io
    from openpyxl import Workbook
    keep = {m.upper() for m in only} if only is not None else None
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Cells")
    ws.append(["MAJ_CAT", "COLUMN", "MAKER SAW", "TODAY", "NEW", "FROM", "TO", "CONTINUE", "OUT OF DATE", "REMARKS"])
    for c in d["cells"]:
        if keep is None or c["MAJ_CAT"].upper() in keep:
            ws.append([c["MAJ_CAT"], c["COLUMN"], c["OLD"], c["NOW"], c["NEW"], c["VALID_FROM"], c["VALID_TO"],
                       "Y" if c["NO_END"] else "", "yes" if c["OUT_OF_DATE"] else "", c["REMARKS"] or d.get("REMARKS")])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def compose(ev: Dict[str, Any], d: Dict[str, Any], note: Optional[str] = None, decide_link: str = "",
            reader: Optional[Dict[str, Any]] = None, part: Optional[List[str]] = None) -> Tuple[str, str]:
    e = ev["EVENT"]
    what = TITLE.get(e, e.lower())
    direct = e == "APPLY" and str(ev.get("COMMENT") or "").startswith("made by")
    if e == "RESUBMIT":
        what = (f"resent (round {d.get('ROUND')}) — waiting for your approval" if decide_link
                else f"resent (round {d.get('ROUND')}) — waiting for approval")
    elif e == "NEXT_LEVEL":
        step = f"step {d.get('STEP')} of {d.get('STEPS')}" if d.get("STEPS") else "the next level"
        what = (f"approved at the level before — waiting for your approval ({step})" if decide_link
                else f"approved by {ev.get('BY')} — waiting for {step}")
    elif e == "SUBMIT" and not decide_link:              # the maker's own copy
        what = "submitted — waiting for approval"
    elif direct:
        what = f"written — no approval needed ({str(ev['COMMENT']).split(' — ')[0]})"
    elif e == "TOP_DIRECT":
        what = f"{what}: {ev.get('BY')}"
    elif e in ("APPLY", "RETURN", "REJECT", "APPROVE_PART") and ev.get("BY"):
        wrote = e == "APPROVE_PART" and (ev.get("INFO") or {}).get("cells") is not None
        verb = {"APPLY": "approved", "RETURN": "returned", "REJECT": "rejected",
                "APPROVE_PART": "part approved and written" if wrote else "part approved"}[e]
        what = f"{verb} by {ev['BY']}" + (" — written to Grid Hierarchy" if e == "APPLY" else "")
    subject = f"[ARS Grid Hierarchy] REQ-{d['REQ_ID']} — {what}"
    esc = html.escape
    rows = [("Request", f"REQ-{d['REQ_ID']} · {d['CELLS']} cell(s) on {d['MAJ_CATS']} MAJ_CAT(s) · {d.get('COLUMNS') or ''}"),
            ("Made by", d.get("CREATED_NAME") or d["CREATED_BY"]), ("Submitted", d.get("SUBMITTED_AT"))]
    if e == "RESUBMIT" and d.get("RETURNED_BY"):
        rows.append(("Returned by", f"{d['RETURNED_BY']} on {d.get('RETURNED_AT')}: {d.get('RETURN_COMMENT') or ''}"))
    if d.get("SET_TEXT") or d.get("ENGINE_NAME"):
        rows.append(("Approval", " · ".join(x for x in (f"set {d['SET_TEXT']}" if d.get("SET_TEXT") else None,
                                                        d.get("ENGINE_NAME"), d.get("RULE")) if x)))
    if ev.get("BY") and e not in ("SUBMIT", "RESUBMIT"):
        rows.append(("By", f"{ev['BY']} at {now_ist().strftime('%d-%m-%Y %H:%M')} IST"))
    if part is not None and len(part) < len(d["MCS"]):
        rows.append(("Your part", f"{gha.part_text(part)} of {len(d['MCS'])} — the other approvers approve the rest"))
    if e == "APPROVE_PART" and ev.get("INFO"):
        info0 = ev["INFO"]
        rows.append(("Still waiting", (gha.part_text(info0["left"]) if info0.get("left") else "")
                     + (f" — {', '.join(info0['levels'])}" if info0.get("levels") else "")))
    if d.get("WAITING_FOR") and d.get("STATUS") == "PARKED":
        rows.append(("Waiting for", d["WAITING_FOR"]))
    if d.get("WHY"):
        rows.append(("Who approves", "; ".join(d["WHY"])))
    if note:
        rows.append(("Note", note))
    if d.get("REMARKS"):
        rows.append(("Remarks", d["REMARKS"]))
    if ev.get("COMMENT"):
        rows.append(("Maker's reply" if e == "RESUBMIT" else "Comment", ev["COMMENT"]))
    info = ev.get("INFO") or {}
    if e in ("APPLY", "APPROVE_PART") and info.get("cells") is not None:
        rows.append(("Written", (f"{', '.join(info['MCS'])}: " if info.get("MCS") and e == "APPROVE_PART" else "")
                     + (gha._written_text(info) or "nothing changed")))
    btn = ("display:inline-block;padding:8px 16px;border-radius:4px;text-decoration:none;font-weight:600;"
           "background:{bg};color:{fg};border:1px solid {bd}")
    url = app_link(d["REQ_ID"], "approve" if e in OWN_MAILS and decide_link else "mine")
    if decide_link:
        link = (f"<p style='margin:16px 0 4px'><a href='{esc(decide_link)}' style='{btn.format(bg='#059669', fg='#ffffff', bd='#059669')}'>"
                f"Review and approve REQ-{d['REQ_ID']}</a>"
                + (f" &nbsp; <a href='{esc(url)}' style='{btn.format(bg='#ffffff', fg='#4f46e5', bd='#c7d2fe')}'>Open in ARS</a>" if url else "")
                + f"</p><p style='color:#6b7280;font-size:11px;margin:0'>No login needed. The link is only for "
                f"{esc(gha.label(reader) if reader else 'you')}, lasts {TTL_DAYS} days and works while REQ-{d['REQ_ID']} "
                f"waits for you. Do not forward this mail.</p>")
    else:
        link = (f"<p style='margin-top:16px'><a href='{esc(url)}' style='{btn.format(bg='#4f46e5', fg='#ffffff', bd='#4f46e5')}'>"
                f"Open REQ-{d['REQ_ID']} in ARS</a></p>" if url else
                f"<p>Open ARS › Reports › Grid Hierarchy › request REQ-{d['REQ_ID']}.</p>")
    body = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:13px;color:#1f2937'>"
            f"<p style='font-size:15px'><b>Grid Hierarchy REQ-{d['REQ_ID']}</b> — {esc(what)}</p>"
            "<table cellpadding='4' style='border-collapse:collapse'>"
            + "".join(f"<tr><td style='color:#6b7280;vertical-align:top'>{esc(k)}</td><td>{esc(str(v))}</td></tr>" for k, v in rows)
            + f"</table>{compare_html(d, part)}{link}"
            "<p style='color:#9ca3af;font-size:11px'>Sent by ARS after every Grid Hierarchy approval step.</p></div>")
    return subject, body


# ── sending ──────────────────────────────────────────────────────────────────
def deliver(to: List[str], cc: List[str], subject: str, body: str,
            attachments: Optional[List[Tuple[str, bytes]]] = None) -> Tuple[str, Optional[str]]:
    """(SENT / FAILED / NOT_SENT, why) — Settings › Email. Tests and the review server replace this."""
    return amail.deliver(to, cc, subject, body, attachments)


def _log_mail(engine, ev: Dict[str, Any], subject: str, to: List[str], cc: List[str], status: str, err: Optional[str]) -> None:
    with engine.begin() as conn:
        gha.ensure_tables(conn)
        conn.execute(text(f"INSERT INTO [{gha.NOTIFY}] (REQ_ID, EVENT, SUBJECT, TO_LIST, CC_LIST, STATUS, ERROR, AT) "
                          f"VALUES (:r, :e, :s, :t, :c, :st, :er, :at)"),
                     {"r": ev["REQ_ID"], "e": ev["EVENT"], "s": subject[:400], "t": ", ".join(to) or None,
                      "c": ", ".join(cc) or None, "st": status, "er": (err or None) and err[:400],
                      "at": now_ist().replace(microsecond=0)})
    logger.info(f"[grid-hier-approval] e-mail {ev['EVENT']} REQ-{ev['REQ_ID']} to {', '.join(to) or '-'}: {status}{' — ' + err if err else ''}")


def _one(engine, ev: Dict[str, Any]) -> None:
    with engine.connect() as conn:
        d = gha.request_detail(conn, ev["REQ_ID"])
        submitted = gha._req(conn, ev["REQ_ID"])["SUBMITTED_AT"]
    if ev["EVENT"] in OWN_MAILS:
        made: Dict[Any, Any] = {}                       # the Excel of each part, once however many approvers share it
        for m, p in sorted(waiting_people(d).items()):
            why = gha.why_not(p, d["MCS"], d["CREATED_BY"])
            if why:
                _log_mail(engine, ev, f"REQ-{d['REQ_ID']}", [], [], "NOT_SENT", why)
                continue
            mine = gha.part(p, d["MCS"])
            part = None if len(mine) >= len(d["MCS"]) else mine
            keep = None if part is None else {x.upper() for x in part}
            n = sum(1 for x in d["cells"] if keep is None or x["MAJ_CAT"].upper() in keep)
            att = amail.excel_once(made, part, n, f"REQ-{d['REQ_ID']}_grid_hierarchy{'' if part is None else '_your_part'}.xlsx",
                                   lambda: compare_xlsx(d, part))
            subject, body = compose(ev, d, None, review_link(d["REQ_ID"], m, submitted), p, mine)
            if not p.get("EMAIL"):
                _log_mail(engine, ev, subject, [], [], "NOT_SENT", f"{gha.label(p)} has no e-mail address")
                continue
            _log_mail(engine, ev, subject, [p["EMAIL"]], [], *deliver([p["EMAIL"]], [], subject, body, att))
    to_u, cc_u, note = audience(ev, d)
    to = sorted({p["EMAIL"] for p in to_u.values() if p.get("EMAIL")})
    cc = sorted({p["EMAIL"] for p in cc_u.values() if p.get("EMAIL")} - set(to))
    if ev["EVENT"] in OWN_MAILS:                        # the maker's info mail
        to, cc = cc, []
    if not to and not cc:
        if ev["EVENT"] not in OWN_MAILS or note:
            _log_mail(engine, ev, f"REQ-{d['REQ_ID']} {ev['EVENT']}", [], [], "NOT_SENT", note or "nobody to tell has an e-mail address")
        return
    subject, body = compose(ev, d, note)
    if not to:
        to, cc = cc, []
    _log_mail(engine, ev, subject, to, cc, *deliver(to, cc, subject, body))


# ── the review page (the shared page of approvals/mail.py draws it with these) ──
def _open(req_id: int) -> str:
    return amail.open_button(app_link(req_id))


def page(engine, t: Dict[str, Any], token: str) -> Tuple[str, str, int]:
    """(title, html, status) of the review page: the request, its cells, Approve / Return / Reject — or why
    the link cannot be used (e.g. "REQ-7 is approved and written by Ajay (98…) on …")."""
    esc = html.escape
    if t.get("k") != gha.MODULE:
        raise BadLink("This link is not for a Grid Hierarchy request.")
    try:
        with engine.connect() as conn:
            r, p = check(conn, t)
            d = gha.request_detail(conn, r["REQ_ID"], p["USERNAME"], p["ROLES"], p["MOBILE"])
    except BadLink as e:
        cls, head = ("ok", "Nothing to do") if e.done else ("bad", "This link cannot be used")
        return "Link cannot be used", amail.page_html("Grid Hierarchy", f"<h1>{head}</h1><p class='{cls}'>{esc(str(e))}</p>"
                                                      + _open(t["r"])), 200 if e.done else 410
    mine = gha.part(p, d["MCS"])
    rows = [("Request", f"REQ-{d['REQ_ID']} · {d['CELLS']} cell(s) on {d['MAJ_CATS']} MAJ_CAT(s)"),
            ("Made by", d.get("CREATED_NAME") or d["CREATED_BY"]), ("Remarks", d.get("REMARKS") or ""),
            ("Approval", " · ".join(x for x in (f"set {d['SET_TEXT']}" if d.get("SET_TEXT") else None, d.get("ENGINE_NAME")) if x)),
            ("Waiting for", d.get("WAITING_FOR") or ""), ("You", gha.label(p)), ("Your part now", d.get("YOUR_PART") or "")]
    if d["APPROVED_BY"]:
        rows.append(("Approved so far", "; ".join(f"{x['BY']}: {x['PART']} ({x['AT']})" for x in d["APPROVED_BY"])))
    inner = (f"<h1>Grid Hierarchy REQ-{d['REQ_ID']} — waiting for your approval</h1>"
             "<p class='muted'>Check what changes, then approve, return it to the maker, or reject it.</p>"
             "<table cellpadding='4'>" + "".join(f"<tr><td class='muted'>{esc(k)}</td><td>{esc(str(v))}</td></tr>" for k, v in rows if v)
             + "</table>" + compare_html(d, None if len(mine) >= len(d["MCS"]) else mine, limit=1000)
             + (f"<p class='bad'><b>{d['OUT_OF_DATE']} cell(s) changed since the request was made</b> — approving will be "
                f"refused; return it so the maker makes it again.</p>" if d["OUT_OF_DATE"] else "")
             + amail.decide_form(token)
             + f"<p>{_open(d['REQ_ID'])}</p><p class='muted' style='font-size:11px'>This page is only for {esc(gha.label(p))}. "
             "Your decision is logged as yours, the same as in ARS.</p>")
    return f"REQ-{d['REQ_ID']} — review", amail.page_html(f"REQ-{d['REQ_ID']} — Grid Hierarchy", inner), 200


def decide_page(engine, t: Dict[str, Any], token: str, action: str, comment: str) -> Tuple[str, str, int]:
    esc = html.escape
    try:
        d = decide(engine, t, action, comment)
    except BadLink as e:
        cls, head = ("ok", "Nothing to do") if e.done else ("bad", "Not done")
        return "Not done", amail.page_html("Grid Hierarchy", f"<h1>{head}</h1><p class='{cls}'>{esc(str(e))}</p>"), 200 if e.done else 400
    except (PermissionError, ValueError) as e:       # OutOfDate is a ValueError
        back = f"<p><a class='btn' href='?t={esc(token)}'>Back to the request</a></p>"
        return "Not done", amail.page_html("Grid Hierarchy", f"<h1>Not done</h1><p class='bad'>{esc(str(e))}</p>{back}"), 400
    a = d.get("applied")
    if a and d.get("STATUS") == "APPLIED":
        what = f"approved and written — {a.get('cells')} cell(s)"
    elif a:
        what = f"— your part approved and written ({', '.join(a.get('MCS') or [])}); {gha.part_text(a.get('LEFT') or [])} waits"
    elif d.get("STATUS") == "PARKED" and str(action).upper() == "APPROVE":
        what = "— approved; " + (f"it waits for {d['WAITING_FOR']}" if d.get("WAITING_FOR") else "the rest waits")
    else:
        what = {"RETURN": "returned to the maker", "REJECT": "rejected"}.get(str(action).upper(), "done")
    inner = (f"<h1 class='ok'>Grid Hierarchy REQ-{d['REQ_ID']} {esc(what)}</h1>"
             f"<p>By {esc(d['BY_LABEL'])}. The maker and the other approvers get an e-mail and see it in ARS.</p>"
             f"<p>{_open(d['REQ_ID'])}</p>")
    return f"REQ-{d['REQ_ID']} {what}", amail.page_html(f"REQ-{d['REQ_ID']} — Grid Hierarchy", inner), 200
