"""Part 8.4 parking runs AFTER Part 8.5 / 8.55 stamping (business rule
LST_STATUS_BEFORE_PARK, FSD FS-LAR-52, 2026-12-03).

Approve copies the PARKED rows into *_HISTORY, so ARS_LISTING_WORKING_HISTORY
only carries OPT_STATUS when the stamp happened before the park. Until
2026-12-02 parking came first and every approved session had OPT_STATUS NULL
(run 20261202_163401_044: 3,625,051 working rows stamped, the same 3,625,051
history rows NULL).

The test runs the real tail of the listing run — the source from the Part 8.4
header down to the Part 8.6 header in listing.py — with recording fakes for
the DB and the parking call, and checks the order of the two steps for the
rule on, off and missing.
"""
import re
import textwrap
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import text

LISTING = Path(__file__).resolve().parents[1] / "app" / "api" / "v1" / "endpoints" / "listing.py"
START = "    # ── Part 8.4 — Park ARS_ALLOC_WORKING + ARS_LISTING_WORKING for review ──"
END = "    # ── Part 8.6 — NL/TBL hold-tracking table"


def _tail_source() -> str:
    src = LISTING.read_text(encoding="utf-8")
    i, j = src.index(START), src.index(END)
    assert i < j
    return textwrap.dedent(src[i:j])


class _Res:
    rowcount = 0

    def fetchone(self):
        return (1, 0.0)   # ALLOC_QTY column exists / (released count, pcs)

    def scalar(self):
        return 1


class _Conn:
    def __init__(self, log):
        self.log = log

    def execute(self, stmt, params=None):
        self.log.append(("sql", str(stmt)))
        return _Res()


class _Engine:
    def __init__(self, log):
        self.log = log

    @contextmanager
    def connect(self):
        yield _Conn(self.log)


class _DownEngine:
    @contextmanager
    def connect(self):
        raise RuntimeError("db down")
        yield  # pragma: no cover


class _Req:
    stock_threshold_pct = 0.6
    default_acs_d = 18.0
    slot_counter = False
    mix_factor = 1.2


class _Logger:
    def __getattr__(self, _name):
        return lambda *a, **k: None


def _run_tail(rules: dict, engine=None, slot_counter: bool = False):
    """Execute the Part 8.4 … 8.55 source; return (event log, summary)."""
    log = []

    class _Slots:                       # services.slot_counter_run (Part 8.45 + the park hook)
        @staticmethod
        def drop_tables(conn, run):
            log.append(("slots", "drop"))

        @staticmethod
        def settings_from(req, mix_default):
            return None

        @staticmethod
        def count(*a, **k):
            log.append(("slots", "count", k.get("after_alloc"), k.get("stage")))
            return {"walls": 1}

        @staticmethod
        def history_action(action, session_id=None, *a, **k):
            log.append(("slots", action, session_id))
            return {}

    req = _Req()
    req.slot_counter = slot_counter

    class _Parked:
        @staticmethod
        def snapshot_session_to_parked(sid):
            log.append(("park", sid))
            return {"any_parked": True, "total_parked_rows": 10, "by_table": {}}

    def _run(conn, sql):
        log.append(("sql", sql))

    ns = {
        "rule_flag": lambda key, default=True: rules.get(key, default),
        "parked_history": _Parked,
        "de": engine or _Engine(log),
        "_run": _run,
        "_table_exists": lambda conn, name: True,
        "_time_step": lambda label, t0: t0,
        "logger": _Logger(),
        "req": req,
        "_slots": _Slots,
        "_slot_mix_mode": "st_maj_rng",
        "_mix_f_cats": {},
        "FINAL_TABLE": "ARS_LISTING_WORKING",
        "ALLOC_TABLE": "ARS_ALLOC_WORKING",
        "session_id": "20991231_000000_001",
        "_CENTRAL_POOL": False,
        "text": text,
    }
    body = textwrap.indent(_tail_source(), "    ")
    exec(compile("def _tail(t0, summary):\n" + body + "\n    return summary\n",
                 str(LISTING), "exec"), ns)
    return log, ns["_tail"](0.0, {})


def _positions(log):
    park = [i for i, e in enumerate(log) if e[0] == "park"]
    stamp = [i for i, e in enumerate(log)
             if e[0] == "sql" and re.search(r"\[OPT_STATUS\]\s*=\s*CASE", e[1])]
    release = [i for i, e in enumerate(log)
               if e[0] == "sql" and "HOLD_RELEASED_NOT_COVERED" in e[1]]
    return park, stamp, release


@pytest.mark.parametrize("rules", [{}, {"LST_STATUS_BEFORE_PARK": True}],
                         ids=["rule-missing", "rule-on"])
def test_status_stamped_before_park(rules):
    log, summary = _run_tail(rules)
    park, stamp, release = _positions(log)
    assert len(park) == 1, "the run must park exactly once"
    assert len(stamp) == 1 and len(release) >= 1
    assert stamp[0] < park[0], "OPT_STATUS must be stamped before the rows are parked"
    assert max(release) < park[0], "holds must be released before the rows are parked"
    assert summary["parked_status"] == "PARKED"


def test_rule_off_keeps_old_order():
    log, summary = _run_tail({"LST_STATUS_BEFORE_PARK": False})
    park, stamp, _ = _positions(log)
    assert len(park) == 1 and len(stamp) == 1
    assert park[0] < stamp[0], "rule off = park first, stamp after (old order)"
    assert summary["parked_status"] == "PARKED"


def test_stamp_rule_off_still_parks():
    """LST_OPT_STATUS_STAMP off skips 8.5 / 8.55; parking must still happen once."""
    log, summary = _run_tail({"LST_OPT_STATUS_STAMP": False})
    park, stamp, _ = _positions(log)
    assert len(park) == 1 and stamp == []
    assert summary["parked_status"] == "PARKED"


def test_stamp_failure_still_parks():
    """A failing 8.5 (logged, never fatal) must not stop parking."""
    log, summary = _run_tail({}, engine=_DownEngine())
    park, stamp, _ = _positions(log)
    assert len(park) == 1 and stamp == []
    assert summary["parked_status"] == "PARKED"


@pytest.mark.parametrize("rules", [{}, {"LST_STATUS_BEFORE_PARK": False}], ids=["rule-on", "rule-off"])
def test_slot_counter_off_drops_then_parks(rules):
    """Slot counter Off (default): the current slot tables are dropped before the park, so a
    previous On run's slots never ride along; the park hook still runs (a no-op then)."""
    log, summary = _run_tail(rules)
    park = next(i for i, e in enumerate(log) if e[0] == "park")
    drop = [i for i, e in enumerate(log) if e[:2] == ("slots", "drop")]
    hook = [i for i, e in enumerate(log) if e[:2] == ("slots", "park")]
    assert len(drop) == 1 and drop[0] < park
    assert len(hook) == 1 and hook[0] > park
    assert not any(e[:2] == ("slots", "count") for e in log)
    assert "slots" not in summary


@pytest.mark.parametrize("rules", [{}, {"LST_STATUS_BEFORE_PARK": False}], ids=["rule-on", "rule-off"])
def test_slot_counter_on_counts_before_park(rules):
    """On: the final count (after allocation, stage END) runs once, before the run parks, so
    the slot tables are parked with it; with the rule on it also runs after the OPT_STATUS stamp."""
    log, summary = _run_tail(rules, slot_counter=True)
    park = next(i for i, e in enumerate(log) if e[0] == "park")
    cnt = [i for i, e in enumerate(log) if e[:2] == ("slots", "count")]
    assert len(cnt) == 1 and cnt[0] < park
    assert log[cnt[0]][2:] == (True, "END")
    assert summary["slots"] == {"walls": 1}
    _, stamp, _ = _positions(log)
    if rules.get("LST_STATUS_BEFORE_PARK", True):
        assert stamp[0] < cnt[0], "the slot tags carry OPT_STATUS, so the count follows the stamp"
