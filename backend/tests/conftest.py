"""Shared test setup.

The IST switch state (app.core.ist_time, ARS_TIME_IST_SWITCH in Rep_Data) is
pinned to "nothing switched" so no unit test reads a real database for it.
A test that needs a switched part calls `switch_parts({...})`.

ODBC connection pooling is off for the whole test run (SQL Server tests, opt-in
ARS_TEST_MSSQL). With pyodbc's default pooling, a closed connection is parked in
the ODBC driver manager's pool and its SQL session stays alive, #temp tables
included, until the pool hands that same connection out again. Named constraints
on #temp tables (CONSTRAINT PK_<table> from the services' ensure_tables) are
global in tempdb, so once the pool held two idle connections (e.g. when the
garbage collector closed a connection an earlier module never disposed) the next
test could get the other one and fail with "There is already an object named
'PK_...' in the database (2714)" — at random, a different set each run. With
pooling off, close() ends the session and its #temp tables at once.
tests/test_mssql_harness_sqlserver.py checks this.
"""
import pytest

try:
    import pyodbc
except ImportError:  # SQL Server tests skip themselves without pyodbc
    pyodbc = None
else:
    pyodbc.pooling = False      # before the first connection of the process: it is read once

from app.core import ist_time
from app.services import one_growth


@pytest.fixture(autouse=True)
def _ist_switch_pinned(monkeypatch):
    state = {}
    monkeypatch.setattr(ist_time, "_read_switches", lambda: dict(state))
    monkeypatch.setitem(ist_time._switch_cache, "at", -1e9)
    monkeypatch.setitem(ist_time._switch_cache, "parts", {})
    yield state


@pytest.fixture(autouse=True)
def _no_job_queue(monkeypatch):
    """The second process is off and its queue tables are not there (core/process_role.py, services/job_queue.py), so
    no unit test looks for ARS_JOB_QUEUE in a real database. The queue's own tests put has_tables back."""
    from app.core import process_role
    from app.services import job_queue
    monkeypatch.setattr(process_role, "_role", "all")
    monkeypatch.setattr(job_queue, "has_tables", lambda: False)


@pytest.fixture(autouse=True)
def _one_growth_pinned(monkeypatch):
    """Business rule LST_ONE_GROWTH pinned OFF, so no unit test reads (or
    seeds) ARS_BUSINESS_RULES through Grid Builder / listing. Flip it with
    `one_growth_rule["on"] = True` (fixture below)."""
    state = {"on": False}
    monkeypatch.setattr(one_growth, "_rule_flag", lambda key, default: state["on"])
    yield state


@pytest.fixture
def one_growth_rule(_one_growth_pinned):
    return _one_growth_pinned


@pytest.fixture
def switch_parts(_ist_switch_pinned, monkeypatch):
    """switch_parts({"STEP1": datetime(...)}) — parts switched from that IST moment."""
    def set_parts(parts):
        _ist_switch_pinned.clear()
        _ist_switch_pinned.update(parts)
        monkeypatch.setitem(ist_time._switch_cache, "at", -1e9)
    return set_parts


@pytest.fixture(autouse=True)
def _business_rules_pinned(monkeypatch):
    """Business Rules never come from a real database in a test (2026-12-14). The
    local backend/.env points at the live server, and business_rules._load_all
    uses the app's own engine — so a SQL Server test that patched only its
    service's engine still read (and, on first load, seeded) ARS_BUSINESS_RULES
    there (e.g. msa_alloc_review._purge_old → rule_value('RPT_REVIEW_KEEP')).
    Every rule now answers its default; a test sets one through `business_rule`."""
    from app.services import business_rules as br
    state = {}
    monkeypatch.setattr(br, "_load_all", lambda force=False: state)
    yield state


@pytest.fixture
def business_rule(_business_rules_pinned):
    """business_rule("KEY", value=None, active=True) — a rule as the page would save it."""
    def set_rule(key, value=None, active=True, value_type=None):
        _business_rules_pinned[str(key).upper()] = {
            "rule_key": key, "is_active": bool(active), "rule_value": None if value is None else str(value),
            "value_type": value_type or ("flag" if value is None else "number"),
            "value_min": None, "value_max": None}
    return set_rule
