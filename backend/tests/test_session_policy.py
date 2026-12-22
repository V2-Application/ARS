"""Idle sign-out policy (Business Rule SEC_IDLE_LOGOUT): off changes nothing;
on gives short tokens, a cached session check that notes last_seen, and a
backstop that closes stale sessions unless the user has a job running."""
from datetime import datetime, timedelta

import pytest

from app.services import session_policy as sp


@pytest.fixture
def rules(monkeypatch):
    state = {"on": False, "values": {}}
    monkeypatch.setattr(sp, "rule_flag", lambda key, default=True: state["on"] if key == sp.IDLE_RULE else default)
    monkeypatch.setattr(sp, "rule_value", lambda key, default=None: state["values"].get(key, default))
    sp._verdicts.clear()
    return state


class Settings:
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES = 480
    JWT_REFRESH_TOKEN_EXPIRE_DAYS = 7


def test_off_keeps_env_lifetimes_and_policy_off(rules):
    assert sp.token_lifetimes(Settings) == (timedelta(minutes=480), timedelta(days=7))
    assert sp.policy()["idle_logout"] is False


def test_on_short_tokens_and_rule_minutes(rules):
    rules["on"] = True
    rules["values"] = {"SEC_IDLE_MINUTES": 45.0, "SEC_IDLE_WARN_MINUTES": 3.0}
    assert sp.token_lifetimes(Settings) == (timedelta(minutes=60), timedelta(hours=12))
    assert sp.policy() == {"idle_logout": True, "idle_minutes": 45, "warn_minutes": 3}


class Row:
    def __init__(self, active=True, seen_ago_min=10):
        self.is_active = active
        self.last_seen = datetime.utcnow() - timedelta(minutes=seen_ago_min)


class FakeDb:
    """Stands in for the SQLAlchemy session: query(...).filter(...).first()/scalar()."""
    def __init__(self, row):
        self.row, self.reads, self.commits = row, 0, 0

    def query(self, *a):
        return self

    def filter(self, *a):
        return self

    def first(self):
        self.reads += 1
        return self.row

    def scalar(self):
        self.reads += 1
        return None if self.row is None else self.row.is_active

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


def test_off_reads_every_request_and_writes_nothing(rules):
    db = FakeDb(Row())
    assert sp.session_active(db, "j1") is True
    assert sp.session_active(db, "j1") is True
    assert db.reads == 2 and db.commits == 0


def test_on_caches_verdict_and_notes_last_seen(rules):
    rules["on"] = True
    row = Row(seen_ago_min=10)
    db = FakeDb(row)
    assert sp.session_active(db, "j1") is True
    assert sp.session_active(db, "j1") is True            # from the cache
    assert db.reads == 1 and db.commits == 1
    assert datetime.utcnow() - row.last_seen < timedelta(seconds=5)


def test_on_recent_last_seen_not_rewritten_and_revoked_is_false(rules):
    rules["on"] = True
    db = FakeDb(Row(seen_ago_min=1))
    sp.session_active(db, "j2")
    assert db.commits == 0
    assert sp.session_active(FakeDb(Row(active=False)), "j3") is False
    assert sp.session_active(FakeDb(None), "j4") is None
    sp.forget("j2")
    assert "j2" not in sp._verdicts


def test_sweep_does_nothing_when_off(rules):
    assert sp.sweep_stale_sessions() == 0


def test_sweep_closes_stale_sessions_but_not_busy_users(rules, monkeypatch):
    rules["on"] = True

    class S:
        def __init__(self, u, jti):
            self.username, self.jti, self.is_active = u, jti, True
            self.revoked_by = self.revoked_at = None
    stale = [S("idle", "a"), S("busy", "b"), S("idle", "c")]

    class Db(FakeDb):
        def limit(self, n):
            return self

        def all(self):
            return stale

        def close(self):
            pass
    import app.database.session as dbs
    monkeypatch.setattr(dbs, "SessionLocal", lambda: Db(None))
    monkeypatch.setattr(sp, "running_jobs", lambda db, u: [{"kind": "Upload", "label": "1"}] if u == "busy" else [])
    assert sp.sweep_stale_sessions() == 2
    assert [s.is_active for s in stale] == [False, True, False]
    assert stale[0].revoked_by == "IDLE_BACKSTOP"
