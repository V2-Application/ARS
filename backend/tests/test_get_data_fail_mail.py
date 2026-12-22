"""Get Data · failure mail, resolved mail and Failure Tracker: who gets a mail, when it
goes, what it says and links to, how failures group into incidents and why, and that a
mail problem never touches a run. No mail is ever sent — deliver is replaced."""
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException

from app.api.v1.endpoints import get_data as ep
from app.services import get_data_failures as gdf
from app.services import get_data_notify as gdn
from app.services import get_data_sync_service as svc
from app.services.get_data_snowflake import GetDataError


# ── a fake engine: every statement is logged, answers come from a handler ─────
class _Result:
    def __init__(self, rows):
        self.rows = rows or []

    def mappings(self):
        return self

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows

    def scalar(self):
        r = self.fetchone()
        return list(r.values())[0] if isinstance(r, dict) else (r[0] if r else None)


class _Conn:
    def __init__(self, eng):
        self.eng = eng

    def execute(self, stmt, params=None):
        sql = str(stmt)
        self.eng.log.append((sql, params or {}))
        return _Result(self.eng.answer(sql, params or {}))


class _Engine:
    def __init__(self, answer=None):
        self.log = []
        self.answer = answer or (lambda sql, p: [])

    def _ctx(self):
        eng = self

        class Ctx:
            def __enter__(self):
                return _Conn(eng)

            def __exit__(self, *a):
                return False
        return Ctx()

    begin = connect = _ctx


@pytest.fixture(autouse=True)
def _no_threads(monkeypatch):
    monkeypatch.setattr(gdn, "SYNC", True)
    monkeypatch.setattr(gdn, "ensure_tables", lambda *a, **k: None)
    monkeypatch.setattr(gdf, "ensure_tables", lambda *a, **k: None)
    monkeypatch.setattr(svc, "ensure_tables", lambda *a, **k: None)


T0 = datetime(2026, 11, 10, 1, 30)          # 07:00 IST


def _run(**kw):
    r = {"RUN_ID": 394, "JOB_ID": 38, "JOB_NAME": "MSA_STOCK", "SOURCE_OBJECT": "V2RETAIL.ARS_GETDATA.V_GD_MSA",
         "TARGET_TABLE": "GD_SF_MSA", "RUN_TYPE": "AUTO", "TRIGGERED_BY": "scheduler", "ATTEMPT": 1,
         "FULL_RELOAD": 0, "STATUS": "failed", "STARTED_AT": T0,
         "COMPLETED_AT": T0 + timedelta(seconds=20), "DURATION_MS": 20000, "ROWS_LOADED": None,
         "MESSAGE": "Count mismatch: Snowflake 324,682, loaded 300,000 <b>"}
    r.update(kw)
    return r


# ── addresses + link ─────────────────────────────────────────────────────────
def test_addresses_split_trim_and_dedupe():
    got = gdn.clean_addresses(" a@x.com, b@y.in;\nA@X.com  c@z.org ")
    assert got == ["a@x.com", "b@y.in", "c@z.org"]
    assert gdn.clean_addresses(["a@x.com", "", " b@y.in "]) == ["a@x.com", "b@y.in"]
    assert gdn.clean_addresses("") == []


@pytest.mark.parametrize("value,msg", [
    ("a@x.com, not-an-address", "not-an-address"),
    ("a@x", "a@x"),
    (", ".join(f"u{i}@x.com" for i in range(31)), "At most 30"),
])
def test_bad_addresses_are_refused_by_name(value, msg):
    with pytest.raises(GetDataError, match=msg):
        gdn.clean_addresses(value)


def test_owner_addresses_are_found_in_free_text():
    assert gdn.addresses_in("Ravi (ravi@x.com), ops@y.in.") == ["ravi@x.com", "ops@y.in"]
    assert gdn.addresses_in("Ravi") == [] and gdn.addresses_in(None) == []


@pytest.mark.parametrize("value,want", [
    ("http://192.168.150.249:3001/get-data/runs?x=1", "http://192.168.150.249:3001"),
    ("ars.example.com", "http://ars.example.com"),
    ("HTTPS://Ars.Example.com/", "https://Ars.Example.com"),
    ("", ""),
])
def test_link_address_keeps_scheme_host_port(value, want):
    assert gdn.clean_link(value) == want


def test_link_address_refuses_junk():
    with pytest.raises(GetDataError, match="Not a web address"):
        gdn.clean_link("http://")


def test_saved_list_keeps_its_good_addresses(monkeypatch):
    monkeypatch.setattr(gdn, "_stored", lambda: {"SETTING_VALUE": "a@x.com, junk, b@y.in"})
    assert gdn.recipients() == ["a@x.com", "b@y.in"]


def test_saving_the_list_upserts_the_clean_value(monkeypatch):
    eng = _Engine()
    monkeypatch.setattr(gdn, "get_data_engine", lambda: eng)
    with pytest.raises(GetDataError):
        gdn.save_recipients("a@x.com, bad", "tester")
    assert eng.log == []
    gdn.save_recipients("a@x.com; b@y.in", "tester")
    sql, p = eng.log[-1]
    assert "MERGE GD_SETTING" in sql and p == {"k": "FAIL_MAIL_TO", "v": "a@x.com, b@y.in", "u": "tester"}


def test_link_base_prefers_settings_email_app_url(monkeypatch):
    monkeypatch.setattr(gdn, "_setting", lambda k: {"SETTING_VALUE": "http://10.0.0.5:3001"})
    monkeypatch.setattr(gdn, "_email_settings", lambda: {"app_url": "https://ars.example/"})
    assert gdn.link_base() == ("https://ars.example", "email")
    monkeypatch.setattr(gdn, "_email_settings", lambda: {})
    assert gdn.link_base() == ("http://10.0.0.5:3001", "get_data")
    monkeypatch.setattr(gdn, "_setting", lambda k: None)
    assert gdn.link_base() == ("", None)


# ── reasons + incidents ──────────────────────────────────────────────────────
@pytest.mark.parametrize("message,code", [
    ("SnowflakeError: Cannot read Snowflake private key file 'C:\\Users\\x\\.snowflake\\k.p8' on HOPC575: [Errno 2]", "SF_KEY"),
    ("SnowflakeError: snowflake-connector-python is not installed on the server  run: pip install ...", "SOFTWARE"),
    ("SnowflakeError: Snowflake connection failed: 250001: Could not connect to Snowflake backend", "SF_CONNECT"),
    ("Snowflake returned 0 rows from V2RETAIL.X, but GD_SF_X has 11,810,153. The run was stopped", "EMPTY"),
    ("Stopped responding (server restart or crash). The live table was not changed", "STALE"),
    ("OperationalError: ('08S01', '[08S01] [Microsoft][ODBC Driver 18 for SQL Server]TCP Provider", "SQLSERVER"),
    ("Count mismatch: Snowflake 10, loaded 9", "CHECK"),
    ("The job was deleted before the run started.", "SETUP"),
    ("something nobody has seen", "OTHER"),
])
def test_reasons_are_read_from_the_message(message, code):
    assert gdf.classify(message)[0] == code


def _r(rid, status, job=38, minutes=0, **kw):
    r = {"RUN_ID": rid, "JOB_ID": job, "JOB_NAME": f"JOB{job}", "TARGET_TABLE": f"GD_SF_{job}",
         "SOURCE_OBJECT": "S", "RUN_TYPE": "AUTO", "TRIGGERED_BY": "scheduler", "ATTEMPT": 1, "STATUS": status,
         "STARTED_AT": T0 + timedelta(minutes=minutes), "COMPLETED_AT": T0 + timedelta(minutes=minutes, seconds=30),
         "ROWS_LOADED": 5 if status == "success" else None,
         "MESSAGE": "SnowflakeError: Snowflake connection failed: 250001" if status == "failed" else "Loaded."}
    r.update(kw)
    return r


def test_failures_group_into_incidents_until_the_next_success():
    runs = [_r(1, "success"), _r(2, "failed", minutes=10), _r(3, "stopped", minutes=20),
            _r(4, "failed", minutes=25, ATTEMPT=2, MESSAGE="Count mismatch"), _r(6, "failed", job=40, minutes=26),
            _r(5, "success", minutes=70, RUN_TYPE="MANUAL", TRIGGERED_BY="superadmin"),
            _r(7, "failed", minutes=200), _r(8, "skipped", minutes=210)]
    inc = {i["INCIDENT"]: i for i in gdf.streaks(runs)}
    assert sorted(inc) == [2, 6, 7]
    a = inc[2]
    assert a["FAILS"] == 2 and [r["RUN_ID"] for r in a["RUNS"]] == [2, 4]
    assert a["STATE"] == "RESUMED" and a["RESUMED_RUN_ID"] == 5 and a["RESUMED_BY"] == "superadmin (Run now)"
    assert a["DOWN_MIN"] == 60 and a["REASON"] == "CHECK" and a["FIRST_REASON"] == "SF_CONNECT"
    assert inc[7]["STATE"] == "FAILING" and inc[7]["RESUMED_AT"] is None and inc[6]["JOB_ID"] == 40


@pytest.mark.parametrize("run,want", [
    ({"RUN_TYPE": "MANUAL", "TRIGGERED_BY": "ravi"}, "ravi (Run now)"),
    ({"RUN_TYPE": "AUTO", "TRIGGERED_BY": "scheduler", "ATTEMPT": 2}, "scheduler (automatic retry)"),
    ({"RUN_TYPE": "AUTO", "TRIGGERED_BY": "scheduler"}, "scheduler (schedule)"),
    ({"RUN_TYPE": "AUTO", "TRIGGERED_BY": "change · ET_STOCK 07:49 IST"}, "change · ET_STOCK 07:49 IST (AUTO)"),
])
def test_who_resumed(run, want):
    assert gdf._who(run) == want


def test_report_keeps_open_incidents_from_before_the_dates(monkeypatch):
    old = T0 - timedelta(days=20)
    runs = [_r(1, "failed", minutes=-20 * 1440),                       # old, still failing → kept
            _r(2, "failed", job=40, minutes=-20 * 1440), _r(3, "success", job=40, minutes=-20 * 1440 + 5),  # old, resumed
            _r(4, "failed", job=41), _r(5, "success", job=41, minutes=30)]                               # in range
    monkeypatch.setattr(gdf, "_runs", lambda since, job: runs)
    monkeypatch.setattr(gdf, "_reviews", lambda ids: {2: {"REVIEW_STATUS": "FIXED", "ROOT_CAUSE": "key file"}})
    monkeypatch.setattr(gdf, "_jobs", lambda: {38: True, 40: True, 41: True})
    out = gdf.report("2026-11-09", "2026-11-10")
    got = {i["INCIDENT"]: i for i in out["items"]}
    assert sorted(got) == [1, 4]                       # #2 is old, resumed and fixed → dropped
    assert got[1]["IN_RANGE"] is False and got[1]["OPEN"] is True
    assert got[4]["IN_RANGE"] is True and got[4]["REVIEW_LABEL"] == "To review"
    assert out["summary"]["failing"] == 1 and out["summary"]["resumed"] == 1 and out["summary"]["to_review"] == 2
    assert old.date() < T0.date()


def test_a_deleted_job_never_stays_failing(monkeypatch):
    monkeypatch.setattr(gdf, "_runs", lambda since, job: [_r(1, "failed", job=3), _r(2, "failed", job=38)])
    monkeypatch.setattr(gdf, "_reviews", lambda ids: {})
    monkeypatch.setattr(gdf, "_jobs", lambda: {38: False})
    got = {i["INCIDENT"]: i for i in gdf.report("2026-11-10", "2026-11-10")["items"]}
    assert got[1]["STATE"] == "DELETED" and got[1]["JOB_EXISTS"] is False
    assert got[1]["OPEN"] is True                      # still to review
    assert got[2]["STATE"] == "FAILING" and got[2]["JOB_ENABLED"] is False


def test_bulk_review_checks_every_incident_before_writing_any(monkeypatch):
    eng = _Engine()
    monkeypatch.setattr(gdf, "get_data_engine", lambda: eng)
    monkeypatch.setattr(gdf, "_runs", lambda *a: [_r(1, "failed"), _r(2, "failed"), _r(3, "success"),
                                                  _r(4, "failed", job=40)])
    monkeypatch.setattr(gdf, "_reviews", lambda ids: {4: {"REVIEW_STATUS": "FIXED", "ROOT_CAUSE": "old"}})
    with pytest.raises(GetDataError, match="#2"):          # #2 is inside incident #1
        gdf.save_reviews([1, 2], {"owner": "x"}, "tester")
    with pytest.raises(GetDataError, match="Incident #1: Write the root cause"):
        gdf.save_reviews([4, 1], {"review_status": "NO_ACTION"}, "tester")
    with pytest.raises(GetDataError, match="Nothing to change"):
        gdf.save_reviews([1], {}, "tester")
    assert eng.log == []
    res = gdf.save_reviews([1, 4], {"review_status": "FIXED", "root_cause": "key file on HOPC575",
                                    "action": "schedules off there"}, "tester")
    assert res == {"changed": 2, "asked": 2}
    merges = [p for sql, p in eng.log if "MERGE GD_FAIL_REVIEW" in sql]
    assert [m["id"] for m in merges] == [1, 4] and merges[1]["jid"] == 40 and merges[1]["rc"] == "key file on HOPC575"


def test_incident_of_a_run_walks_back_to_the_first_failure(monkeypatch):
    rows = [_r(10, "success"), _r(11, "failed", minutes=5), _r(12, "failed", minutes=20), _r(13, "success", minutes=40)]

    def answer(sql, p):
        if "SELECT JOB_ID FROM GD_RUN" in sql:
            return [(38,)]
        if "RUN_ID <= :id" in sql:
            return [r for r in sorted(rows, key=lambda r: -r["RUN_ID"]) if r["RUN_ID"] <= p["id"]]
        if "RUN_ID > :id" in sql:
            return [r for r in rows if r["RUN_ID"] > p["id"]]
        return []
    monkeypatch.setattr(gdf, "get_data_engine", lambda: _Engine(answer))
    monkeypatch.setattr(gdf, "_reviews", lambda ids: {})
    for rid in (11, 12, 13):
        inc = gdf.incident_of_run(rid)
        assert inc["INCIDENT"] == 11 and inc["FAILS"] == 2 and inc["RESUMED_RUN_ID"] == 13
    assert gdf.incident_of_run(10) is None              # a success after a success


# ── review ───────────────────────────────────────────────────────────────────
def test_review_rules():
    assert gdf.clean_review({"owner": "Ravi"}, None)["REVIEW_STATUS"] == "PENDING"
    with pytest.raises(GetDataError, match="root cause"):
        gdf.clean_review({"review_status": "fixed"}, None)
    with pytest.raises(GetDataError, match="Status must be"):
        gdf.clean_review({"review_status": "DONE"}, None)
    with pytest.raises(GetDataError, match="too long"):
        gdf.clean_review({"root_cause": "x" * 1001}, None)
    new = gdf.clean_review({"review_status": "FIXED"}, {"ROOT_CAUSE": "key file missing", "OWNER": "Ravi"})
    assert new == {"REVIEW_STATUS": "FIXED", "ROOT_CAUSE": "key file missing", "ACTION": None, "OWNER": "Ravi"}


def test_saving_a_review_upserts_and_logs_only_changes(monkeypatch):
    eng = _Engine()
    monkeypatch.setattr(gdf, "get_data_engine", lambda: eng)
    monkeypatch.setattr(gdf, "_streak_of", lambda rid: {"INCIDENT": 376, "JOB_ID": 38})
    monkeypatch.setattr(gdf, "_reviews", lambda ids: {376: {"REVIEW_STATUS": "PENDING", "OWNER": "Ravi"}})
    monkeypatch.setattr(gdf, "incident", lambda rid: {"INCIDENT": rid, "REVIEW_LABEL": "x"})
    gdf.save_review(376, {"owner": "Ravi"}, "tester")
    assert eng.log == []                                # nothing changed → nothing written
    gdf.save_review(376, {"review_status": "IN_PROGRESS", "root_cause": "HOPC575 ran it"}, "tester")
    merge, log = eng.log
    assert "MERGE GD_FAIL_REVIEW" in merge[0] and merge[1]["st"] == "IN_PROGRESS" and merge[1]["ow"] == "Ravi"
    assert "INSERT INTO GD_FAIL_REVIEW_LOG" in log[0] and '"field": "REVIEW_STATUS"' in log[1]["ch"]
    assert '"OWNER"' not in log[1]["ch"]


def test_review_of_a_run_that_is_not_an_incident_start_is_refused(monkeypatch):
    monkeypatch.setattr(gdf, "_streak_of", lambda rid: {"INCIDENT": 376, "JOB_ID": 38})
    with pytest.raises(KeyError):
        gdf.save_review(377, {"owner": "x"}, "tester")


# ── the mails ────────────────────────────────────────────────────────────────
INC = {"INCIDENT": 376, "FAILS": 3, "RUN_IDS": "#376, #377, #380", "FIRST_FAILED_AT": "2026-11-05T07:56:00Z",
       "DOWN_MIN": 7 * 1440 + 125, "REASON_LABEL": "Snowflake connection", "MESSAGE": "250001 could not connect",
       "REVIEW_STATUS": "PENDING", "REVIEW_LABEL": "To review", "OWNER": None, "RESUMED_RUN_ID": 394}


def test_failed_mail_with_retry_says_when_and_links_the_run():
    subj, body, html_ = gdn.compose(_run(), "failed", retry_at=T0 + timedelta(minutes=15),
                                    base_url="https://ars.example", host="LENOVO-LA0X1245", incident=INC)
    assert subj == "[ARS Get Data] FAILED: MSA_STOCK (run #394) — retrying at 07:15 IST"
    assert "It will retry once at 10 Nov 2026, 07:15 IST" in body
    assert "It has failed 3 runs in a row since 05 Nov 2026, 13:26 IST" in body
    assert "Started: 10 Nov 2026, 07:00 IST" in body and "Time taken: 20s" in body
    assert "Server: LENOVO-LA0X1245" in body and "Reason: Snowflake connection" in body
    assert "https://ars.example/get-data/runs?job_id=38&run_id=394&date=2026-11-10" in body
    assert "https://ars.example/get-data/failures?incident=376" in body
    assert "href='https://ars.example/get-data/runs?job_id=38&amp;run_id=394&amp;date=2026-11-10'" in html_
    assert "&lt;b&gt;" in html_


def test_failed_retry_and_manual_runs_without_links():
    subj, body, _ = gdn.compose(_run(ATTEMPT=2), "failed")
    assert subj.endswith("— the retry failed too")
    subj, body, _ = gdn.compose(_run(RUN_TYPE="MANUAL", TRIGGERED_BY="superadmin"), "failed")
    assert subj == "[ARS Get Data] FAILED: MSA_STOCK (run #394)"
    assert "Started by: superadmin (Run now)" in body
    assert "See ARS › Get Data › Run History and › Failure Tracker" in body       # no address → no links


def test_resolved_mail_says_who_when_and_how_long():
    run = _run(RUN_ID=394, STATUS="success", RUN_TYPE="MANUAL", TRIGGERED_BY="ravi", ROWS_LOADED=324682,
               MESSAGE="Loaded 324,682 row(s).")
    subj, body, _ = gdn.compose(run, "resolved", base_url="http://10.0.0.5:3001", incident=INC)
    assert subj == "[ARS Get Data] RESOLVED: MSA_STOCK is loading again (run #394)"
    assert "Resumed by: ravi (Run now)" in body and "Resumed at: 10 Nov 2026, 07:00 IST" in body
    assert "324,682 rows loaded" in body and "Down for: 7d 2h 5m" in body
    assert "Failed runs: 3 — #376, #377, #380" in body and "Last error: 250001 could not connect" in body
    assert "write the root cause and the permanent fix in the Failure Tracker" in body
    assert "http://10.0.0.5:3001/get-data/failures?incident=376" in body


# ── sending + what is written on the run ─────────────────────────────────────
def _wire(monkeypatch, to, outcome=("SENT", None), run=None, inc=None):
    eng = _Engine(lambda sql, p: [run or _run()] if "FROM GD_RUN WHERE RUN_ID" in sql else [])
    sent = []
    monkeypatch.setattr(gdn, "get_data_engine", lambda: eng)
    monkeypatch.setattr(gdn, "recipients", lambda: to)
    monkeypatch.setattr(gdn, "link_base", lambda: ("", None))
    monkeypatch.setattr(gdn, "_host", lambda: "HOST")
    monkeypatch.setattr(gdn, "_incident", lambda rid: inc)
    monkeypatch.setattr(gdn, "deliver", lambda t, s, b, h: sent.append((t, s)) or outcome)
    return eng, sent


def _recorded(eng):
    ups = [p for sql, p in eng.log if "SET MAIL_STATUS" in sql]
    return ups[-1] if ups else None


def test_a_failed_run_is_mailed_and_recorded(monkeypatch):
    eng, sent = _wire(monkeypatch, ["a@x.com", "b@y.in"])
    gdn.run_failed(394, T0 + timedelta(minutes=15))
    assert sent == [(["a@x.com", "b@y.in"], "[ARS Get Data] FAILED: MSA_STOCK (run #394) — retrying at 07:15 IST")]
    assert _recorded(eng) == {"s": "SENT", "n": "failure mail to a@x.com, b@y.in", "id": 394}


def test_the_incident_owner_gets_the_mail_too(monkeypatch):
    eng, sent = _wire(monkeypatch, ["a@x.com"], inc={**INC, "OWNER": "Ravi <ravi@x.com>"})
    gdn.run_failed(394)
    assert sent[0][0] == ["a@x.com", "ravi@x.com"]


def test_no_addresses_means_no_mail_but_says_why(monkeypatch):
    eng, sent = _wire(monkeypatch, [])
    gdn.run_failed(394)
    assert sent == []
    assert _recorded(eng)["s"] == "NOT_SENT" and "no addresses" in _recorded(eng)["n"]


def test_a_success_that_ends_failures_mails_resolved(monkeypatch):
    run = _run(STATUS="success", ROWS_LOADED=5)
    eng, sent = _wire(monkeypatch, ["a@x.com"], run=run, inc=INC)
    gdn.run_succeeded(394)
    assert sent == [(["a@x.com"], "[ARS Get Data] RESOLVED: MSA_STOCK is loading again (run #394)")]
    assert _recorded(eng) == {"s": "SENT", "n": "resolved mail to a@x.com", "id": 394}


@pytest.mark.parametrize("inc", [None, {**INC, "RESUMED_RUN_ID": 390}])
def test_an_ordinary_success_sends_nothing(monkeypatch, inc):
    eng, sent = _wire(monkeypatch, ["a@x.com"], run=_run(STATUS="success"), inc=inc)
    gdn.run_succeeded(394)
    assert sent == [] and _recorded(eng) is None


@pytest.mark.parametrize("outcome,status", [
    (("NOT_SENT", "notifications are off (Settings › Email › Enable Notifications)"), "NOT_SENT"),
    (("FAILED", "535 auth failed"), "FAILED"),
])
def test_mail_problems_are_recorded(monkeypatch, outcome, status):
    eng, _ = _wire(monkeypatch, ["a@x.com"], outcome)
    gdn.run_failed(394)
    rec = _recorded(eng)
    assert rec["s"] == status and outcome[1] in rec["n"]


def test_a_mail_crash_never_reaches_the_caller(monkeypatch):
    def boom(*a):
        raise RuntimeError("smtp exploded")
    monkeypatch.setattr(gdn, "_one", boom)
    gdn.run_failed(1)
    gdn.runs_failed([2, 3])
    gdn.run_succeeded(4)


def test_stale_runs_each_get_a_mail(monkeypatch):
    seen = []
    monkeypatch.setattr(gdn, "_one", lambda rid, kind, retry: seen.append((rid, kind, retry)))
    gdn.runs_failed([11, 12])
    assert seen == [(11, "failed", None), (12, "failed", None)]


def test_deliver_needs_a_server_and_notifications_on(monkeypatch):
    from app.services import report_delivery
    monkeypatch.setattr(report_delivery, "_smtp_config", lambda: {"host": ""})
    monkeypatch.setattr(gdn, "_email_settings", lambda: {"notifications_enabled": True})
    assert gdn.deliver(["a@x.com"], "s", "b", "h") == ("NOT_SENT", "SMTP is not set up (Settings › Email)")
    monkeypatch.setattr(report_delivery, "_smtp_config", lambda: {"host": "smtp.x", "port": 587})
    monkeypatch.setattr(gdn, "_email_settings", lambda: {"notifications_enabled": False})
    st, why = gdn.deliver(["a@x.com"], "s", "b", "h")
    assert st == "NOT_SENT" and "Enable Notifications" in why


def test_send_test(monkeypatch):
    sent = []
    monkeypatch.setattr(gdn, "recipients", lambda: [])
    monkeypatch.setattr(gdn, "link_base", lambda: ("http://10.0.0.5:3001", "get_data"))
    monkeypatch.setattr(gdn, "_host", lambda: "HOST")
    with pytest.raises(GetDataError, match="Add at least one address"):
        gdn.send_test(None, "tester")
    monkeypatch.setattr(gdn, "deliver", lambda t, s, b, h: sent.append((t, s, b)) or ("NOT_SENT", "SMTP is not set up"))
    with pytest.raises(GetDataError, match="SMTP is not set up"):
        gdn.send_test("a@x.com", "tester")
    monkeypatch.setattr(gdn, "deliver", lambda t, s, b, h: sent.append((t, s, b)) or ("SENT", None))
    assert gdn.send_test("a@x.com", "tester") == {"status": "SENT", "to": ["a@x.com"]}
    assert sent[-1][1].startswith("[ARS Get Data] TEST: TEST — sample job")
    assert "Open Run History: http://10.0.0.5:3001/get-data/runs" in sent[-1][2]


# ── the run engine calls it at the right moments ─────────────────────────────
class _HB:
    def __init__(self, run_id, job_id, stopped=False):
        self.stopped = stopped
        self.stopped_by, self.step_text, self.rows_loaded, self.late_stop_by = "u", "Loading", None, None

    def start(self):
        return self

    def stop(self):
        pass


def _execute(monkeypatch, run, sync=None, stopped=False, job=None):
    eng = _Engine(lambda sql, p: [run] if sql.strip().startswith("SELECT * FROM GD_RUN") else [])
    calls = []
    monkeypatch.setattr(svc, "get_data_engine", lambda: eng)
    monkeypatch.setattr(svc, "_Heartbeat", lambda rid, jid: _HB(rid, jid, stopped))
    monkeypatch.setattr(svc, "get_job", lambda jid, raw=False: job or {
        "JOB_ID": 38, "TARGET_TABLE": "GD_SF_MSA", "RETRY_ON_FAIL": 1, "ENABLED": 1, "RETRY_DELAY_MIN": 15})
    monkeypatch.setattr(svc, "_drop_stage_if_owner", lambda *a: None)
    monkeypatch.setattr(svc, "_now", lambda: T0)
    monkeypatch.setattr(svc, "_sync", sync or (lambda job, run, hb: (_ for _ in ()).throw(GetDataError("boom"))))
    monkeypatch.setattr(gdn, "run_failed", lambda rid, retry=None: calls.append(("failed", rid, retry)))
    monkeypatch.setattr(gdn, "run_succeeded", lambda rid: calls.append(("success", rid)))
    out = svc.execute_run(run["RUN_ID"])
    return out, calls


def test_failed_auto_run_mails_with_the_retry_time(monkeypatch):
    out, calls = _execute(monkeypatch, _run(STATUS="running"))
    assert out["status"] == "failed"
    assert calls == [("failed", 394, T0 + timedelta(minutes=15))]


def test_failed_manual_run_mails_without_retry(monkeypatch):
    out, calls = _execute(monkeypatch, _run(STATUS="running", RUN_TYPE="MANUAL"))
    assert calls == [("failed", 394, None)]


def test_every_success_is_checked_for_a_resolve(monkeypatch):
    ok = lambda job, run, hb: {"MESSAGE": "Loaded.", "ROWS_LOADED": 5}
    out, calls = _execute(monkeypatch, _run(STATUS="running", RUN_TYPE="MANUAL"), sync=ok)
    assert out["status"] == "success" and calls == [("success", 394)]


def test_stopped_runs_send_nothing(monkeypatch):
    out, calls = _execute(monkeypatch, _run(STATUS="running"), stopped=True)
    assert out["status"] == "stopped" and calls == []


def test_a_broken_mail_queue_never_fails_the_run(monkeypatch):
    out, _ = _execute(monkeypatch, _run(STATUS="running"))
    monkeypatch.setattr(gdn, "run_failed", lambda *a: (_ for _ in ()).throw(RuntimeError("no threads")))
    out = svc.execute_run(394)
    assert out["status"] == "failed"


def test_reconcile_mails_only_the_runs_it_closed_as_failed(monkeypatch):
    closed = [(501, 38, "failed", "Stopped responding"), (502, 39, "stopped", "Stopped by x")]
    eng = _Engine(lambda sql, p: closed if "OUTPUT INSERTED.RUN_ID, INSERTED.JOB_ID" in sql else [])
    got = []
    monkeypatch.setattr(svc, "get_data_engine", lambda: eng)
    monkeypatch.setattr(gdn, "runs_failed", lambda ids: got.append(list(ids)))
    assert svc.reconcile_stale() == 2
    assert got == [[501]]


def test_taking_over_a_stale_lock_mails_the_dead_run(monkeypatch):
    def answer(sql, p):
        if "WITH (UPDLOCK, HOLDLOCK)" in sql:
            return [{"JOB_ID": 38, "JOB_NAME": "MSA_STOCK", "SOURCE_TYPE": "SNOWFLAKE", "SOURCE_OBJECT": "S",
                     "TARGET_TABLE": "T", "LOAD_MODE": "replace", "LOCK_RUN_ID": 390,
                     "LOCK_HEARTBEAT": datetime(2026, 11, 9)}]
        if "SET STATUS='failed'" in sql:
            return [(390,)]
        if "INSERT INTO GD_RUN" in sql:
            return [(395,)]
        return []
    eng = _Engine(answer)
    got = []
    monkeypatch.setattr(svc, "get_data_engine", lambda: eng)
    monkeypatch.setattr(svc, "_lock_is_stale", lambda hb: True)
    monkeypatch.setattr(gdn, "runs_failed", lambda ids: got.append(list(ids)))
    assert svc.start_run(38, "AUTO", "scheduler") == 395
    assert got == [[390]]


# ── settings endpoint ────────────────────────────────────────────────────────
class _User:
    username = "tester"


def test_settings_save_checks_every_field_before_saving_any(monkeypatch):
    saved = []
    monkeypatch.setattr(gdn, "save_recipients", lambda v, u: saved.append(("mail", v)) or ["a@x.com"])
    monkeypatch.setattr(gdn, "save_link", lambda v, u: saved.append(("link", v)) or gdn.clean_link(v))
    monkeypatch.setattr(svc, "save_default_prefix", lambda v, u: saved.append(("prefix", v)))
    monkeypatch.setattr(svc, "module_settings", lambda: {"default_prefix": "SF_", "fail_mail_to": ["a@x.com"]})
    with pytest.raises(HTTPException) as e:
        ep.save_module_settings(ep.SettingsReq(default_prefix="ars_", fail_mail_to="a@x.com"), _User())
    assert e.value.status_code == 400 and saved == []
    with pytest.raises(HTTPException):
        ep.save_module_settings(ep.SettingsReq(fail_mail_to="a@x.com", mail_link="http://"), _User())
    assert saved == []
    res = ep.save_module_settings(ep.SettingsReq(fail_mail_to="a@x.com", mail_link="http://10.0.0.5:3001/x"), _User())
    assert saved == [("mail", "a@x.com"), ("link", "http://10.0.0.5:3001/x")]
    assert "1 address" in res.message and "Mail links open http://10.0.0.5:3001" in res.message
    with pytest.raises(HTTPException, match="Nothing to save"):
        ep.save_module_settings(ep.SettingsReq(), _User())


def test_review_endpoint_needs_a_root_cause_to_close(monkeypatch):
    monkeypatch.setattr(gdf, "_streak_of", lambda rid: {"INCIDENT": 376, "JOB_ID": 38})
    monkeypatch.setattr(gdf, "_reviews", lambda ids: {})
    with pytest.raises(HTTPException) as e:
        ep.review_incident(376, ep.ReviewReq(review_status="FIXED"), _User())
    assert e.value.status_code == 400 and "root cause" in e.value.detail
