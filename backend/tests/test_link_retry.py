"""Lost-link retry (2026-12-10): a dropped SQL Server connection mid-statement
is retried on a fresh connection; any other error is raised at once."""
import pytest

from app.utils import db_helpers as dh


class _Conn:
    def __init__(self, fail_times, exc):
        self.fail_times, self.exc, self.calls, self.rolled = fail_times, exc, 0, 0

    def execute(self, *a, **k):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise self.exc

    def commit(self):
        pass

    def rollback(self):
        self.rolled += 1

    def invalidate(self):
        pass


LINK = Exception("('08S01', '[08S01] TCP Provider: ... (10060) Communication link failure')")


def test_is_link_failure():
    assert dh.is_link_failure(LINK)
    assert dh.is_link_failure(Exception("forcibly closed (10054)"))
    assert not dh.is_link_failure(Exception("Invalid column name 'X' (207)"))
    assert not dh.is_link_failure(Exception("deadlock victim 1205"))


def test_retries_after_lost_link(monkeypatch):
    monkeypatch.setattr(dh.time, "sleep", lambda s: None)
    c = _Conn(1, LINK)
    dh.run_sql_link_retry(c, "UPDATE T SET A=1", label="t")
    assert c.calls == 2 and c.rolled == 1


def test_gives_up_after_attempts(monkeypatch):
    monkeypatch.setattr(dh.time, "sleep", lambda s: None)
    c = _Conn(9, LINK)
    with pytest.raises(Exception):
        dh.run_sql_link_retry(c, "UPDATE T SET A=1", attempts=3)
    assert c.calls == 3


def test_other_errors_not_retried():
    c = _Conn(1, Exception("Invalid column name 'X' (207)"))
    with pytest.raises(Exception):
        dh.run_sql_link_retry(c, "UPDATE T SET X=1")
    assert c.calls == 1
