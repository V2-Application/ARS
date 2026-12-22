"""
Get Data — an e-mail when a sync run fails, and again when the job loads again.

Who: the addresses in GD_SETTING FAIL_MAIL_TO (one list for the whole module, set on the
Sync Jobs page, shared by every server), plus any address written in the incident's
Owner on the Failure Tracker. Empty list and no owner address = no mail.

When:
  • FAILED — a run ends 'failed', AUTO or MANUAL (execute_run). When the job retries it
    (AUTO, first attempt, Retry on fail) the subject says when; a failed retry says so.
  • FAILED — a run that stopped responding is closed as failed (reconcile_stale, or a new
    run taking over its stale lock in start_run).
  • RESOLVED — the first successful run after failures (the retry, the next schedule, a
    source change or someone's Run now): who resumed it and when, how long the job was
    down, how many runs failed and why, and the incident's review state.
  'stopped' and 'skipped' runs never mail.

Links (clickable): the run itself (Run History opens on it) and the incident on the Failure
Tracker. The address they start with: Settings › Email "app_url", else GD_SETTING
FAIL_MAIL_LINK — the address ARS was open on when someone saved the mail list on Sync Jobs
(changeable there). Without either the mail names the pages instead.

How: the SMTP of Settings › Email (report_delivery._smtp_config), only while that has a
server and "Enable Notifications" is ticked — the same switch as the CONT% Plan mails. Sent
from a daemon thread after the run is recorded, so a mail problem never changes or slows a
run. The outcome is written on the run (GD_RUN.MAIL_STATUS SENT / FAILED / NOT_SENT,
MAIL_NOTE = to whom or why not) and shown in Run History.
Spec: frontend/public/docs/manual/get_data.md.
"""
from __future__ import annotations

import html
import re
import smtplib
import threading
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit

from loguru import logger
from sqlalchemy import text

from app.core import ist_time
from app.core.ist_time import STEP1
from app.database.session import get_data_engine
from app.services.get_data_schema import RUN_TABLE, SETTING_TABLE, ensure_tables
from app.services.get_data_snowflake import GetDataError

SYNC = False                      # tests: send inline instead of in a thread
SETTING_KEY = "FAIL_MAIL_TO"
LINK_KEY = "FAIL_MAIL_LINK"
MAX_ADDRESSES = 30
IST = timedelta(hours=5, minutes=30)
_EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")
_EMAIL_FIND = re.compile(r"[^@\s,;<>()]+@[^@\s,;<>()]+\.[^@\s,;<>()]+")
_SPLIT_RE = re.compile(r"[,;\s]+")


# ── addresses ────────────────────────────────────────────────────────────────
def clean_addresses(value: Any) -> List[str]:
    """Addresses from a string (comma, semicolon, space or new line between them) or a
    list. Duplicates (any case) dropped, order kept. A bad address is refused by name."""
    parts = value if isinstance(value, (list, tuple)) else _SPLIT_RE.split(str(value or ""))
    out: List[str] = []
    seen = set()
    bad: List[str] = []
    for p in parts:
        a = str(p or "").strip().strip("<>").strip()
        if not a:
            continue
        if not _EMAIL_RE.match(a):
            bad.append(a)
            continue
        if a.lower() not in seen:
            seen.add(a.lower())
            out.append(a)
    if bad:
        raise GetDataError("Not an e-mail address: " + ", ".join(bad[:5]) + (" …" if len(bad) > 5 else ""))
    if len(out) > MAX_ADDRESSES:
        raise GetDataError(f"At most {MAX_ADDRESSES} addresses.")
    return out


def addresses_in(textval: Any) -> List[str]:
    """E-mail addresses written anywhere in a free text (the Owner of an incident)."""
    return list(dict.fromkeys(a.strip(".") for a in _EMAIL_FIND.findall(str(textval or ""))))


def _setting(key: str) -> Optional[Dict[str, Any]]:
    ensure_tables()
    with get_data_engine().connect() as c:
        r = c.execute(text(f"""
            SELECT SETTING_VALUE, UPDATED_BY, UPDATED_AT FROM {SETTING_TABLE} WHERE SETTING_KEY = :k
        """), {"k": key}).mappings().fetchone()
    return dict(r) if r else None


def _stored() -> Optional[Dict[str, Any]]:
    return _setting(SETTING_KEY)


def _put(key: str, value: str, user: str) -> None:
    ensure_tables()
    with get_data_engine().begin() as c:
        c.execute(text(f"""
            MERGE {SETTING_TABLE} AS t
            USING (SELECT CAST(:k AS NVARCHAR(64)) AS SETTING_KEY) AS s ON t.SETTING_KEY = s.SETTING_KEY
            WHEN MATCHED THEN UPDATE SET SETTING_VALUE = :v, UPDATED_BY = :u, UPDATED_AT = {ist_time.db_now(STEP1)}
            WHEN NOT MATCHED THEN INSERT (SETTING_KEY, SETTING_VALUE, UPDATED_BY, UPDATED_AT)
                VALUES (:k, :v, :u, {ist_time.db_now(STEP1)});
        """), {"k": key, "v": value, "u": user})


def recipients() -> List[str]:
    """The saved list; a value that no longer parses keeps its good addresses."""
    r = _stored()
    raw = (r or {}).get("SETTING_VALUE") or ""
    good = []
    for p in _SPLIT_RE.split(raw):
        try:
            good += clean_addresses(p)
        except GetDataError:
            pass
    return list(dict.fromkeys(good))


def save_recipients(value: Any, user: str) -> List[str]:
    addrs = clean_addresses(value)
    _put(SETTING_KEY, ", ".join(addrs), user)
    logger.info(f"[get-data] failure mail list set to {len(addrs)} address(es) by {user}")
    return addrs


# ── where the links point ────────────────────────────────────────────────────
def clean_link(value: Any) -> str:
    """scheme://host[:port] of an address ARS is opened on ('' = none)."""
    s = str(value or "").strip()
    if not s:
        return ""
    if not re.match(r"^https?://", s, re.I):
        s = "http://" + s
    u = urlsplit(s)
    if not u.hostname or " " in s:
        raise GetDataError(f"Not a web address: {value}")
    return f"{u.scheme.lower()}://{u.netloc}"


def save_link(value: Any, user: str) -> str:
    link = clean_link(value)
    _put(LINK_KEY, link, user)
    logger.info(f"[get-data] failure mail links now open {link or '(none)'} — set by {user}")
    return link


def link_base() -> Tuple[str, Optional[str]]:
    """(address the links start with, where it comes from: 'email' | 'get_data' | None)."""
    app_url = str(_email_settings().get("app_url") or "").strip().rstrip("/")
    if app_url:
        return app_url, "email"
    try:
        r = _setting(LINK_KEY)
        v = (r or {}).get("SETTING_VALUE") or ""
        if v:
            return v.rstrip("/"), "get_data"
    except Exception as e:
        logger.debug(f"[get-data] mail link not read: {e}")
    return "", None


def settings_view() -> Dict[str, Any]:
    """For the Sync Jobs page: the list, who set it, where links point, whether mail can go out."""
    r = None
    try:
        r = _stored()
    except Exception as e:
        logger.warning(f"[get-data] failure mail list not read: {e}")
    try:
        to = recipients() if r else []
    except Exception:
        to = []
    base, src = link_base()
    return {"fail_mail_to": to, "fail_mail_by": (r or {}).get("UPDATED_BY"),
            "fail_mail_at": _iso((r or {}).get("UPDATED_AT")), "mail_link": base, "mail_link_from": src,
            "mail": mail_state()}


# ── Settings › Email ─────────────────────────────────────────────────────────
def _email_settings() -> Dict[str, Any]:
    try:
        from app.api.v1.endpoints.settings import load_app_settings
        return (load_app_settings() or {}).get("email") or {}
    except Exception:
        return {}


def mail_state() -> Dict[str, Any]:
    """{smtp: a server is set, enabled: Enable Notifications ticked}."""
    try:
        from app.services.report_delivery import _smtp_config
        host = bool(_smtp_config().get("host"))
    except Exception:
        host = False
    return {"smtp": host, "enabled": bool(_email_settings().get("notifications_enabled"))}


def deliver(to: List[str], subject: str, body_text: str, body_html: str) -> Tuple[str, Optional[str]]:
    """(SENT / FAILED / NOT_SENT, why). Tests and the review server replace this."""
    from app.services.report_delivery import _smtp_config
    smtp = _smtp_config()
    if not smtp.get("host"):
        return "NOT_SENT", "SMTP is not set up (Settings › Email)"
    if not _email_settings().get("notifications_enabled"):
        return "NOT_SENT", "notifications are off (Settings › Email › Enable Notifications)"
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp.get("from") or smtp.get("user") or "ars@localhost"
    msg["To"] = ", ".join(to)
    msg.set_content(body_text)
    msg.add_alternative(body_html, subtype="html")
    try:
        with smtplib.SMTP(smtp["host"], smtp["port"], timeout=30) as s:
            if smtp.get("use_tls"):
                s.starttls()
            if smtp.get("user"):
                s.login(smtp["user"], smtp["password"])
            s.send_message(msg, to_addrs=to)
        return "SENT", None
    except Exception as e:
        return "FAILED", str(e)[:400]


# ── the mails ────────────────────────────────────────────────────────────────
def _dt(v: Any) -> Optional[datetime]:
    """A stored Get Data time as naive IST wall time (a zoned value is converted)."""
    if isinstance(v, str) and v:
        try:
            v = datetime.fromisoformat(v[:-1] + "+00:00" if v.endswith("Z") else v)
        except ValueError:
            return None
    if not isinstance(v, datetime):
        return None
    if v.tzinfo:
        return v.astimezone(ist_time.IST).replace(tzinfo=None)
    return v + ist_time.stored_offset(STEP1)


def _iso(v: Any) -> Any:
    """A Get Data stamp as zoned IST ISO, whichever clock it was stored in."""
    return ist_time.stamp_iso(v.replace(microsecond=0), STEP1) if isinstance(v, datetime) else v


def _ist(v: Any, with_date: bool = True) -> str:
    d = _dt(v)
    if not d:
        return "—"
    t = d
    return t.strftime("%d %b %Y, %H:%M IST") if with_date else t.strftime("%H:%M IST")


def _ist_day(v: Any) -> str:
    d = _dt(v)
    return d.strftime("%Y-%m-%d") if d else ""


def _dur(ms: Any) -> str:
    if ms is None:
        return "—"
    s = int(int(ms) // 1000)
    return f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s"


def _span(minutes: Any) -> str:
    if minutes is None:
        return "—"
    m = int(minutes)
    d, rem = divmod(m, 1440)
    h, mm = divmod(rem, 60)
    return " ".join(p for p in (f"{d}d" if d else "", f"{h}h" if h else "", f"{mm}m" if (mm or not (d or h)) else "") if p)


def _host() -> str:
    try:
        from app.services.background_duties import host_name
        return host_name()
    except Exception:
        return "unknown"


def _who(run: Dict[str, Any]) -> str:
    by = str(run.get("TRIGGERED_BY") or "").strip()
    if run.get("RUN_TYPE") == "MANUAL":
        return f"{by or 'a user'} (Run now)"
    if int(run.get("ATTEMPT") or 1) > 1:
        return f"{by or 'scheduler'} (automatic retry)"
    return f"{by or 'scheduler'} (schedule)" if by in ("", "scheduler") else f"{by} (AUTO)"


def links(run: Dict[str, Any], incident: Optional[Dict[str, Any]], base: str) -> List[Tuple[str, str]]:
    """[(label, url)] — the run on Run History, the incident on the Failure Tracker."""
    if not base:
        return []
    if not run.get("RUN_ID"):                     # the test mail: no real run
        return [("Open Run History", f"{base}/get-data/runs")]
    out = [(f"Open run #{run.get('RUN_ID')}",
            f"{base}/get-data/runs?job_id={run.get('JOB_ID')}&run_id={run.get('RUN_ID')}"
            + (f"&date={_ist_day(run.get('STARTED_AT'))}" if _ist_day(run.get("STARTED_AT")) else ""))]
    if incident:
        out.append((f"Open incident #{incident['INCIDENT']} in the Failure Tracker",
                    f"{base}/get-data/failures?incident={incident['INCIDENT']}"))
    return out


def compose(run: Dict[str, Any], kind: str, retry_at: Optional[datetime] = None,
            base_url: str = "", host: str = "", incident: Optional[Dict[str, Any]] = None
            ) -> Tuple[str, str, str]:
    """(subject, text, html). kind = failed | resolved. incident = get_data_failures.incident_of_run."""
    name = run.get("JOB_NAME") or f"Job {run.get('JOB_ID')}"
    rid = run.get("RUN_ID")
    attempt = int(run.get("ATTEMPT") or 1)
    inc = incident or {}
    fails = int(inc.get("FAILS") or 1)
    rows: List[Tuple[str, str]] = []
    if kind == "resolved":
        subject = f"[ARS Get Data] RESOLVED: {name} is loading again (run #{rid})"
        lead = f"“{name}” loaded successfully again — the failure is resolved."
        rows += [
            ("Resumed by", _who(run)),
            ("Resumed at", _ist(run.get("COMPLETED_AT") or run.get("STARTED_AT"))),
            ("Run", f"#{rid} · took {_dur(run.get('DURATION_MS'))}"
                    + (f" · {int(run['ROWS_LOADED']):,} rows loaded" if run.get("ROWS_LOADED") is not None else "")),
            ("Failing since", _ist(inc.get("FIRST_FAILED_AT"))),
            ("Down for", _span(inc.get("DOWN_MIN"))),
            ("Failed runs", f"{fails} — {inc.get('RUN_IDS') or '—'}"),
            ("Reason", inc.get("REASON_LABEL") or "—"),
            ("Source → local table", f"{run.get('SOURCE_OBJECT') or '—'} → {run.get('TARGET_TABLE') or '—'}"),
            ("Review", _review_line(inc)),
        ]
        message = str(inc.get("MESSAGE") or "").strip() or "—"
        box_title = "Last error"
    else:
        subject = f"[ARS Get Data] FAILED: {name} (run #{rid})"
        if retry_at:
            subject += f" — retrying at {_ist(retry_at, with_date=False)}"
            lead = f"“{name}” failed. It will retry once at {_ist(retry_at)}."
        elif run.get("RUN_TYPE") == "AUTO" and attempt > 1:
            subject += " — the retry failed too"
            lead = f"The automatic retry of “{name}” failed too. No more retries until its next run."
        else:
            lead = f"“{name}” failed."
        if fails > 1:
            lead += f" It has failed {fails} runs in a row since {_ist(inc.get('FIRST_FAILED_AT'))}."
        trig = _who(run) + (" · full reload" if run.get("FULL_RELOAD") else "")
        rows += [
            ("Job", f"{name} (job {run.get('JOB_ID')})"),
            ("Run", f"#{rid}"),
            ("Source → local table", f"{run.get('SOURCE_OBJECT') or '—'} → {run.get('TARGET_TABLE') or '—'}"),
            ("Started by", trig),
            ("Started", _ist(run.get("STARTED_AT"))),
            ("Ended", _ist(run.get("COMPLETED_AT"))),
            ("Time taken", _dur(run.get("DURATION_MS"))),
            ("Server", host or "unknown"),
        ]
        if inc:
            rows.append(("Reason", inc.get("REASON_LABEL") or "—"))
            if fails > 1:
                rows.append(("Failed runs", f"{fails} — {inc.get('RUN_IDS')}"))
            if inc.get("REVIEW_STATUS") and inc.get("REVIEW_STATUS") != "PENDING":
                rows.append(("Review", _review_line(inc)))
        message = str(run.get("MESSAGE") or "").strip() or "—"
        box_title = "What happened"
    lk = links(run, inc or None, base_url)
    where = "  ".join(f"{label}: {url}" for label, url in lk) if lk else \
        "ARS › Get Data › Run History and › Failure Tracker"

    text_lines = [lead, ""] + [f"{k}: {v}" for k, v in rows]
    text_lines += ["", f"{box_title}: {message}", ""] + ([f"{label}: {url}" for label, url in lk] or [f"See {where}"])
    body_text = "\n".join(text_lines)

    e = html.escape
    trs = "".join(f"<tr><td style='padding:3px 12px 3px 0;color:#6b7280;white-space:nowrap;vertical-align:top'>{e(k)}</td>"
                  f"<td style='padding:3px 0;color:#111827'>{e(v)}</td></tr>" for k, v in rows)
    tone = "#b91c1c" if kind == "failed" else "#15803d"
    box_bg = "#fef2f2" if kind == "failed" else "#f9fafb"
    box_line = "#fecaca" if kind == "failed" else "#e5e7eb"
    buttons = "".join(
        f"<a href='{e(url)}' style='display:inline-block;margin:0 8px 8px 0;padding:7px 14px;border-radius:6px;"
        f"background:{'#4f46e5' if i == 0 else '#ffffff'};color:{'#ffffff' if i == 0 else '#4f46e5'};"
        f"border:1px solid #4f46e5;text-decoration:none;font-size:13px;font-weight:600'>{e(label)}</a>"
        for i, (label, url) in enumerate(lk))
    more = buttons or f"<p style='margin:0;font-size:13px'>See {e(where)}.</p>"
    body_html = (
        "<div style='font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#111827'>"
        f"<p style='margin:0 0 12px;font-weight:600;color:{tone}'>{e(lead)}</p>"
        f"<table style='border-collapse:collapse;font-size:13px'>{trs}</table>"
        f"<div style='margin:12px 0 4px;font-size:12px;color:#6b7280'>{e(box_title)}</div>"
        f"<div style='margin:0 0 14px;padding:8px 12px;border-radius:6px;background:{box_bg};"
        f"border:1px solid {box_line};font-size:13px;white-space:pre-wrap'>{e(message)}</div>"
        f"<div>{more}</div>"
        "<p style='margin:16px 0 0;font-size:11px;color:#9ca3af'>Sent by ARS Get Data. The list of "
        "people who get this mail is on Get Data › Sync Jobs; the incident's root cause and fix go in "
        "the Failure Tracker.</p></div>")
    return subject, body_text, body_html


def _review_line(inc: Dict[str, Any]) -> str:
    st = inc.get("REVIEW_LABEL") or "To review"
    bits = [st]
    if inc.get("OWNER"):
        bits.append(f"owner {inc['OWNER']}")
    if inc.get("ROOT_CAUSE"):
        bits.append(f"root cause: {inc['ROOT_CAUSE']}")
    elif (inc.get("REVIEW_STATUS") or "PENDING") == "PENDING":
        bits.append("write the root cause and the permanent fix in the Failure Tracker")
    return " — ".join(bits)


def _load_run(run_id: int) -> Optional[Dict[str, Any]]:
    with get_data_engine().connect() as c:
        r = c.execute(text(f"""
            SELECT RUN_ID, JOB_ID, JOB_NAME, SOURCE_OBJECT, TARGET_TABLE, RUN_TYPE, TRIGGERED_BY,
                   ATTEMPT, FULL_RELOAD, STATUS, STARTED_AT, COMPLETED_AT, DURATION_MS,
                   ROWS_LOADED, MESSAGE
            FROM {RUN_TABLE} WHERE RUN_ID = :id
        """), {"id": run_id}).mappings().fetchone()
    return dict(r) if r else None


def _incident(run_id: int) -> Optional[Dict[str, Any]]:
    try:
        from app.services import get_data_failures as gdf
        return gdf.incident_of_run(run_id)
    except Exception as e:
        logger.warning(f"[get-data] run {run_id}: incident not read: {e}")
        return None


def _record(run_id: int, status: str, note: Optional[str]) -> None:
    with get_data_engine().begin() as c:
        c.execute(text(f"UPDATE {RUN_TABLE} SET MAIL_STATUS = :s, MAIL_NOTE = :n WHERE RUN_ID = :id"),
                  {"s": status, "n": (note or None) and note[:500], "id": run_id})


def _one(run_id: int, kind: str, retry_at: Optional[datetime]) -> Optional[str]:
    """Send one mail about a run. kind = failed | success (resolved only if it ended failures)."""
    inc = _incident(run_id)
    if kind == "success":
        if not inc or inc.get("RESUMED_RUN_ID") != int(run_id):
            return None                           # an ordinary success — nothing to tell
        kind = "resolved"
    try:
        to = recipients()
    except Exception as e:
        logger.warning(f"[get-data] run {run_id}: failure mail list not read: {e}")
        return None
    to = list(dict.fromkeys(to + addresses_in((inc or {}).get("OWNER"))))
    label = "resolved mail" if kind == "resolved" else "failure mail"
    if not to:
        _record(run_id, "NOT_SENT", f"{label}: no addresses set (Get Data › Sync Jobs › Mail when a run fails)")
        return "NOT_SENT"
    run = _load_run(run_id)
    if not run:
        return None
    subject, body_text, body_html = compose(run, kind, retry_at, link_base()[0], _host(), inc)
    status, why = deliver(to, subject, body_text, body_html)
    note = (f"{label} to " + ", ".join(to)) if status == "SENT" else f"{label}: {why}"
    _record(run_id, status, note)
    logger.info(f"[get-data] run {run_id}: {label} {status}{' — ' + why if why else ''}")
    return status


def _run(items: List[Tuple[int, str, Optional[datetime]]]) -> None:
    for run_id, kind, retry_at in items:
        try:
            _one(run_id, kind, retry_at)
        except Exception as e:                     # never let a mail break anything
            logger.warning(f"[get-data] run {run_id}: {kind} mail failed: {e}")


def _queue(items: List[Tuple[int, str, Optional[datetime]]]) -> None:
    if not items:
        return
    if SYNC:
        _run(items)
    else:
        threading.Thread(target=_run, args=(items,), name="GdFailMail", daemon=True).start()


def run_failed(run_id: int, retry_at: Optional[datetime] = None) -> None:
    """A run ended 'failed' (retry_at = when the job retries it, if it does)."""
    _queue([(int(run_id), "failed", retry_at)])


def runs_failed(run_ids: Iterable[int]) -> None:
    """Runs closed as failed because they stopped responding."""
    _queue([(int(r), "failed", None) for r in run_ids])


def run_succeeded(run_id: int) -> None:
    """A run loaded successfully — mails RESOLVED when it ended a run of failures."""
    _queue([(int(run_id), "success", None)])


def send_test(to: Any = None, user: Optional[str] = None) -> Dict[str, Any]:
    """Send a sample failure mail now (to the given list, else the saved one)."""
    addrs = clean_addresses(to) if to not in (None, "", []) else recipients()
    if not addrs:
        raise GetDataError("Add at least one address first.")
    now = ist_time.py_now(STEP1).replace(microsecond=0)     # on Get Data's stored clock, like a real run
    sample = {"RUN_ID": 0, "JOB_ID": 0, "JOB_NAME": "TEST — sample job", "SOURCE_OBJECT": "DB.SCHEMA.V_SAMPLE",
              "TARGET_TABLE": "GD_SF_SAMPLE", "RUN_TYPE": "MANUAL", "TRIGGERED_BY": user or "a user",
              "ATTEMPT": 1, "STARTED_AT": now - timedelta(seconds=12), "COMPLETED_AT": now,
              "DURATION_MS": 12000,
              "MESSAGE": "This is a test of the Get Data failure mail. No job failed."}
    subject, body_text, body_html = compose(sample, "failed", None, link_base()[0], _host())
    subject = subject.replace("FAILED:", "TEST:")
    status, why = deliver(addrs, subject, body_text, body_html)
    logger.info(f"[get-data] test failure mail by {user} to {len(addrs)} address(es): {status}{' — ' + why if why else ''}")
    if status != "SENT":
        raise GetDataError(f"Test mail not sent: {why}")
    return {"status": status, "to": addrs}
