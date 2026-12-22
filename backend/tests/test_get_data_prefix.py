"""Get Data · table prefix per job: add it or not, change it, and the guard
that a job takes over a table Get Data didn't make only when told to."""
import pytest

from app.services import get_data_sync_service as svc
from app.services.get_data_snowflake import GetDataError


# ── Name rules ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name,use,prefix,want", [
    ("store_stock", True, "GD_SF_", "GD_SF_STORE_STOCK"),        # default, as before
    ("GD_SF_STORE_STOCK", True, "GD_SF_", "GD_SF_STORE_STOCK"),  # already prefixed → kept
    ("store stock", True, "sf_", "SF_STORE_STOCK"),              # custom prefix, cleaned
    ("MASTER_PRODUCT", False, "GD_SF_", "MASTER_PRODUCT"),       # no prefix
    ("et-msa.stk", False, None, "ET_MSA_STK"),                   # odd characters → _
    ("GD_SF_X", False, None, "GD_SF_X"),                          # typed in full, kept
])
def test_sanitize_target_builds_the_name(name, use, prefix, want):
    assert svc.sanitize_target(name, use, prefix) == want


def test_sanitize_target_default_args_keep_the_old_behaviour():
    assert svc.sanitize_target("store_stock") == "GD_SF_STORE_STOCK"


@pytest.mark.parametrize("name,use,prefix,msg", [
    ("", True, "GD_SF_", "required"),
    ("GD_JOB", False, None, "Get Data's own tables"),
    ("sap_pull_def", False, None, "Get Data's own tables"),
    ("ARS_LISTING", False, None, "belong to the ARS app"),
    ("LISTING", True, "ARS_", "Prefix can't start with ARS_"),
    ("9ABC", False, None, "start with a letter"),
    ("X__STG", False, None, "__STG or __OLD"),
    ("A" * 101, False, None, "too long"),
    ("X", True, "", "Type a prefix"),
    ("X", True, "1SF_", "Prefix must start with a letter"),
    ("X", True, "P" * 31, "Prefix is too long"),
])
def test_sanitize_target_refuses(name, use, prefix, msg):
    with pytest.raises(GetDataError, match=msg):
        svc.sanitize_target(name, use, prefix)


@pytest.mark.parametrize("stored,want", [
    ({"SETTING_VALUE": "sf_"}, "SF_"),     # set on the page
    (None, "GD_SF_"),                      # never set
    ({"SETTING_VALUE": "ARS_"}, "GD_SF_"), # bad value never breaks the page
])
def test_default_prefix_comes_from_the_db(monkeypatch, stored, want):
    monkeypatch.setattr(svc, "_read_setting", lambda key: stored)
    monkeypatch.setitem(svc._prefix_cache, "at", 0.0)
    assert svc.default_prefix() == want


def test_default_prefix_falls_back_when_the_db_is_down(monkeypatch):
    def boom(key):
        raise RuntimeError("db down")
    monkeypatch.setattr(svc, "_read_setting", boom)
    monkeypatch.setitem(svc._prefix_cache, "at", 0.0)
    assert svc.default_prefix() == "GD_SF_"


def test_saving_the_default_prefix_validates_and_upserts(monkeypatch):
    eng = _Engine()
    monkeypatch.setattr(svc, "get_data_engine", lambda: eng)
    monkeypatch.setattr(svc, "ensure_tables", lambda: None)
    monkeypatch.setattr(svc, "module_settings", lambda: {"default_prefix": "SF_"})
    with pytest.raises(GetDataError, match="ARS_"):
        svc.save_default_prefix("ars_", "tester")
    assert eng.log == []
    svc.save_default_prefix("sf_", "tester")
    sql, params = eng.log[-1]
    assert "MERGE GD_SETTING" in sql and params == {"k": "DEFAULT_PREFIX", "v": "SF_", "u": "tester"}


# ── Save: the existing-table guard ───────────────────────────────────────────
def _payload(**kw):
    p = {"job_name": "Product master", "source_object": "V2RETAIL.SILVER.V_ARS_PRODUCT",
         "target_table": "MASTER_PRODUCT", "use_prefix": False, "load_mode": "replace",
         "trigger_type": "manual"}
    p.update(kw)
    return p


def _status(state, **kw):
    base = {"table": "X", "state": state, "rows": 10, "ok": state not in ("taken", "blocked"),
            "needs_confirm": state == "exists", "message": f"state {state}"}
    base.update(kw)
    return lambda target, job_id=None: {**base, "table": target}


def test_existing_table_needs_replace_existing(monkeypatch):
    monkeypatch.setattr(svc, "target_status", _status("exists"))
    with pytest.raises(GetDataError, match="Replace this existing table"):
        svc._clean_payload(_payload(), None)
    v = svc._clean_payload(_payload(replace_existing=True), None)
    assert (v["tgt"], v["use_prefix"], v["adopted"]) == ("MASTER_PRODUCT", 0, 1)


@pytest.mark.parametrize("state", ["taken", "blocked"])
def test_refused_targets_never_save(monkeypatch, state):
    monkeypatch.setattr(svc, "target_status", _status(state))
    with pytest.raises(GetDataError, match=f"state {state}"):
        svc._clean_payload(_payload(replace_existing=True), None)


@pytest.mark.parametrize("state", ["new", "reuse", "own"])
def test_safe_targets_save_without_confirm(monkeypatch, state):
    monkeypatch.setattr(svc, "target_status", _status(state))
    v = svc._clean_payload(_payload(), None)
    assert v["adopted"] == 0 and v["target_state"] == state


def test_prefix_is_remembered_while_switched_off(monkeypatch):
    monkeypatch.setattr(svc, "target_status", _status("new"))
    v = svc._clean_payload(_payload(target_prefix="sf_"), None)
    assert (v["tgt"], v["prefix"]) == ("MASTER_PRODUCT", "SF_")
    v = svc._clean_payload(_payload(target_prefix="1bad"), None)     # unused → no error
    assert v["prefix"] == "GD_SF_"
    v = svc._clean_payload(_payload(use_prefix=True, target_prefix="sf_", target_table="stock"), None)
    assert (v["tgt"], v["use_prefix"]) == ("SF_STOCK", 1)


def test_blank_prefix_with_prefix_on_uses_the_default(monkeypatch):
    monkeypatch.setattr(svc, "target_status", _status("new"))
    v = svc._clean_payload(_payload(use_prefix=True, target_prefix="", target_table="stock"), None)
    assert v["tgt"] == "GD_SF_STOCK"


# ── Update / delete ──────────────────────────────────────────────────────────
class _Conn:
    def __init__(self, log):
        self.log = log

    def execute(self, sql, params=None):
        self.log.append((str(sql), params))

        class R:
            def scalar(self):
                return None
        return R()


class _Engine:
    def __init__(self):
        self.log = []

    def begin(self):
        eng = self

        class Ctx:
            def __enter__(self):
                return _Conn(eng.log)

            def __exit__(self, *a):
                return False
        return Ctx()


def _job(**kw):
    j = {"JOB_ID": 7, "JOB_NAME": "Product master", "TARGET_TABLE": "MASTER_PRODUCT",
         "SOURCE_OBJECT": "V2RETAIL.SILVER.V_ARS_PRODUCT", "LOAD_MODE": "replace",
         "WATERMARK_COL": None, "WATCH_CONFIG": None, "TARGET_ADOPTED": 1,
         "LOCK_RUN_ID": None, "LOCK_HEARTBEAT": None}
    j.update(kw)
    return j


def test_update_keeps_adopted_on_the_same_table(monkeypatch):
    eng = _Engine()
    monkeypatch.setattr(svc, "get_data_engine", lambda: eng)
    monkeypatch.setattr(svc, "get_job", lambda job_id, raw=False: _job())
    monkeypatch.setattr(svc, "target_status", _status("own"))
    svc.update_job(7, _payload(), "tester")
    sql, params = eng.log[-1]
    assert "TARGET_ADOPTED=:adopted" in sql and params["adopted"] == 1 and params["use_prefix"] == 0


def test_dropping_an_adopted_table_needs_its_name(monkeypatch):
    eng = _Engine()
    monkeypatch.setattr(svc, "get_data_engine", lambda: eng)
    monkeypatch.setattr(svc, "get_job", lambda job_id, raw=False: _job())
    with pytest.raises(GetDataError, match="Type its name"):
        svc.delete_job(7, True, "tester")
    assert eng.log == []                                   # nothing deleted
    res = svc.delete_job(7, True, "tester", confirm_table="master_product")
    assert res["table_dropped"] and any("DROP TABLE dbo.[MASTER_PRODUCT]" in s for s, _ in eng.log)


def test_keeping_an_adopted_table_needs_no_name(monkeypatch):
    eng = _Engine()
    monkeypatch.setattr(svc, "get_data_engine", lambda: eng)
    monkeypatch.setattr(svc, "get_job", lambda job_id, raw=False: _job())
    res = svc.delete_job(7, False, "tester")
    assert not res["table_dropped"] and not any("DROP TABLE" in s for s, _ in eng.log)
