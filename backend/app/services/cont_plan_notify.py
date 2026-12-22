"""
CONT% Plan — an e-mail after every transaction of a request (services/cont_plan.py).

Sent after the change is committed, from a background thread, so a mail problem
never stops or undoes a change. Every e-mail is logged in ARS_CONT_NOTIFY (SENT /
FAILED / NOT_SENT with why) and shown on the request.

A big request (more than CHILD_MIN_LINES value lines) is mailed from a process of its own, one at a
time: on 14-Dec-2026 the mails of REQ-39 (17 L lines, 6 approvers) were made in a thread of the app and
kept Python busy for 15 minutes — login and every page hung. Its plans are never all read: the table
shows the biggest moves (cont_plan.top_changes), the Excel is made once per part (Comparison) and only
up to XLSX_MAX_LINES values — the mail server refused the bigger ones, so two approvers got no mail.

With the second process on (core/process_role.py) emit() hands the events to the jobs process instead of a thread.

Uses the SMTP of Settings › Email (report_delivery._smtp_config) and sends only when
that has a server and "Enable Notifications" is ticked — otherwise NOT_SENT.

Who gets what (addresses from rbac_users). A level's approvers are ONLY the employees named
in it (by mobile) who can approve this request — active, the page's Approve right, a data
scope (RLS) covering every plan of it, not the maker, not someone who decided a level of it
already (cont_plan_people.why_not). Nobody named → nobody mailed; when nobody at the level
can approve, the maker gets the mail with the reason.
    SUBMIT            to the next level's approvers          cc the maker
    APPROVE           to the next level's approvers          cc the maker, earlier approvers
    APPLY / SCHEDULED to the maker                           cc the approvers
    RETURN / REJECT   to the maker                           cc the approvers so far
    WITHDRAW          to the level's approvers it waited on  cc the maker
    UPLOAD            to the maker (the draft made from the file)
    PERIOD_START / PERIOD_END / PERIOD_SKIPPED / PERIOD_CANCELLED
                      to the maker                           cc the approvers
Every mail links to the request: Settings › Email "app_url", else the address the users
open ARS on (remembered from the page's own calls). While a request waits for a level, each of
its approvers gets an own mail: what changes (today's plan against the request's, the full
comparison as an attached Excel) and a personal link to a review page where they approve,
return or reject without logging in (cont_plan_mailact). Every mail of a request carries the
comparison table.
"""
from __future__ import annotations

import html
import multiprocessing
import smtplib
import sys
import threading
import time
from email.message import EmailMessage
from typing import Any, Dict, Iterable, List, Optional, Tuple

from loguru import logger
from sqlalchemy import text

from app.core import process_role
from app.core.ist_time import now_ist
from app.services import cont_plan as cp
from app.services import cont_plan_mailact as mailact
from app.services import cont_plan_people as cpp
from app.services.approvals import engines
from app.services.approvals import mail as amail
from app.services.approvals.mail import XLSX_MAX_LINES

SYNC = False                     # tests: send inline instead of in a thread
ORIGIN = {"url": ""}             # the address the page is opened on (the last call that said it)
UNSENT = threading.local()       # .why = what the mail server refused while one job's mails go out (None = nobody asks)
CHILD_MIN_LINES = 20_000         # a request with more value lines is mailed from a process of its own
CHILD_MAX_SECONDS = 30 * 60      # ... which is stopped after this
_CHILD_GATE = threading.Lock()   # one mail process at a time

TITLE = {
    "SUBMIT": "waiting for your approval", "APPROVE": "approved at level {lvl} by {by} — waiting for the next level",
    "APPLY": "approved by {by} and applied", "SCHEDULED": "approved by {by} — dated change scheduled",
    "RETURN": "returned to the maker by {by}", "REJECT": "rejected by {by}", "WITHDRAW": "withdrawn by the maker",
    "UPLOAD": "upload checked — draft ready to submit", "PERIOD_START": "dated change started",
    "PERIOD_END": "dated change ended — the old plan is back", "PERIOD_SKIPPED": "dated change ended — plan left as it was",
    "PERIOD_CANCELLED": "dated change cancelled", "APPROVE_PART": "part approved by {by} — the rest waits",
}


def emit(engine, events: List[Dict[str, Any]]) -> None:
    """Queue the e-mails of a committed transaction."""
    if not events:
        return
    if SYNC:
        _run(engine, events)
    elif not amail.hand_over("cont_plan", events, "CONT%"):
        threading.Thread(target=_send, args=(engine, events), name="ContPlanMail", daemon=True).start()


def send_one(engine, ev: Dict[str, Any]) -> Optional[str]:
    """The jobs process: the mails of one event, a big one in a process of its own. Returns why it failed, else None
    (a failure is on the request already)."""
    return "; ".join(_send(engine, [ev])) or None


def _run(engine, events: List[Dict[str, Any]]) -> List[str]:
    bad: List[str] = []
    for ev in events:
        try:
            _one(engine, ev)
        except Exception as e:                         # never let a mail break anything
            logger.warning(f"[cont-plan] e-mail {ev.get('EVENT')} REQ-{ev.get('REQ_ID')} failed: {e}")
            _log_failed(engine, ev, str(e))
            bad.append(str(e) or type(e).__name__)
    return bad


def _log_failed(engine, ev: Dict[str, Any], why: str) -> None:
    """A FAILED line on the request for mails that were never made (the mail process has no app.log of its own)."""
    try:
        _log_mail(engine, ev, f"[ARS CONT% Plan] REQ-{ev['REQ_ID']} — {ev['EVENT']}", [], [], "FAILED", why)
    except Exception as e:
        logger.warning(f"[cont-plan] e-mail {ev.get('EVENT')} REQ-{ev.get('REQ_ID')}: not logged: {e}")


def _send(engine, events: List[Dict[str, Any]]) -> List[str]:
    """The mail thread: small requests here, a big one in a process of its own (this thread only waits). Returns what
    failed."""
    try:
        with engine.connect() as conn:
            lines = max(cp.line_count(conn, r) for r in {ev["REQ_ID"] for ev in events})
    except Exception as e:
        logger.warning(f"[cont-plan] e-mails: the request's size is not known ({e})")
        lines = 0
    # a review server that replaced deliver() must stay in this process: a new one would really send
    if lines <= CHILD_MIN_LINES or deliver is not _REAL_DELIVER:
        return _run(engine, events)
    return _run_in_child(engine, events, lines)


def _child(events: List[Dict[str, Any]], origin: Dict[str, str], done, bad) -> None:
    """The mail process: its own engines (made from the same settings), then the mails; done = events finished.
    Its log lines go to the app's console only: started by `python main.py`, this process imports main.py again and
    would hold logs/app.log open too, and Windows then cannot rotate it."""
    from app.database.session import get_data_engine
    logger.remove()
    logger.add(sys.stderr, level="INFO")
    ORIGIN.update(origin)
    for ev in events:
        UNSENT.why = []
        bad.value += len(_run(get_data_engine(), [ev])) + len(UNSENT.why)
        done.value += 1


def _run_in_child(engine, events: List[Dict[str, Any]], lines: int) -> List[str]:
    """Mail these events from a new process and wait for it. A daemon process: a normal stop of the app ends it, as
    it ends the mail thread. Events it did not finish are logged FAILED on their request; if no process can be started, the
    mails go from this thread."""
    what = ", ".join(f"{ev['EVENT']} REQ-{ev['REQ_ID']}" for ev in events)
    ctx = multiprocessing.get_context("spawn")
    done, bad = ctx.Value("i", 0), ctx.Value("i", 0)
    with _CHILD_GATE:
        t0 = time.time()
        p = ctx.Process(target=_child, args=(events, dict(ORIGIN), done, bad), name="ContPlanMail", daemon=True)
        try:
            p.start()
        except Exception as e:
            logger.warning(f"[cont-plan] e-mails of {what}: no mail process ({e}) — sent from the app")
            return _run(engine, events)
        logger.info(f"[cont-plan] e-mails of {what} ({lines:,} values): mail process {p.pid} started")
        p.join(CHILD_MAX_SECONDS)
        why = None
        if p.is_alive():
            p.terminate()
            p.join(10)
            why = f"the mail process was stopped after {CHILD_MAX_SECONDS // 60} minutes"
        elif p.exitcode:
            why = f"the mail process ended early (exit code {p.exitcode})"
    logger.info(f"[cont-plan] e-mails of {what}: {why or 'done'} in {time.time() - t0:.0f} s")
    for ev in events[done.value:] if why else []:
        _log_failed(engine, ev, why)
    return [why] if why else ["Mails were not sent — the reason is on the request"] if bad.value else []


# ── who ──────────────────────────────────────────────────────────────────────
Person = Dict[str, Any]


def _who(log: List[Dict[str, Any]], actions: Iterable[str]) -> Dict[str, Person]:
    """The people of log lines with these actions (by mobile, else user name)."""
    rows = [x for x in log if x["ACTION"] in set(actions)]
    found = cpp.people([x.get("BY_MOBILE") for x in rows if x.get("BY_MOBILE")],
                       [x["BY_USER"] for x in rows if not x.get("BY_MOBILE")])
    return found


def approvers_of(level: Optional[Dict[str, Any]], plans: List[Tuple[str, str]], maker: str,
                 skip: Iterable[str] = ()) -> Tuple[Dict[str, Person], Optional[str]]:
    """({mobile: person} of a level's NAMED employees who can approve a part of these plans — the plans
    in their data scope — why nobody can). skip = mobiles not to mail (they decided a level of it already)."""
    if not level:
        return {}, None
    mobiles = list(level.get("MOBILES") or []) + [a["MOBILE"] for a in level.get("APPROVERS") or []]
    named = cpp.people(mobiles, level.get("USERS") or [], level.get("ROLES") or [])
    if not named:
        return {}, f"level {level['LEVEL']} ({level['NAME']}) names no employee — set its approvers in Settings › Approvals"
    why = {m: cpp.why_not(p, plans, maker) for m, p in named.items()}
    ok = {m: p for m, p in named.items() if why[m] is None and m not in set(skip)}
    if ok:
        return ok, None
    return {}, f"nobody at level {level['LEVEL']} ({level['NAME']}) can approve it: " + "; ".join(w for w in why.values() if w)


def audience(ev: Dict[str, Any], d: Dict[str, Any], plans: List[Tuple[str, str]]
             ) -> Tuple[Dict[str, Person], Dict[str, Person], Optional[str]]:
    """(to, cc, note) as {mobile: person} for an event of request d; note = why no approver is mailed."""
    e = ev["EVENT"]
    since = [i for i, x in enumerate(d["log"]) if x["ACTION"] == "SUBMIT"]
    after = d["log"][since[-1] + 1:] if since else d["log"]
    deciders = _who(after, ("APPROVE", "RETURN", "REJECT"))
    maker = cpp.people(usernames=[d["CREATED_BY"]])
    if e in ("SUBMIT", "APPROVE", "WITHDRAW"):
        level = ev.get("LEVEL") if e == "WITHDRAW" else d.get("NEXT_LEVEL")
        to, note = approvers_of(level, plans, d["CREATED_BY"], deciders)
        return to, {**maker, **(deciders if e == "APPROVE" else {})}, note
    pool = next((x for x in d.get("LEVELS") or [] if engines.everyone_at_once(x)), None)
    if pool and e in ("APPLY", "SCHEDULED", "RETURN", "REJECT", "APPROVE_PART"):
        # the approver mechanism: the maker AND every other approver of the pool / every-level entry hear who decided
        others, _ = approvers_of(pool, plans, d["CREATED_BY"])
        return maker, {**others, **deciders}, None
    if e in ("APPLY", "SCHEDULED") and str(ev.get("DIRECT") or "").startswith("the top-level approver"):
        return maker, cpp.people(roles=sorted(cpp.ADMIN_ROLES)), None    # the admins are told
    if e in ("UPLOAD", "APPROVE_PART"):
        return maker, {}, None
    return maker, deciders if e in ("RETURN", "REJECT") else _who(d["log"], ("APPROVE",)), None


# ── what ─────────────────────────────────────────────────────────────────────
def _app_url() -> str:
    try:
        from app.api.v1.endpoints.settings import load_app_settings
        return str(((load_app_settings() or {}).get("email") or {}).get("app_url") or "").rstrip("/")
    except Exception:
        return ""


def remember_origin(url: Optional[str]) -> None:
    """The address the page is opened on (the Origin / Referer of its calls), for the mail's link."""
    u = str(url or "").strip()
    if u.startswith(("http://", "https://")):
        parts = u.split("/")
        ORIGIN["url"] = "/".join(parts[:3])            # scheme://host[:port]
        if process_role.role() == "pages":             # the jobs process writes mails too, and nobody opens it
            from app.services import job_queue
            job_queue.save_pages_url(ORIGIN["url"])


def base_url() -> str:
    """Where the link in a mail points: Settings › Email app_url, else the remembered address."""
    return _app_url() or ORIGIN["url"]


def link_for(ev: Dict[str, Any], req_id: int) -> str:
    """The page that event's reader acts on: the Approvals tab for approvers, My requests for the maker."""
    base = base_url()
    if not base:
        return ""
    tab = "approve" if ev["EVENT"] in ("SUBMIT", "APPROVE") else "mine"
    return f"{base}/reports/cont-plan?tab={tab}&req={req_id}"


def compose(ev: Dict[str, Any], d: Dict[str, Any], note: Optional[str] = None, decide_link: str = "",
            reader: Optional[Person] = None, part: Optional[List[Tuple[str, str]]] = None,
            table: Optional[str] = None, no_excel: Optional[str] = None) -> Tuple[str, str]:
    """(subject, html) of an event of request d; note = why no approver is mailed. decide_link =
    an approver's own link to the review page (comparison + Approve / Return / Reject) — reader is
    that approver, part the plans of their data scope (all = None): the comparison shows those.
    table = that comparison when the caller has it (Comparison.table); no_excel = why none is attached."""
    e = ev["EVENT"]
    lvl = (ev.get("LEVEL") or {}).get("LEVEL") or d.get("LEVEL_DONE")
    what = TITLE.get(e, e.lower()).format(lvl=lvl, by=ev.get("BY_LABEL") or ev.get("BY") or "")
    if ev.get("DIRECT") and e in ("APPLY", "SCHEDULED"):
        what = ("applied" if e == "APPLY" else "dated change scheduled") + (
            f" — {ev['NOTE'].split(' — ')[0]}" if ev.get("NOTE") else f" — no approval needed (made by {ev['DIRECT']})")
    subject = f"[ARS CONT% Plan] REQ-{d['REQ_ID']} {d['GRID']} — {what}"
    esc = html.escape
    rows = [("Request", f"REQ-{d['REQ_ID']} · {d['GRID']} · {d['PLANS']} plan(s), {d['STORES']} store(s)"
                        f"{' + CO (national)' if d.get('HAS_CO') else ''}, {d['MAJ_CATS']} MAJ_CAT"),
            ("Made by", d.get("CREATED_NAME") or d["CREATED_BY"]),
            ("Kind", "For good" if d.get("KIND") != cp.DATED else
             f"Dated: {d.get('VALID_FROM')} → {d.get('VALID_TO') or 'no end (stays)'}")]
    decision = {"APPLY": "Approved by", "SCHEDULED": "Approved by", "APPROVE": "Approved by", "APPROVE_PART": "Part approved by",
                "RETURN": "Returned by", "REJECT": "Rejected by"}.get(e)
    if decision and ev.get("BY_LABEL") and not ev.get("DIRECT"):
        rows.append((decision, ev["BY_LABEL"] + (f" — {ev['AT_LEVEL']}" if ev.get("AT_LEVEL") else "")))
    elif ev.get("BY"):
        rows.append(("By", str(ev["BY"])))
    if d.get("NEXT_LEVEL") and e in ("SUBMIT", "APPROVE"):
        nl = d["NEXT_LEVEL"]
        who = ", ".join(a["LABEL"] for a in nl.get("APPROVERS") or [])
        if engines.everyone_at_once(nl):                # one approval from any of them / an approval from every level
            rows.append(("Waiting for", engines.waiting(nl)))
        else:
            rows.append(("Waiting for", f"Level {nl['LEVEL']} — {nl['NAME']}" + (f": {who}" if who else "")))
    first = (d.get("LEVELS") or [{}])[0]
    if first.get("ENGINE"):                             # Settings › Approvals: which set and engine approve it
        rows.append(("Approval", f"set {first.get('SET_CODE')} ({first.get('SET_NAME')}) · {first.get('ENGINE_NAME')}"))
    n_plans = len(d["KEYS"] if d.get("KEYS") is not None else d["plans"])
    whole = part is None or len(part) >= n_plans
    if not whole:
        rows.append(("Your part", f"{cpp.part_text(part)} of {n_plans}"))
    if e == "APPROVE_PART" and ev.get("INFO"):
        rows.append(("Still waiting", ", ".join(ev["INFO"].get("levels") or [])
                     or f"{ev['INFO']['left']} plan(s) for the other approvers of the level"))
    if note:
        rows.append(("Note", note))
    if d.get("REMARKS"):
        rows.append(("Remarks", d["REMARKS"]))
    if ev.get("COMMENT"):
        rows.append(("Comment", ev["COMMENT"]))
    if no_excel:
        rows.append(("Excel", no_excel))
    info = ev.get("INFO") or {}
    if info.get("values") is not None and e in ("APPLY", "SCHEDULED", "PERIOD_START"):
        rows.append(("Written", f"{info['values']} value(s) in {info.get('table')}"))
    if ev.get("PLANS") and e.startswith("PERIOD_"):
        one = next((p for p in d.get("periods") or [] if p["ID"] == ev.get("PERIOD_ID")), None) if ev["PLANS"] == 1 else None
        rows.append(("Plan", f"{one['ST_CD']} · {one['MAJ_CAT']}") if one else ("Plans", str(ev["PLANS"])))
    compare = "" if e.startswith("PERIOD_") else table if table is not None else compare_html(d, only=None if whole else set(part))
    if decision and ev.get("BY_LABEL") and not ev.get("DIRECT") and any(engines.everyone_at_once(x) for x in d.get("LEVELS") or []):
        done = e != "APPROVE_PART"
        compare = (f"<p style='margin:10px 0;padding:6px 10px;border-radius:4px;background:{'#ecfdf5' if done else '#fffbeb'};"
                   f"color:{'#065f46' if done else '#92400e'}'><b>Approvers of this request:</b> "
                   + (f"no action needed — {esc(decision.lower())} {esc(ev['BY_LABEL'])}. The link in your earlier mail now shows "
                      f"who decided." if done else
                      f"{esc(ev['BY_LABEL'])} approved their part ({esc((ev.get('INFO') or {}).get('part') or '')}); "
                      + (f"still waiting: {esc(', '.join((ev.get('INFO') or {}).get('levels') or []))} — if you are one of "
                         f"them, your link still works." if (ev.get("INFO") or {}).get("levels") else
                         f"{(ev.get('INFO') or {}).get('left', '')} plan(s) still wait — if they are in your data scope, your "
                         f"link still works.")) + "</p>" + compare)
    url = link_for(ev, d["REQ_ID"])
    btn = ("display:inline-block;padding:8px 16px;border-radius:4px;text-decoration:none;font-weight:600;"
           "background:{bg};color:{fg};border:1px solid {bd}")
    if decide_link:
        link = (f"<p style='margin:16px 0 4px'><a href='{esc(decide_link)}' style='{btn.format(bg='#059669', fg='#ffffff', bd='#059669')}'>"
                f"Review and approve REQ-{d['REQ_ID']}</a>"
                + (f" &nbsp; <a href='{esc(url)}' style='{btn.format(bg='#ffffff', fg='#4f46e5', bd='#c7d2fe')}'>Open in ARS</a>" if url else "")
                + f"</p><p style='color:#6b7280;font-size:11px;margin:0'>The review page shows the comparison and the Approve / "
                f"Return / Reject buttons — no login needed. The link is only for {esc(cpp.label(reader) if reader else 'you')}, "
                f"lasts {mailact.TTL_DAYS} days and works while REQ-{d['REQ_ID']} waits for this level. Do not forward this mail.</p>")
    else:
        link = (f"<p style='margin-top:16px'><a href='{esc(url)}' style='{btn.format(bg='#4f46e5', fg='#ffffff', bd='#4f46e5')}'>"
                f"Open REQ-{d['REQ_ID']} in ARS</a><br><span style='color:#6b7280;font-size:11px'>{esc(url)}</span></p>" if url
                else f"<p>Open ARS › Reports › CONT% Plan › request REQ-{d['REQ_ID']}.</p>")
    body = (f"<div style='font-family:Segoe UI,Arial,sans-serif;font-size:13px;color:#1f2937'>"
            f"<p style='font-size:15px'><b>REQ-{d['REQ_ID']} {esc(d['GRID'])}</b> — {esc(what)}</p>"
            f"<table cellpadding='4' style='border-collapse:collapse'>"
            + "".join(f"<tr><td style='color:#6b7280;vertical-align:top'>{esc(k)}</td><td>{esc(str(v))}</td></tr>" for k, v in rows)
            + f"</table>{compare}"
            f"{link}<p style='color:#9ca3af;font-size:11px'>Sent by ARS after every CONT% Plan transaction.</p></div>")
    return subject, body


def _pct(x, dp):
    """A share as % — dp decimals, or up to 2 when it has more (a plan an upload made 100%)."""
    if x is None:
        return "none"
    v = x * 100
    return f"{v:.{dp}f}%" if abs(v - round(v, dp)) < 1e-6 else f"{round(v, 2):g}%"


# ── the comparison: today's plan against the request's ───────────────────────
COMPARE_LINES = 60               # changed values listed in a mail; every value of every plan is in its Excel


def compare_rows(d: Dict[str, Any], changed_only: bool = False, only=None) -> List[Dict[str, Any]]:
    """One row per value of every plan of request d: WAS (the live plan when it was added), NEW,
    CHANGE in points, LIVE NOW (differs from WAS when the plan changed since — out of date)."""
    out = []
    for p in d["plans"]:
        if only is not None and (p["ST_CD"], p["MAJ_CAT"]) not in only:
            continue
        for x in p["VALUES"]:
            move = round(((x["NEW"] or 0) - (x["WAS"] or 0)) * 100, 4)
            if changed_only and abs(move) < 1e-6 and x["WAS"] is not None:
                continue
            out.append({"ST_CD": p["ST_CD"], "MAJ_CAT": p["MAJ_CAT"], "VALUE": x["VALUE"],
                        "WAS": None if x["WAS"] is None else round(x["WAS"] * 100, 4),
                        "NEW": round((x["NEW"] or 0) * 100, 4), "CHANGE": move,
                        "LIVE_NOW": None if x["NOW"] is None else round(x["NOW"] * 100, 4),
                        "PLAN_TOTAL": round((p["TOTAL"] or 0) * 100, 2), "OUT_OF_DATE": bool(p.get("OUT_OF_DATE"))})
    return out


IN_EXCEL = "every value of every plan is in the attached Excel"


def compare_html(d: Dict[str, Any], limit: int = COMPARE_LINES, only=None, rest: str = IN_EXCEL) -> str:
    """The changed values as a table for a mail (biggest moves of each plan first), with a summary
    line; rest = where the others are."""
    rows = compare_rows(d, changed_only=True, only=only)
    n_plans = len(d["plans"]) if only is None else len(only)
    biggest = max((abs(r["CHANGE"]) for r in rows), default=0)
    stale = sum(1 for p in d["plans"] if p.get("OUT_OF_DATE") and (only is None or (p["ST_CD"], p["MAJ_CAT"]) in only))
    return _table(rows[:limit], n_plans, len(rows), biggest, stale, rest)


def _table(rows: List[Dict[str, Any]], n_plans: int, n_changed: int, biggest: float, stale: int, rest: str) -> str:
    esc = html.escape
    head = (f"<p style='margin:12px 0 4px'><b>What changes</b> — {n_plans} plan(s), {n_changed} value(s) change, "
            f"biggest move {biggest:g} points" + (f"; <span style='color:#b91c1c'><b>{stale} plan(s) changed in the table "
                                                   f"since</b> — return it to the maker</span>" if stale else "") + "</p>")
    th = "padding:4px 8px;border:1px solid #e5e7eb;background:#f9fafb;text-align:{a};font-size:12px"
    td = "padding:3px 8px;border:1px solid #e5e7eb;text-align:{a};font-size:12px"
    cols = [("Store", "left"), ("MAJ_CAT", "left"), ("Value", "left"), ("Today %", "right"), ("New %", "right"),
            ("Change", "right")]
    body = []
    for r in rows:
        tone = "#047857" if r["CHANGE"] > 0 else "#b91c1c" if r["CHANGE"] < 0 else "#6b7280"
        st = "CO (national)" if r["ST_CD"] == cp.CO else r["ST_CD"]
        cells = [esc(st), esc(r["MAJ_CAT"]), esc(r["VALUE"]), "—" if r["WAS"] is None else f"{r['WAS']:g}", f"{r['NEW']:g}",
                 f"<span style='color:{tone};font-weight:600'>{r['CHANGE']:+g}</span>"]
        body.append("<tr>" + "".join(f"<td style='{td.format(a=a)}'>{c}</td>" for c, (_, a) in zip(cells, cols)) + "</tr>")
    more = (f"<p style='color:#6b7280;font-size:12px;margin:4px 0'>… and {n_changed - len(rows)} more change(s) — "
            f"{esc(rest)}.</p>") if n_changed > len(rows) else ""
    return (head + "<table style='border-collapse:collapse'><tr>"
            + "".join(f"<th style='{th.format(a=a)}'>{c}</th>" for c, a in cols) + "</tr>" + "".join(body)
            + "</table>" + more)


def compare_xlsx(d: Dict[str, Any], only=None) -> bytes:
    """Every value of every plan of request d (today / new / change / live now) as an Excel file."""
    import io
    from openpyxl import Workbook
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Comparison")
    ws.append(["ST_CD", "MAJ_CAT", "VALUE", "TODAY %", "NEW %", "CHANGE (POINTS)", "LIVE NOW %", "NEW PLAN TOTAL %",
               "OUT OF DATE"])
    for r in compare_rows(d, only=only):
        ws.append([r["ST_CD"], r["MAJ_CAT"], r["VALUE"], r["WAS"], r["NEW"], r["CHANGE"], r["LIVE_NOW"], r["PLAN_TOTAL"],
                   "yes" if r["OUT_OF_DATE"] else ""])
    ab = wb.create_sheet("About")
    for line in (f"REQ-{d['REQ_ID']} · {d['GRID']} · made by {d.get('CREATED_NAME') or d['CREATED_BY']}",
                 f"Remarks: {d.get('REMARKS') or ''}",
                 "TODAY % = the live plan when the maker added the plan; NEW % = what the request writes; "
                 "LIVE NOW % differs from TODAY % when the plan changed in the table since (out of date)."):
        ab.append([line])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def detail_of(conn, req_id: int) -> Dict[str, Any]:
    """Request d for its mails and its review page: with every plan, or — big — without them (light_detail)."""
    big = cp.line_count(conn, req_id) > CHILD_MIN_LINES
    return cp.light_detail(conn, req_id) if big else cp.request_detail(conn, req_id, full=True)


class Comparison:
    """What request d (detail_of) changes, for its mails and its review page. Each part — the plans in an approver's
    data scope, None = every plan — is worked out once, however many approvers share it."""

    def __init__(self, engine, d: Dict[str, Any]):
        self.engine, self.d = engine, d
        self.keys = d.get("KEYS")                       # None: d holds every plan
        self.plans = list(self.keys) if self.keys is not None else [(p["ST_CD"], p["MAJ_CAT"]) for p in d["plans"]]
        self._excel: Dict[Any, Tuple[List[Tuple[str, bytes]], Optional[str]]] = {}
        self._top: Dict[Any, List[Dict[str, Any]]] = {}

    def _part(self, part) -> Optional[frozenset]:
        return None if part is None or len(part) >= len(self.plans) else frozenset(part)

    def _values(self, key) -> int:
        if self.keys is not None:
            return sum(x["VALUES"] for k, x in self.keys.items() if key is None or k in key)
        return sum(len(p["VALUES"]) for p in self.d["plans"] if key is None or (p["ST_CD"], p["MAJ_CAT"]) in key)

    def excel(self, part=None) -> Tuple[List[Tuple[str, bytes]], Optional[str]]:
        """([(file name, Excel bytes)], None), or ([], why none) over XLSX_MAX_LINES values."""
        key = self._part(part)
        if key not in self._excel:
            d, n = self.d, self._values(key)
            if n > XLSX_MAX_LINES:
                self._excel[key] = [], (f"too large to attach ({n:,} values, at most {XLSX_MAX_LINES:,}) — open the review "
                                        f"page, or REQ-{d['REQ_ID']} in ARS")
            else:
                if self.keys is not None:
                    with self.engine.connect() as conn:
                        d = {**d, "plans": cp.plans_of(conn, d["REQ_ID"], self.plans if key is None else key)}
                name = f"REQ-{d['REQ_ID']}_{d['GRID']}_{'comparison' if key is None else 'your_part'}.xlsx"
                self._excel[key] = [(name, compare_xlsx(d, only=key))], None
        return self._excel[key]

    def table(self, part=None, limit: int = COMPARE_LINES, rest: Optional[str] = None) -> str:
        """The comparison table of a part; rest = where its other values are (default: the request in ARS)."""
        key = self._part(part)
        rest = rest or f"open REQ-{self.d['REQ_ID']} in ARS to see every value"
        if self.keys is None:
            return compare_html(self.d, limit, key, rest)
        if (key, limit) not in self._top:
            with self.engine.connect() as conn:
                self._top[key, limit] = cp.top_changes(conn, self.d["REQ_ID"], limit, key)
        mine = [x for k, x in self.keys.items() if key is None or k in key]
        return _table(self._top[key, limit], len(mine), sum(x["CHANGED"] for x in mine), max((x["MOVE"] for x in mine), default=0),
                      len(self.d["STALE"] if key is None else self.d["STALE"] & key), f"the biggest are listed; {rest}")


# ── sending ──────────────────────────────────────────────────────────────────
def deliver(to: List[str], cc: List[str], subject: str, body: str,
            attachments: Optional[List[Tuple[str, bytes]]] = None) -> Tuple[str, Optional[str]]:
    """(SENT / FAILED / NOT_SENT, why); attachments = [(file name, Excel bytes)]. Tests and the review
    server replace this."""
    from app.services.report_delivery import _smtp_config
    smtp = _smtp_config()
    try:
        from app.api.v1.endpoints.settings import load_app_settings
        enabled = bool(((load_app_settings() or {}).get("email") or {}).get("notifications_enabled"))
    except Exception:
        enabled = False
    if not smtp.get("host"):
        return "NOT_SENT", "SMTP is not set up (Settings › Email)"
    if not enabled:
        return "NOT_SENT", "notifications are off (Settings › Email › Enable Notifications)"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp.get("from") or smtp.get("user") or "ars@localhost"
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg.set_content("This message needs an HTML-capable mail reader.")
    msg.add_alternative(body, subtype="html")
    for fname, data in attachments or []:
        msg.add_attachment(data, maintype="application", subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           filename=fname)
    try:
        with smtplib.SMTP(smtp["host"], smtp["port"], timeout=30) as s:
            if smtp.get("use_tls"):
                s.starttls()
            if smtp.get("user"):
                s.login(smtp["user"], smtp["password"])
            s.send_message(msg, to_addrs=list(dict.fromkeys(to + cc)))
        return "SENT", None
    except Exception as e:
        if getattr(UNSENT, "why", None) is not None:
            UNSENT.why.append(str(e)[:400])
        return "FAILED", str(e)[:400]


_REAL_DELIVER = deliver          # _send: is deliver() still the one that sends?


def _log_mail(engine, ev: Dict[str, Any], subject: str, to: List[str], cc: List[str], status: str, err: Optional[str]) -> None:
    with engine.begin() as conn:
        cp.ensure_tables(conn)
        conn.execute(text(f"INSERT INTO [{cp.NOTIFY}] (REQ_ID, EVENT, SUBJECT, TO_LIST, CC_LIST, STATUS, ERROR, AT) "
                          f"VALUES (:r, :e, :s, :t, :c, :st, :er, :at)"),
                     {"r": ev["REQ_ID"], "e": ev["EVENT"], "s": subject[:400], "t": ", ".join(to) or None,
                      "c": ", ".join(cc) or None, "st": status, "er": (err or None) and err[:400], "at": now_ist()})
    logger.info(f"[cont-plan] e-mail {ev['EVENT']} REQ-{ev['REQ_ID']} to {', '.join(to) or '-'}: {status}{' — ' + err if err else ''}")


def _one(engine, ev: Dict[str, Any]) -> None:
    """The mails of one event. Waiting for a level (SUBMIT / APPROVE): each approver gets their own
    mail with their own review link and the comparison as Excel; the maker and earlier approvers
    one mail without a link. Every other event: one mail (to, cc)."""
    with engine.connect() as conn:
        d = detail_of(conn, ev["REQ_ID"])
        submitted = cp._req(conn, ev["REQ_ID"])["SUBMITTED_AT"]
    view = Comparison(engine, d)
    plans = view.plans
    to_u, cc_u, note = audience(ev, d, plans)
    cc_u = {m: p for m, p in cc_u.items() if m not in to_u}
    if ev["EVENT"] in ("SUBMIT", "APPROVE") and d.get("NEXT_LEVEL") and to_u:
        level, base = d["NEXT_LEVEL"]["LEVEL"], base_url()
        for m, p in sorted(to_u.items()):
            if not p.get("EMAIL"):
                _log_mail(engine, ev, compose(ev, d, table="")[0], [], [], "NOT_SENT", f"{cpp.label(p)} has no e-mail address")
                continue
            part = plans if cpp.is_admin(p.get("ROLES") or []) else cpp.part(p, plans)
            att, no_excel = view.excel(part)
            subject, body = compose(ev, d, note, mailact.link(base, d["REQ_ID"], level, m, submitted), p, part,
                                    view.table(part, rest=IN_EXCEL if att else None), no_excel)
            _log_mail(engine, ev, subject, [p["EMAIL"]], [], *deliver([p["EMAIL"]], [], subject, body, att))
        cc = sorted({p["EMAIL"] for p in cc_u.values() if p.get("EMAIL")})
        if cc:
            subject, body = compose(ev, d, note, table=view.table())
            _log_mail(engine, ev, subject, cc, [], *deliver(cc, [], subject, body))
        return
    to = sorted({p["EMAIL"] for p in to_u.values() if p.get("EMAIL")})
    cc = sorted({p["EMAIL"] for p in cc_u.values() if p.get("EMAIL")} - set(to))
    told = (to or cc) and not ev["EVENT"].startswith("PERIOD_")     # nobody to tell: no table to work out
    subject, body = compose(ev, d, note, table=view.table() if told else "")
    if not to and not cc:
        status, err = "NOT_SENT", "nobody to tell has an e-mail address" if (to_u or cc_u) else (note or "nobody to tell")
    elif not to:                                       # nobody at the level can approve: the maker hears why
        to, cc = cc, []
        status, err = deliver(to, cc, subject, body)
        err = err or note
    else:
        status, err = deliver(to, cc, subject, body)
    _log_mail(engine, ev, subject, to, cc, status, err)
