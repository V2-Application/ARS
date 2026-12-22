"""This server's .env settings, edited from Settings:
  * SCHEDULERS_ENABLED — Settings → Snowflake checkbox; applied live (no restart), never
    running the start-up / shutdown job clean-up;
  * SNOWFLAKE_PRIVATE_KEY_PATH — Settings → Snowflake writes it to this
    server's .env; the shared DB row's key path is no longer changed.
No database and no real .env: every test works on a temporary file."""
import os
import threading

import pytest
from fastapi import HTTPException

from app.core import server_env
from app.services import background_duties as bd
from app.services import report_scheduler_service as rs
from app.services import sap_scheduler_service as ss
from app.services import snowflake_config_service as sfc


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("# top comment\nDB_SERVER=HOPC866\n\nSCHEDULERS_ENABLED=true\nOTHER=1\n", encoding="utf-8")
    monkeypatch.setattr(server_env, "ENV_FILE", str(f))
    for k in (server_env.SCHEDULERS_KEY, server_env.SNOWFLAKE_KEY_PATH_KEY):
        monkeypatch.delenv(k, raising=False)
    return f


# ── server_env ───────────────────────────────────────────────────────────────
def test_write_keeps_other_lines_and_updates_in_place(env_file):
    server_env.write_values({"SCHEDULERS_ENABLED": "false"})
    text = env_file.read_text(encoding="utf-8")
    assert text.startswith("# top comment\nDB_SERVER=HOPC866\n\nSCHEDULERS_ENABLED=false\nOTHER=1\n")
    assert server_env.read_bool("SCHEDULERS_ENABLED", True) is False
    assert server_env.source("SCHEDULERS_ENABLED") == "env_file"


def test_write_appends_missing_key_and_keeps_windows_path_bare(env_file):
    path = r"C:\Users\santosh.kumar3\.snowflake\santosh_rsa.p8"
    server_env.write_values({"SNOWFLAKE_PRIVATE_KEY_PATH": path})
    assert f"SNOWFLAKE_PRIVATE_KEY_PATH={path}\n" in env_file.read_text(encoding="utf-8")
    assert server_env.read_value("SNOWFLAKE_PRIVATE_KEY_PATH") == path


def test_path_with_space_round_trips(env_file):
    path = r"C:\Program Files\ARS keys\k.p8"
    server_env.write_values({"SNOWFLAKE_PRIVATE_KEY_PATH": path})
    assert server_env.read_value("SNOWFLAKE_PRIVATE_KEY_PATH") == path


def test_duplicate_key_lines_collapse_to_one(env_file):
    env_file.write_text("A=1\nSCHEDULERS_ENABLED=true\nSCHEDULERS_ENABLED=true\n", encoding="utf-8")
    server_env.write_values({"SCHEDULERS_ENABLED": "false"})
    assert env_file.read_text(encoding="utf-8") == "A=1\nSCHEDULERS_ENABLED=false\n"


def test_line_breaks_rejected(env_file):
    with pytest.raises(ValueError):
        server_env.write_values({"SNOWFLAKE_PRIVATE_KEY_PATH": "C:\\a\nEVIL=1"})
    assert "EVIL" not in env_file.read_text(encoding="utf-8")


def test_process_environment_wins(env_file, monkeypatch):
    monkeypatch.setenv("SCHEDULERS_ENABLED", "false")
    assert server_env.source("SCHEDULERS_ENABLED") == "process"
    assert server_env.read_bool("SCHEDULERS_ENABLED", True) is False


def test_unset_means_default_on(env_file):
    env_file.write_text("OTHER=1\n", encoding="utf-8")
    assert server_env.source("SCHEDULERS_ENABLED") == "unset"
    assert bd.env_enabled() is True


# ── live switch ──────────────────────────────────────────────────────────────
@pytest.fixture
def switch(monkeypatch):
    log = []
    monkeypatch.setattr(bd, "_start_timed", lambda: log.append("start_timed"))
    monkeypatch.setattr(bd, "_stop_timed", lambda: log.append("stop_timed"))
    monkeypatch.setattr(bd, "fail_running_msa_jobs", lambda msg: log.append("msa_fail") or 0)
    monkeypatch.setitem(bd._state, "applied", True)
    return log


def test_apply_switches_without_job_cleanup(switch):
    assert bd.apply(False, "test") is True
    assert bd.applied() is False
    assert bd.apply(False, "again") is False          # no change, nothing done
    assert bd.apply(True, "test") is True
    assert switch == ["stop_timed", "start_timed"]    # never msa_fail


def test_apply_before_startup_does_nothing(switch, monkeypatch):
    monkeypatch.setitem(bd._state, "applied", None)
    assert bd.apply(False, "early") is False
    assert switch == []


def test_watcher_follows_a_hand_edit_of_env(switch, env_file):
    assert bd.env_watcher.check() is False            # file says true, applied true
    env_file.write_text("SCHEDULERS_ENABLED=false\n", encoding="utf-8")
    assert bd.env_watcher.check() is True
    assert bd.applied() is False and switch == ["stop_timed"]


def test_stop_duties_uses_applied_state(switch, monkeypatch):
    monkeypatch.setattr(rs.report_scheduler, "stop", lambda: None)
    monkeypatch.setattr(ss.sap_scheduler, "stop", lambda: None)
    from app.services.get_data_scheduler import get_data_scheduler
    from app.services.grid_hierarchy_report import grid_hierarchy_scheduler
    from app.services.tempdb_cleanup_service import tempdb_cleaner
    for obj in (get_data_scheduler, grid_hierarchy_scheduler, tempdb_cleaner):
        monkeypatch.setattr(obj, "stop", lambda: None)
    monkeypatch.setitem(bd._state, "applied", False)    # switched off live
    bd.stop_duties()
    assert "msa_fail" not in switch
    monkeypatch.setitem(bd._state, "applied", True)
    bd.stop_duties()
    assert switch == ["msa_fail"]


# ── Report / SAP timed loop on and off, worker pool kept ─────────────────────
def _no_tables(monkeypatch, module, *names):
    hits = []
    for n in names:
        monkeypatch.setattr(module, n, lambda *a, n=n, **k: hits.append(n))
    return hits


def test_report_set_timed_live(monkeypatch):
    hits = _no_tables(monkeypatch, rs, "ensure_report_tables", "reconcile_orphaned_runs",
                      "recompute_all_schedules")
    sched = rs.ReportSchedulerService(interval_seconds=1)
    sched.start(timed=False)
    try:
        sched.set_timed(True)
        assert sched.status["running"] is True and sched._thread.is_alive()
        sched.set_timed(False)
        assert sched.status["running"] is False and not sched._thread.is_alive()
        assert sched._executor is not None               # Run now still has workers
        assert "reconcile_orphaned_runs" not in hits     # no clean-up on a live switch
    finally:
        sched.stop()


def test_sap_set_timed_live(monkeypatch):
    hits = _no_tables(monkeypatch, ss, "_reconcile_orphaned_runs")
    monkeypatch.setattr(ss.pulls, "ensure_pull_tables", lambda: None)
    sched = ss.SapSchedulerService()
    sched._interval = 1
    sched.start(timed=False)
    try:
        sched.set_timed(True)
        assert sched.status["running"] is True
        sched.set_timed(False)
        assert sched.status["running"] is False and sched._executor is not None
        assert hits == []
    finally:
        sched.stop()


# ── Settings → Snowflake: "Run scheduled jobs on this server" box ────────────
class _User:
    username = "superadmin"


@pytest.fixture
def sf_api(monkeypatch):
    """The Snowflake config endpoint with the DB parts replaced by recorders."""
    from app.api.v1.endpoints import snowflake_config as api
    calls = []
    monkeypatch.setattr(bd, "apply", lambda on, why: calls.append(("apply", on, why)) or True)
    monkeypatch.setattr(api.svc, "save_config",
                        lambda payload, user: calls.append(("save", "schedulers_enabled" in payload)) or {})
    monkeypatch.setattr(api.svc, "get_config", lambda: {"ok": True})
    return api, calls


def test_box_off_writes_env_and_applies_live(env_file, sf_api):
    api, calls = sf_api
    res = api.save_config(api.SnowflakeConfigReq(schedulers_enabled=False), current_user=_User())
    assert "SCHEDULERS_ENABLED=false" in env_file.read_text(encoding="utf-8")
    # the shared row save never sees the box; the live switch follows the save
    assert calls == [("save", False), ("apply", False, "Settings → Snowflake by superadmin")]
    assert "turned off" in res.message


def test_box_unchanged_writes_nothing(env_file, sf_api):
    api, calls = sf_api
    before = env_file.read_text(encoding="utf-8")
    res = api.save_config(api.SnowflakeConfigReq(schedulers_enabled=True), current_user=_User())
    assert env_file.read_text(encoding="utf-8") == before
    assert calls == [("save", False)]
    assert res.message == "Snowflake settings saved"


def test_box_refused_when_set_by_process(env_file, sf_api, monkeypatch):
    api, calls = sf_api
    monkeypatch.setenv("SCHEDULERS_ENABLED", "true")
    with pytest.raises(HTTPException) as e:
        api.save_config(api.SnowflakeConfigReq(schedulers_enabled=False), current_user=_User())
    assert e.value.status_code == 400 and calls == []


def test_bad_key_path_saves_neither(env_file, sf_api, monkeypatch):
    api, calls = sf_api

    def boom(payload, user):
        raise sfc.SnowflakeError("Key file not found on HOPC575: C:\\nope.p8")
    monkeypatch.setattr(api.svc, "save_config", boom)
    with pytest.raises(HTTPException) as e:
        api.save_config(api.SnowflakeConfigReq(schedulers_enabled=False), current_user=_User())
    assert e.value.status_code == 400
    assert "SCHEDULERS_ENABLED=true" in env_file.read_text(encoding="utf-8") and calls == []


def test_config_shows_this_servers_box(env_file, monkeypatch):
    env_file.write_text("SCHEDULERS_ENABLED=false\n", encoding="utf-8")
    monkeypatch.setattr(sfc, "ensure_table", lambda: None)
    monkeypatch.setattr(sfc, "_load_row", lambda: {"SF_KEY_PATH": r"C:\shared.p8", "ENABLED": 1})
    monkeypatch.setitem(bd._state, "applied", False)
    cfg = sfc.get_config()
    assert cfg["schedulers_enabled"] is False and cfg["schedulers_env_source"] == "env_file"
    assert cfg["schedulers_running"] is False


# ── Snowflake key path: this server's .env ───────────────────────────────────
@pytest.fixture
def keyfile(tmp_path):
    k = tmp_path / "local_rsa.p8"
    k.write_text("-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
    return str(k)


@pytest.fixture
def shared(monkeypatch):
    """The DB row's key path (prod's), without a database."""
    path = r"C:\Users\administrator\.snowflake\santosh_rsa.p8"
    monkeypatch.setattr(sfc, "_load_row", lambda: {"SF_KEY_PATH": path})
    return path


def test_env_path_wins_over_shared(env_file, shared, keyfile):
    server_env.write_values({"SNOWFLAKE_PRIVATE_KEY_PATH": keyfile})
    info = sfc.key_path_info()
    assert info["path"] == keyfile and info["source"] == "env" and info["exists"] is True
    assert info["shared_path"] == shared


def test_no_env_path_falls_back_to_shared(env_file, shared):
    info = sfc.key_path_info()
    assert info["path"] == shared and info["source"] == "shared"


def test_save_writes_env_not_db(env_file, shared, keyfile):
    assert sfc.save_key_path(keyfile) == keyfile
    assert sfc.key_path_override() == keyfile          # applies at once, no restart
    assert sfc.save_key_path(keyfile) is None          # unchanged → nothing written


def test_save_rejects_changed_path_missing_on_this_server(env_file, shared, tmp_path):
    with pytest.raises(sfc.SnowflakeError, match="not found"):
        sfc.save_key_path(str(tmp_path / "nope.p8"))
    assert sfc.key_path_override() == ""


def test_save_unchanged_missing_path_is_left_alone(env_file, shared):
    # e.g. a PC still showing prod's shared path saves another Snowflake field
    assert sfc.save_key_path(shared) is None
    assert sfc.save_key_path("") is None


def test_save_config_keeps_shared_row_path(env_file, shared, keyfile, monkeypatch):
    captured = {}

    class _Conn:
        def execute(self, stmt, params=None):
            if params:
                captured.update(params)

            class _R:
                rowcount = 1
            return _R()

    class _Begin:
        def __enter__(self):
            return _Conn()

        def __exit__(self, *a):
            return False

    class _Eng:
        def begin(self):
            return _Begin()

    monkeypatch.setattr(sfc, "ensure_table", lambda: None)
    monkeypatch.setattr(sfc, "get_data_engine", lambda: _Eng())
    monkeypatch.setattr(sfc, "get_config",
                        lambda reveal=False: {**sfc._merged({"SF_KEY_PATH": shared}), "enabled": True}
                        if reveal else {"ok": True})
    sfc.save_config({"private_key_path": keyfile, "warehouse": "COMPUTE_WH"}, user="superadmin")
    assert captured["kpath"] == shared                 # DB row unchanged
    assert captured["wh"] == "COMPUTE_WH"
    assert sfc.key_path_override() == keyfile          # this server's .env
