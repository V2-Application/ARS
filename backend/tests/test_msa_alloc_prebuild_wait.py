"""
MSA vs Alloc Review pre-build waits while a listing runs, and can be stopped (2026-12-14, part D).

2026-12-12 the pre-build (Business Rule RPT_REVIEW_PREBUILD) ran 10:40 → 21:26 next to the new listing and the
listing's Part 4a went from 4 to 26 min. Now:
  - before every part (why, sloc, each MAJ_CAT) it checks for a RUNNING listing and waits while one runs;
  - a Stop (stop_prebuild / POST /msa-alloc-review/prebuild/stop) ends it before its next part, also while waiting;
  - prebuild_status() shows RUNNING / WAITING (+ the listing it waits for) / STOPPING / STOPPED / DONE.
No database: the listing check, the parts and the engine are replaced.
"""
from __future__ import annotations

import threading
import time

import pytest

from app.services import msa_alloc_fit, msa_alloc_sloc, msa_alloc_why
from app.services import msa_alloc_review as m

MCS = ["MC_BIG", "MC_MID", "MC_SMALL"]


class _Conn:
    def __init__(self):
        self.commits = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def rollback(self):
        pass

    def commit(self):
        self.commits += 1

    def execute(self, *a, **k):
        class R:
            def fetchall(self_inner):
                return [(mc,) for mc in MCS]
        return R()


@pytest.fixture
def pb(monkeypatch):
    import app.services.business_rules as br
    monkeypatch.setattr(br, "rule_flag", lambda key, default=True: key == "RPT_REVIEW_PREBUILD")
    conn = _Conn()

    class Eng:
        def connect(self):
            return conn
    monkeypatch.setattr(m, "_engine", lambda: Eng())
    monkeypatch.setattr(m, "PREBUILD_WAIT_SEC", 0.02)
    monkeypatch.setattr(m, "_pb_state", {})
    monkeypatch.setattr(m, "_pb_stop", {})
    log = []
    listing = {"sid": None}

    def running(c):
        log.append(("check", listing["sid"]))
        return listing["sid"]
    monkeypatch.setattr(m, "listing_running", running)
    monkeypatch.setattr(msa_alloc_why, "why_rows", lambda c, b, g, mc: log.append(("why", b)))
    monkeypatch.setattr(msa_alloc_sloc, "sloc_rows", lambda c, b, g, mc, w: log.append(("sloc", b)))
    monkeypatch.setattr(msa_alloc_fit, "fit_all", lambda c, b, mc: log.append(("fit", mc)))
    return log, listing, conn


def _parts(log):
    return [x for x in log if x[0] != "check"]


def test_no_listing_builds_every_part_and_says_done(pb):
    log, _, _ = pb
    res = m.prebuild_parts("B1")
    assert _parts(log) == [("why", "B1"), ("sloc", "B1"), ("fit", "MC_BIG"), ("fit", "MC_MID"), ("fit", "MC_SMALL")]
    # one listing check before every part
    assert [x for x in log if x[0] == "check"] == [("check", None)] * 5
    assert res["done"] == 5 and res["stopped"] is False
    st = m.prebuild_status()[0]
    assert st["BATCH_ID"] == "B1" and st["STATUS"] == "DONE" and st["DONE"] == 5 and st["TOTAL"] == 5


def test_waits_while_a_listing_runs_then_goes_on(pb, monkeypatch):
    log, listing, conn = pb
    seen = []
    real = msa_alloc_fit.fit_all

    def fit(c, b, mc):
        if mc == "MC_BIG":
            listing["sid"] = "20261214_103000_001"           # a listing starts after the first MAJ_CAT
            threading.Timer(0.15, lambda: listing.update(sid=None)).start()
        real(c, b, mc)
    monkeypatch.setattr(msa_alloc_fit, "fit_all", fit)

    def watch():
        for _ in range(100):
            s = m.prebuild_status()
            if s and s[0].get("STATUS") == "WAITING":
                seen.append(dict(s[0]))
                return
            time.sleep(0.01)
    w = threading.Thread(target=watch)
    w.start()
    res = m.prebuild_parts("B2")
    w.join()
    # nothing was built while the listing ran: no part between the first 'running' check and the 'ended' check
    i_wait = log.index(("check", "20261214_103000_001"))
    i_go = next(i for i, x in enumerate(log) if i > i_wait and x == ("check", None))
    assert all(x[0] == "check" for x in log[i_wait:i_go])
    assert _parts(log)[-2:] == [("fit", "MC_MID"), ("fit", "MC_SMALL")]
    assert seen and seen[0]["WAITING_FOR"] == "20261214_103000_001" and seen[0]["PART"] == "MC_BIG"
    assert res["done"] == 5 and res["waited_sec"] > 0.1 and not res["stopped"]
    assert conn.commits >= 1                                  # nothing held while it waited
    assert m.prebuild_status()[0]["STATUS"] == "DONE"


def test_stop_while_waiting_ends_at_once(pb):
    log, listing, _ = pb
    listing["sid"] = "20261214_090000_777"                    # a listing runs the whole time
    m.PREBUILD_WAIT_SEC = 30                                  # the stop must wake the wait, not the timer
    threading.Timer(0.2, lambda: m.stop_prebuild("B3", "santosh")).start()
    t0 = time.time()
    res = m.prebuild_parts("B3")
    assert time.time() - t0 < 5
    assert res["stopped"] is True and res["done"] == 0 and _parts(log) == []
    st = m.prebuild_status()[0]
    assert st["STATUS"] == "STOPPED" and st["STOP_BY"] == "santosh"


def test_stop_mid_run_finishes_the_part_then_ends(pb, monkeypatch):
    log, _, _ = pb
    real = msa_alloc_fit.fit_all

    def fit(c, b, mc):
        real(c, b, mc)
        if mc == "MC_BIG":
            assert m.stop_prebuild() == ["B4"]               # no batch = every running pre-build
            assert m.prebuild_status()[0]["STATUS"] == "STOPPING"
    monkeypatch.setattr(msa_alloc_fit, "fit_all", fit)
    res = m.prebuild_parts("B4")
    assert _parts(log) == [("why", "B4"), ("sloc", "B4"), ("fit", "MC_BIG")]
    assert res["stopped"] is True and res["done"] == 3
    assert m.prebuild_status()[0]["STATUS"] == "STOPPED"


def test_stop_with_nothing_running_asks_nobody(pb):
    m.prebuild_parts("B5")
    assert m.stop_prebuild() == [] and m.stop_prebuild("B5") == []


def test_listing_check_error_never_blocks(monkeypatch):
    class Bad:
        def execute(self, *a, **k):
            raise RuntimeError("Invalid object name 'ARS_LISTING_SESSIONS'")

        def rollback(self):
            pass
    assert m.listing_running(Bad()) is None


def test_status_keeps_the_last_ten(pb):
    for i in range(14):
        m.prebuild_parts(f"BX{i:02d}")
        m._pb_state[f"BX{i:02d}"]["STARTED_AT"] = f"2026-12-14 10:{i:02d}:00"
    st = m.prebuild_status()
    assert len(st) <= 11 and st[0]["BATCH_ID"] == "BX13"
