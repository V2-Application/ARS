"""File uploads must not hold the event loop (2026-11-11).

These endpoints were `async def` and read the file with pandas / saved rows on
the event loop, which froze every other request of the one uvicorn process
(polls of background calls included). Now they are plain `def` (FastAPI runs
them on a worker thread); tests/test_no_async_endpoints.py holds every endpoint
to that. No database: services are stand-ins."""
from __future__ import annotations

import inspect
import io
import os
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import HTTPException, UploadFile  # noqa: E402

USER = SimpleNamespace(username="u1", email=None)


def _upload(data: bytes, name: str) -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename=name)


# ── the five upload endpoints are plain def ─────────────────────────────────
def test_upload_endpoints_are_plain_def():
    from app.api.v1.endpoints import facons, hold_dashboard, pend_alc
    for fn in (facons.upload_mbq, facons.store_upload, pend_alc.pend_alc_close_rows_file,
               hold_dashboard.clear_hold_file, hold_dashboard.revise_hold_file):
        assert not inspect.iscoroutinefunction(fn), f"{fn.__name__} must be a plain def (worker thread)"
        assert "await " not in inspect.getsource(fn), fn.__name__


def test_mbq_and_store_upload_read_the_file_and_pass_it_on(monkeypatch):
    from app.api.v1.endpoints import facons
    seen = {}

    def ingest(content, **kw):
        seen["mbq"] = (content, kw["dry_run"], kw["filename"])
        return {"created": 1, "updated": 0, "unchanged": 0, "skipped": 0, "fa": 1, "cons": 0}
    monkeypatch.setattr(facons.mbq_svc, "ingest_upload", ingest)
    r = facons.upload_mbq(file=_upload(b"PK-xlsx", "mbq.xlsx"), dry_run=True, reason=None, current_user=USER)
    assert seen["mbq"] == (b"PK-xlsx", True, "mbq.xlsx") and r.message.startswith("Preview: 1 new")

    monkeypatch.setattr(facons.store_svc, "ingest_upload",
                        lambda content, user: seen.setdefault("store", content) and
                        {"added": 2, "changed": 1, "existing": 1, "missing_in_master": []})
    r = facons.store_upload(file=_upload(b"PK-stores", "stores.xlsx"), current_user=USER)
    assert seen["store"] == b"PK-stores" and r.message == "Uploaded: 2 new, 1 changed, 1 already added"


@pytest.mark.parametrize("call", ["close", "clear", "revise"])
def test_file_endpoints_still_reject_an_empty_file(call):
    from app.api.v1.endpoints import hold_dashboard, pend_alc
    f = _upload(b"", "rows.csv")
    with pytest.raises(HTTPException) as e:
        if call == "close":
            pend_alc.pend_alc_close_rows_file(file=f, reason=None, confirm_close_all_stores=False, current_user=USER)
        elif call == "clear":
            hold_dashboard.clear_hold_file(**_hold_args(hold_dashboard.clear_hold_file, f))
        else:
            hold_dashboard.revise_hold_file(**_hold_args(hold_dashboard.revise_hold_file, f))
    assert e.value.status_code == 400


def _hold_args(fn, f):
    """The endpoint's own parameters: the file, the user, defaults for the rest."""
    out = {}
    for name, p in inspect.signature(fn).parameters.items():
        if name == "file":
            out[name] = f
        elif name == "current_user":
            out[name] = USER
        elif isinstance(p.default, (str, int, float, bool)) or p.default is None:
            out[name] = p.default
        else:
            out[name] = None
    return out


# ── Data Upload: rows cleaned, blank keys dropped, the audit queued ──────────
def test_data_upload_cleans_rows_and_queues_audit(monkeypatch):
    from app.services import audit_service, file_upload_service as fus
    where = {}
    svc = fus.FileUploadService.__new__(fus.FileUploadService)
    svc.db = None

    svc._read_file = lambda content, ext, skip, sheet: pd.DataFrame({"ST_CD": ["HB05", "HB06", ""], "QTY": ["1", "-", "3"]})
    svc.upsert_engine = SimpleNamespace(
        validate_data_types=lambda t, df, n: [],
        upsert=lambda **kw: {"batch_id": "B1", "inserted": len(kw["df"]), "updated": 0, "errors": 0,
                             "all_row_changes": [{"action_type": "INSERT", "record_primary_key": {"ST_CD": "HB05"},
                                                  "changed_columns": {"QTY": {"old": None, "new": "1"}}}]})
    monkeypatch.setattr(fus, "cleanup_old_uploads", lambda: 0)
    monkeypatch.setattr(fus, "_refresh_derived_for_upload", lambda t: None)

    def log_bulk(**kw):
        where["audit_rows"] = kw["row_changes"]
    monkeypatch.setattr(audit_service, "log_bulk_changes", log_bulk)

    res = svc.process_upload(file_content=b"x", file_name="s.csv", table_name="T",
                             primary_key_columns=["ST_CD"], changed_by="u1")
    assert res["inserted"] == 2 and res["null_pk_rows_dropped"] == 1      # the blank PK row dropped, as before
    assert where["audit_rows"][0]["record_key"] == {"ST_CD": "HB05"}


# ── CONT% upload: the check report as Excel ─────────────────────────────────
def test_cont_plan_check_report_is_an_excel(monkeypatch):
    from app.api.v1.endpoints import cont_plan
    data = {"grid": "MJ", "table": "Master_CONT_MJ", "file_errors": [],
            "rows": [{"ST_CD": "HB05", "MAJ_CAT": "MA", "STATUS": "READY", "TOTAL": 100, "CHANGES": "", "NOTE": ""}]}
    monkeypatch.setattr(cont_plan, "_run", lambda fn: data)
    resp = cont_plan.upload(file=_upload(b"PK", "plan.xlsx"), grid="", fix="none", allow_new=False,
                            allow_unlisted=False, commit=False, report=True, current_user=USER,
                            scope=SimpleNamespace(unlimited=True))
    assert resp.headers["content-disposition"] == 'attachment; filename="cont_plan_check_MJ.xlsx"'
