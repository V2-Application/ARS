"""The version check at the start of the server: only where it is switched on, and never in the way of the start."""
from app.services import version_service as vs


def test_off_by_default(monkeypatch):
    monkeypatch.setattr(vs.server_env, "read_bool", lambda key, default=False: default)
    monkeypatch.setattr(vs, "record", lambda: 1 / 0)
    assert vs.check_at_start() is None


def test_a_failing_check_never_stops_the_start(monkeypatch):
    tries = []

    def boom():
        tries.append(1)
        raise RuntimeError("database is starting")
    monkeypatch.setattr(vs, "is_master", lambda: True)
    monkeypatch.setattr(vs, "record", boom)
    monkeypatch.setattr(vs.time, "sleep", lambda s: None)
    t = vs.check_at_start()
    t.join(10)
    assert not t.is_alive() and len(tries) == vs.TRIES


def test_running_version_keeps_the_last_answer_when_the_database_is_away(monkeypatch):
    monkeypatch.setattr(vs, "_running", {"at": 0.0, "value": {"version": "5.1"}})
    monkeypatch.setattr(vs, "has_tables", lambda: 1 / 0)
    assert vs.running(fresh=True) == {"version": "5.1"}
