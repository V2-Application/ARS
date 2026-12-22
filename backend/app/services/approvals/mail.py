"""
Approvals — what every module's approval mails share: the personal review link, the review page
it opens, where links point, how a mail is sent and queued.

  · LINK: GET /api/v1/approvals/mail/decide?t=<token>. The token is signed (HMAC-SHA256 with the
    installation's own key, APP_ENC_KEY — not the JWT secret) and names the module (k), the request
    (r), the approver's mobile (m), the submission (s = SUBMITTED_AT) and an expiry (x, TTL_DAYS).
    It works only while that submission waits for that person: at the click the module checks the
    person again exactly as in the app.
  · PAGE: one review page for every module (no login): the module's connector draws the request and
    runs the decision (connector.mail_page / mail_decide); the decision is a button (POST), never the
    link itself — mail scanners open links on their own.
  · SENDING: Settings › Email (SMTP, "Enable Notifications"), after the change is committed, from a
    background thread — a mail problem never stops a change; each module logs its mails.

CONT% Plan keeps its own link path (/cont-plan/mail/decide — links already sent keep working) and
uses the same pieces; Grid Hierarchy and every later module use this page.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from loguru import logger

TTL_DAYS = 7
PATH = "/api/v1/approvals/mail/decide"
NS = b"approvals-mail:"


class BadLink(ValueError):
    """The link cannot be used (tampered, expired, or the request moved on). done = nothing is left to
    do because someone decided it (the page says who, in green)."""

    def __init__(self, msg: str, done: bool = False):
        super().__init__(msg)
        self.done = done


# ── the signed token ─────────────────────────────────────────────────────────
def secret(ns: bytes = NS) -> bytes:
    from app.core.crypto import _load_or_create_key
    return ns + _load_or_create_key()


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode("ascii").rstrip("=")


def unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def stamp(submitted_at) -> str:
    """A submission's time as the token keeps it (a resend / re-route makes a new one: old links die)."""
    return submitted_at.strftime("%Y%m%d%H%M%S%f") if submitted_at is not None else ""


def sign(payload: Dict[str, Any], ns: bytes = NS, ttl_days: int = TTL_DAYS, now: Optional[float] = None) -> str:
    body = json.dumps({**payload, "x": int((now or time.time()) + ttl_days * 86400)}, separators=(",", ":")).encode("utf-8")
    return f"{b64(body)}.{b64(hmac.new(secret(ns), body, hashlib.sha256).digest())}"


def read(token: str, ns: bytes = NS, ttl_days: int = TTL_DAYS, now: Optional[float] = None) -> Dict[str, Any]:
    """The payload of a genuine, unexpired token; BadLink otherwise."""
    try:
        b, s = str(token or "").split(".", 1)
        body, sig = unb64(b), unb64(s)
    except Exception:
        raise BadLink("This link is not complete — open it from the e-mail again.")
    if not hmac.compare_digest(sig, hmac.new(secret(ns), body, hashlib.sha256).digest()):
        raise BadLink("This link is not genuine.")
    t = json.loads(body.decode("utf-8"))
    if int(t["x"]) < (now or time.time()):
        raise BadLink(f"This link has expired (links last {ttl_days} days) — open the request in ARS.")
    return t


def make_token(module: str, req_id: int, mobile: str, submitted_at, now: Optional[float] = None, **extra) -> str:
    from app.services.approvals.people import mobile_key
    return sign({"k": str(module).upper(), "r": int(req_id), "m": mobile_key(mobile), "s": stamp(submitted_at), **extra},
                now=now)


def review_link(module: str, req_id: int, mobile: str, submitted_at, **extra) -> str:
    """The approver's own link to the review page ('' when ARS does not know its own address)."""
    base = base_url()
    return f"{base}{PATH}?t={make_token(module, req_id, mobile, submitted_at, **extra)}" if base else ""


# ── where links point, how mails go ──────────────────────────────────────────
def base_url() -> str:
    """Settings › Email app_url, else the address users open ARS on (remembered from the pages' calls)."""
    from app.services import cont_plan_notify as cpn
    return cpn.base_url()


def remember_origin(url: Optional[str]) -> None:
    from app.services import cont_plan_notify as cpn
    cpn.remember_origin(url)


def deliver(to: List[str], cc: List[str], subject: str, body: str,
            attachments: Optional[List[Tuple[str, bytes]]] = None) -> Tuple[str, Optional[str]]:
    """(SENT / FAILED / NOT_SENT, why) — Settings › Email. Tests and review servers replace a module's own deliver."""
    from app.services import cont_plan_notify as cpn
    return cpn.deliver(to, cc, subject, body, attachments)


XLSX_MAX_LINES = 100_000         # no Excel with more lines: slow to make, and the mail server refuses it (2026-12-14)


def rest_text(n: int, what: str) -> str:
    """Where a mail's other lines are, for its table: the attached Excel, or ARS when there are too many for one."""
    return f"every {what} is in the attached Excel" if n <= XLSX_MAX_LINES else "too many for an Excel: open the request in ARS"


def excel_once(made: Dict[Any, Any], part: Optional[List[str]], n: int, name: str, build: Callable[[], bytes]
               ) -> List[Tuple[str, bytes]]:
    """The Excel attachment of an approver's part (None = whole): made once per part — kept in `made`, one dict per
    mail run — and left out over XLSX_MAX_LINES lines."""
    key = None if part is None else frozenset(part)
    if key not in made:
        made[key] = [(name, build())] if n <= XLSX_MAX_LINES else []
    return made[key]


def hand_over(via: str, events: List[Dict[str, Any]], what: str, module: Optional[str] = None) -> bool:
    """With the second process on (core/process_role.py): one queue row per event, so one mail that breaks does not
    stop the next and can be sent again alone. False = send from here: the switch is off, or the queue did not take
    them (a mail is never lost for that). via = cont_plan | grid_hier | approvals (+ module = the connector's KEY)."""
    from app.core import process_role
    if not process_role.hands_over():
        return False
    from app.services import cont_plan_notify as cpn
    from app.services import job_queue
    left = list(events)
    try:
        while left:
            ev = left[0]
            job_queue.add("MAIL", {"via": via, "module": module, "event": ev, "origin": cpn.ORIGIN["url"]},
                          ev.get("REQ_ID"), f"{what} REQ-{ev.get('REQ_ID')} {ev.get('EVENT')}", ev.get("BY"))
            left.pop(0)
        return True
    except Exception as e:
        logger.warning(f"[{via}] mails not handed to the jobs process ({e}) — sent from here")
        events[:] = left                                # those not handed over yet
        return False


def _sender(p: Dict[str, Any]):
    """(send one event, note a failed mail on its request) of the module the payload names."""
    if p["via"] == "cont_plan":
        from app.services import cont_plan_notify as cpn
        return cpn.send_one, cpn._log_failed
    if p["via"] == "grid_hier":
        from app.services import grid_hierarchy_approval_mail as ghm
        return ghm._one, lambda eng, ev, why: ghm._log_mail(
            eng, ev, f"REQ-{ev['REQ_ID']} {ev['EVENT']}", [], [], "FAILED", why)
    from app.services.approvals import registry, request_mail
    c = registry.get(p["module"])
    return (lambda eng, ev: request_mail._one(eng, c, ev),
            lambda eng, ev, why: request_mail._log_mail(eng, ev, f"REQ-{ev['REQ_ID']} {ev['EVENT']}", [], [], "FAILED", why))


def send_queued(p: Dict[str, Any]) -> Optional[str]:
    """The jobs process: the mails of one event. None = the mail server took them all, else why not (each answer is on
    the request too)."""
    from app.database.session import get_data_engine
    from app.services import cont_plan_notify as cpn
    if p.get("origin"):
        remember_origin(p["origin"])
    ev = p["event"]
    cpn.UNSENT.why = []
    try:
        why = _sender(p)[0](get_data_engine(), ev)
        n = len(cpn.UNSENT.why)
        return why or (f"{n} mail{'s were' if n > 1 else ' was'} not sent: {cpn.UNSENT.why[0]}" if n else None)
    except Exception as e:
        logger.warning(f"[{p['via']}] e-mail {ev.get('EVENT')} REQ-{ev.get('REQ_ID')} failed: {e}")
        lost_queued(p, str(e))
        return str(e) or type(e).__name__
    finally:
        cpn.UNSENT.why = None


def lost_queued(p: Dict[str, Any], why: str) -> None:
    """A FAILED line on the request."""
    from app.database.session import get_data_engine
    try:
        _sender(p)[1](get_data_engine(), p["event"], why)
    except Exception as e:
        logger.warning(f"[{p['via']}] REQ-{p['event'].get('REQ_ID')}: failed mail not noted on the request: {e}")


def queue(name: str, engine, events: List[Dict[str, Any]], one: Callable[[Any, Dict[str, Any]], None],
          sync: bool = False, via: str = "", module: Optional[str] = None) -> None:
    """Send the mails of a committed transaction (a thread, or the jobs process; sync = inline, for tests)."""
    if not events:
        return
    if not sync and via and hand_over(via, events, name, module):
        return

    def run():
        for ev in events:
            try:
                one(engine, ev)
            except Exception as e:                     # never let a mail break anything
                logger.warning(f"[{name}] e-mail {ev.get('EVENT')} REQ-{ev.get('REQ_ID')} failed: {e}")
    if sync:
        run()
    else:
        threading.Thread(target=run, name=f"{name}-mail", daemon=True).start()


# ── the review page (plain HTML, outside the app) ────────────────────────────
CSS = ("body{font-family:Segoe UI,Arial,sans-serif;font-size:13px;color:#1f2937;background:#f3f4f6;margin:0}"
       ".box{max-width:980px;margin:16px auto;background:#fff;border:1px solid #e5e7eb;border-radius:8px;padding:16px 20px}"
       "h1{font-size:17px;margin:0 0 4px}.muted{color:#6b7280}.bad{color:#b91c1c}.ok{color:#047857}"
       "textarea{width:100%;box-sizing:border-box;min-height:56px;border:1px solid #d1d5db;border-radius:4px;padding:6px;font:inherit}"
       "button{padding:8px 16px;border-radius:4px;border:1px solid transparent;font-weight:600;font-size:13px;cursor:pointer;margin-right:6px}"
       ".ap{background:#059669;color:#fff}.rt{background:#fff;color:#92400e;border-color:#fcd34d}"
       ".rj{background:#fff;color:#b91c1c;border-color:#fca5a5}a.btn{display:inline-block;padding:7px 14px;border-radius:4px;"
       "border:1px solid #c7d2fe;color:#4f46e5;text-decoration:none;font-weight:600}"
       "@media(max-width:640px){.box{margin:0;border-radius:0}table{font-size:11px}}")


def page_html(title: str, inner: str) -> str:
    return (f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<meta name='referrer' content='no-referrer'><title>{html.escape(title)}</title><style>{CSS}</style></head>"
            f"<body><div class='box'>{inner}</div></body></html>")


def open_button(url: str) -> str:
    return f"<a class='btn' href='{html.escape(url)}'>Open in ARS</a>" if url else ""


def decide_form(token: str) -> str:
    """Comment + Approve / Return / Reject — POSTed back to this page."""
    return (f"<form method='post' style='margin-top:14px'><input type='hidden' name='t' value='{html.escape(token)}'>"
            "<label class='muted'>Comment (needed to return or reject)</label><textarea name='comment' maxlength='900'></textarea>"
            "<p><button class='ap' name='action' value='APPROVE'>Approve</button>"
            "<button class='rt' name='action' value='RETURN'>Return to the maker</button>"
            "<button class='rj' name='action' value='REJECT'>Reject</button></p></form>")


def _connector(t: Dict[str, Any]):
    from app.services.approvals import registry
    try:
        return registry.get(t.get("k") or "")
    except ValueError:
        raise BadLink("This link is for a module that no longer uses approvals.")


def page(engine, token: str) -> Tuple[str, str, int]:
    """(title, html, status) of the review page a mail's link opens — drawn by the token's module."""
    try:
        t = read(token)
        return _connector(t).mail_page(engine, t, token)
    except BadLink as e:
        return "Link cannot be used", page_html("ARS approval", _bad(e)), 200 if e.done else 410


def decide_page(engine, token: str, action: str, comment: str) -> Tuple[str, str, int]:
    """A button of the review page: the decision as the link's person, checked again now by the module."""
    try:
        t = read(token)
        return _connector(t).mail_decide(engine, t, token, action, comment)
    except BadLink as e:
        return "Not done", page_html("ARS approval", _bad(e)), 200 if e.done else 410


def _bad(e: BadLink) -> str:
    cls, head = ("ok", "Nothing to do") if e.done else ("bad", "This link cannot be used")
    return f"<h1>{head}</h1><p class='{cls}'>{html.escape(str(e))}</p>"
