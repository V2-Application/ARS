"""
Get Data API  (prefix /get-data)

Brings data INTO local SQL (Rep_data) from outside sources. Phase 1 = Snowflake:
  • /get-data/overview             — module dashboard
  • /get-data/settings             — module settings in the DB (default table prefix,
                                     who gets a mail when a run fails; test-mail)
  • /get-data/snowflake/*          — status, browse, validate, preview, views
  • /get-data/jobs                 — sync-job CRUD, test, Run now, tables to watch
  • /get-data/runs                 — run history (AUTO / MANUAL, row counts), Stop
  • /get-data/failures             — Failure Tracker: incidents, reasons, resume, review
  • /get-data/archive              — Keep archive copies: dates, one date, two dates compared, Excel
  • /get-data/changes              — Keep change history: what each load changed (key, column, old, new), Excel

Access = Settings → Roles › Get Data (app/security/access_pages/get_data.py): Edit is
GET_DATA_MANAGE, Run is GET_DATA_RUN (the codes this module always checked); Add / Delete /
Active-Inactive follow Edit. SUPER_ADMIN and ADMIN keep full access, and manage still
implies run (validate / preview / test / run / stop). Spec: docs/manual/get_data.md.
"""
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from loguru import logger
from pydantic import BaseModel

from app.models.rbac import User
from app.schemas.common import APIResponse
from app.security.dependencies import RequireAccess, get_current_user, require_access
from app.services import get_data_failures as gdf
from app.services import get_data_notify as gdn
from app.services import get_data_archive as gda
from app.services import get_data_history as gdh
from app.services import get_data_snowflake as gsf
from app.services import get_data_sync_service as svc
from app.services import get_data_watch as gw
from app.services import background_duties as duties
from app.services.background_duties import host_name
from app.services.get_data_scheduler import get_data_scheduler
from app.services.get_data_snowflake import GetDataError
from app.services.snowflake_config_service import SnowflakeError

router = APIRouter(prefix="/get-data", tags=["Get Data"])


def _uname(user: User) -> str:
    return getattr(user, "username", None) or getattr(user, "email", None) or "system"


VIEWS, JOBS, RUNS = "PAGE_GD_SNOWFLAKE_VIEWS", "PAGE_GD_SYNC_JOBS", "PAGE_GD_RUNS"
FAILS = "PAGE_GD_FAILURES"
ARCHIVE = "PAGE_GD_ARCHIVE"


def _is_admin(user: User) -> bool:
    return "ADMIN" in (getattr(user, "role_codes", None) or [])


def _gate(page_id: str, action: str, *also):
    """Depends() for one Get Data action: RequireAccess(page_id, action, any_of=also),
    and the ADMIN role still passes (Get Data always let admins in)."""
    check = RequireAccess(page_id, action, any_of=also)

    def dep(current_user: User = Depends(get_current_user)) -> User:
        return current_user if _is_admin(current_user) else check(current_user)
    return dep


# Manage (Edit) also lets you run / validate / preview / test, as before
_RUN_VIEWS = (VIEWS, "EDIT")
_RUN_JOBS = ((JOBS, "EDIT"), (JOBS, "CREATE"))


def _fail(e: Exception, what: str):
    if isinstance(e, HTTPException):
        raise e
    if isinstance(e, svc.AlreadyRunning):
        raise HTTPException(409, detail=str(e))
    if isinstance(e, (GetDataError, SnowflakeError, ValueError)):
        raise HTTPException(400, detail=str(e))
    if isinstance(e, KeyError):
        raise HTTPException(404, detail=f"{what}: not found")
    logger.exception(f"[get-data] {what} failed")
    raise HTTPException(500, detail=f"{what} failed: {e}")


# ── Schemas ──────────────────────────────────────────────────────────────────
class SqlReq(BaseModel):
    sql: str
    with_count: Optional[bool] = True
    view_name: Optional[str] = None     # Views page: also check local SQL views keep their columns


class PreviewReq(BaseModel):
    sql: Optional[str] = None
    object: Optional[str] = None
    limit: Optional[int] = 100


class ViewReq(BaseModel):
    name: str
    sql: str
    description: Optional[str] = None


class JobReq(BaseModel):
    job_name: str
    description: Optional[str] = None
    source_object: str
    target_table: str
    use_prefix: Optional[bool] = True       # add target_prefix to the typed name
    target_prefix: Optional[str] = None     # blank = the module default (GD_SETTING, else GD_SF_)
    replace_existing: Optional[bool] = False  # take over a table Get Data didn't make
    load_mode: Optional[str] = "replace"
    key_cols: Optional[Any] = None
    watermark_col: Optional[str] = None
    trigger_type: Optional[str] = "manual"
    schedule_config: Optional[Any] = None
    retry_on_fail: Optional[bool] = True
    retry_delay_min: Optional[int] = 15
    enabled: Optional[bool] = True
    loader: Optional[str] = "bulk"          # bulk (default) | classic
    allow_empty: Optional[bool] = False     # let a 0-row result empty a filled table
    column_map: Optional[Any] = None        # [{source, name, load}] — rename / skip columns
    watch_config: Optional[Any] = None      # trigger_type on_change: {tables, check_every_min, ...}
    archive_on: Optional[bool] = False      # Keep archive: dated copy in <TABLE>__ARCH after each good run
    archive_days: Optional[int] = 30        # dates kept (newest date − N days are deleted)
    archive_date_col: Optional[str] = None  # copy filed under this column's newest date; blank = run day
    history_on: Optional[bool] = None       # Keep change history (get_data_history); not sent = keep on update
    history_days: Optional[int] = 365       # days the changes are kept
    history_skip: Optional[Any] = None      # columns left out; every other column is watched, new ones too
    category: Optional[str] = None          # group on Sync Jobs; "" = none, not sent (None) = keep on update


class CategoryReq(BaseModel):
    category: Optional[str] = None          # "" / None = no category


class CategoryRenameReq(BaseModel):
    old: str
    new: Optional[str] = None               # an existing name merges; blank = take the jobs out


class SettingsReq(BaseModel):
    default_prefix: Optional[str] = None    # the prefix NEW sync jobs start with
    fail_mail_to: Optional[Any] = None      # addresses mailed when a run fails ("" / [] = nobody)
    mail_link: Optional[str] = None         # address the mail links open (scheme://host[:port], "" = none)


class ReviewReq(BaseModel):
    review_status: Optional[str] = None     # PENDING | IN_PROGRESS | FIXED | NO_ACTION
    root_cause: Optional[str] = None
    action: Optional[str] = None            # the permanent fix
    owner: Optional[str] = None             # name and/or e-mail (an e-mail here also gets the job's mails)


class BulkReviewReq(ReviewReq):
    incidents: List[int]                    # first failed run of each incident


class TestMailReq(BaseModel):
    to: Optional[Any] = None                # addresses to try (blank = the saved list)


class JobTestReq(BaseModel):
    source_object: str
    load_mode: Optional[str] = "replace"
    key_cols: Optional[Any] = None
    watermark_col: Optional[str] = None


# ── Overview / status ────────────────────────────────────────────────────────
def _scheduler_status() -> dict:
    """This server's scheduler, plus whether its background duties are on
    (SCHEDULERS_ENABLED) and its host name, so a wrong setting is visible."""
    on = duties.applied()
    return {**get_data_scheduler.status,
            "enabled": duties.env_enabled() if on is None else on,
            "host": host_name()}


@router.get("/overview", response_model=APIResponse)
def overview(current_user: User = Depends(get_current_user)):
    try:
        data = svc.overview()
        data["scheduler"] = _scheduler_status()
        return APIResponse(success=True, message="ok", data=data)
    except Exception as e:
        _fail(e, "overview")


@router.get("/settings", response_model=APIResponse)
def get_module_settings(current_user: User = Depends(get_current_user)):
    """Module settings kept in the DB (GD_SETTING) — shared by every server."""
    try:
        return APIResponse(success=True, message="ok", data=svc.module_settings())
    except Exception as e:
        _fail(e, "settings")


@router.put("/settings", response_model=APIResponse)
def save_module_settings(body: SettingsReq, current_user: User = Depends(_gate(JOBS, "EDIT"))):
    """Change the prefix new sync jobs start with (existing jobs keep theirs) and/or
    who gets a mail when a run fails. Only the fields sent are changed."""
    try:
        if body.default_prefix is None and body.fail_mail_to is None and body.mail_link is None:
            raise GetDataError("Nothing to save.")
        # check every field before saving any
        if body.default_prefix is not None:
            svc.clean_prefix(body.default_prefix)
        if body.fail_mail_to is not None:
            gdn.clean_addresses(body.fail_mail_to)
        if body.mail_link is not None:
            gdn.clean_link(body.mail_link)
        msgs = []
        if body.fail_mail_to is not None:
            addrs = gdn.save_recipients(body.fail_mail_to, _uname(current_user))
            msgs.append(f"Failure mail goes to {len(addrs)} address(es)" if addrs
                        else "Failure mail switched off (no addresses)")
        if body.mail_link is not None:
            link = gdn.save_link(body.mail_link, _uname(current_user))
            msgs.append(f"Mail links open {link}" if link else "Mail links switched off")
        if body.default_prefix is not None:
            svc.save_default_prefix(body.default_prefix, _uname(current_user))
        data = svc.module_settings()
        if body.default_prefix is not None:
            msgs.insert(0, f"New jobs now start with {data['default_prefix']}")
        return APIResponse(success=True, message="; ".join(msgs), data=data)
    except Exception as e:
        _fail(e, "save settings")


@router.post("/settings/test-mail", response_model=APIResponse)
def send_test_mail(body: TestMailReq, current_user: User = Depends(_gate(JOBS, "EDIT"))):
    """Send a sample failure mail now — to the addresses given, else the saved list."""
    try:
        res = gdn.send_test(body.to, _uname(current_user))
        return APIResponse(success=True, message=f"Test mail sent to {', '.join(res['to'])}", data=res)
    except Exception as e:
        _fail(e, "send test mail")


@router.get("/scheduler/status", response_model=APIResponse)
def scheduler_status(current_user: User = Depends(get_current_user)):
    return APIResponse(success=True, message="ok", data=_scheduler_status())


# ── Snowflake: browse ────────────────────────────────────────────────────────
@router.get("/snowflake/status", response_model=APIResponse)
def sf_status(current_user: User = Depends(get_current_user)):
    return APIResponse(success=True, message="ok", data=gsf.status())


@router.get("/snowflake/schemas", response_model=APIResponse)
def sf_schemas(current_user: User = Depends(get_current_user)):
    try:
        items = gsf.list_schemas()
        return APIResponse(success=True, message=f"{len(items)} schema(s)", data={"items": items})
    except Exception as e:
        _fail(e, "list schemas")


@router.get("/snowflake/objects", response_model=APIResponse)
def sf_objects(schema: str, like: Optional[str] = None, limit: int = 1000,
               current_user: User = Depends(get_current_user)):
    try:
        items = gsf.list_objects(schema, like=like, limit=limit)
        return APIResponse(success=True, message=f"{len(items)} object(s)", data={"items": items})
    except Exception as e:
        _fail(e, "list objects")


@router.get("/snowflake/columns", response_model=APIResponse)
def sf_columns(object: str, current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(success=True, message="ok", data=gsf.describe_object(object))
    except Exception as e:
        _fail(e, "describe")


# ── Snowflake: validate / preview / views ────────────────────────────────────
@router.post("/snowflake/validate", response_model=APIResponse)
def sf_validate(body: SqlReq, current_user: User = Depends(_gate(VIEWS, "RUN", _RUN_VIEWS))):
    try:
        res = gsf.validate_sql(body.sql, with_count=bool(body.with_count), view_name=body.view_name)
        return APIResponse(success=True, message="Valid" if res["ok"] else "Validation failed", data=res)
    except Exception as e:
        _fail(e, "validate")


@router.post("/snowflake/preview", response_model=APIResponse)
def sf_preview(body: PreviewReq, current_user: User = Depends(_gate(VIEWS, "RUN", _RUN_VIEWS))):
    try:
        res = gsf.preview(sql=body.sql, obj=body.object, limit=body.limit or 100)
        return APIResponse(success=True, message=f"{len(res['rows'])} row(s)", data=res)
    except Exception as e:
        _fail(e, "preview")


@router.get("/snowflake/views", response_model=APIResponse)
def sf_views(current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(success=True, message="ok", data=gsf.list_views())
    except Exception as e:
        _fail(e, "list views")


@router.get("/snowflake/views/{name}", response_model=APIResponse)
def sf_view(name: str, current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(success=True, message="ok", data=gsf.get_view(name))
    except Exception as e:
        _fail(e, "get view")


@router.post("/snowflake/views", response_model=APIResponse)
def sf_create_view(body: ViewReq, current_user: User = Depends(_gate(VIEWS, "EDIT"))):
    try:
        res = gsf.create_view(body.name, body.sql, body.description, _uname(current_user))
        msg = f"Saved {res['object']}" if res["created"] else "Validation failed — nothing was created"
        return APIResponse(success=res["created"], message=msg, data=res)
    except Exception as e:
        _fail(e, "create view")


@router.delete("/snowflake/views/{name}", response_model=APIResponse)
def sf_drop_view(name: str, current_user: User = Depends(_gate(VIEWS, "DELETE"))):
    try:
        res = gsf.drop_view(name, _uname(current_user))
        return APIResponse(success=True, message=f"Dropped {res['name']}", data=res)
    except Exception as e:
        _fail(e, "drop view")


# ── Jobs ─────────────────────────────────────────────────────────────────────
@router.get("/jobs", response_model=APIResponse)
def list_jobs(current_user: User = Depends(get_current_user)):
    try:
        items = svc.list_jobs()
        return APIResponse(success=True, message=f"{len(items)} job(s)",
                           data={"items": items, "total": len(items),
                                 "default_prefix": svc.default_prefix()})
    except Exception as e:
        _fail(e, "list jobs")


@router.get("/jobs/target-check", response_model=APIResponse)
def target_check(target_table: str, use_prefix: bool = True, target_prefix: Optional[str] = None,
                 job_id: Optional[int] = None, current_user: User = Depends(get_current_user)):
    """The local table a job form would load, and what is there now — read only.
    Bad names come back as ok=false with the reason (not an HTTP error), so the
    form can show it as you type. Saving re-checks all of this."""
    try:
        prefix = target_prefix or svc.default_prefix()
        try:
            table = svc.sanitize_target(target_table, use_prefix, prefix)
        except GetDataError as e:
            return APIResponse(success=True, message="invalid",
                               data={"table": None, "state": "invalid", "ok": False, "message": str(e)})
        st = svc.target_status(table, job_id)
        # Columns that can date an archive copy (Keep archive › Date column)
        st["date_columns"] = gda.date_candidates(table) if st.get("rows") is not None else []
        st["archive_table"] = gda.archive_table(table)
        # The table's columns (Keep change history › watched columns)
        st["columns"] = gdh.table_columns(table) if st.get("rows") is not None else []
        return APIResponse(success=True, message="ok", data=st)
    except Exception as e:
        _fail(e, "check local table")


@router.get("/jobs/watch-candidates", response_model=APIResponse)
def watch_candidates(source: str, current_user: User = Depends(_gate(JOBS, "RUN", *_RUN_JOBS))):
    """The tables behind a source (nested views walked), each with its last
    change in Snowflake — what a "When the source changes" job can watch."""
    try:
        res = gw.watch_candidates(source)
        return APIResponse(success=True, message=f"{len(res['tables'])} table(s)", data=res)
    except Exception as e:
        _fail(e, "find tables to watch")


# Job categories (user, 2026-11-19): free text on GD_JOB.CATEGORY; Sync Jobs groups and
# filters by it. Declared before /jobs/{job_id} so 'categories' is not read as a job id.
@router.get("/jobs/categories", response_model=APIResponse)
def job_categories(current_user: User = Depends(get_current_user)):
    try:
        cats = svc.categories()
        return APIResponse(success=True, message=f"{len(cats)} categor{'y' if len(cats) == 1 else 'ies'}", data=cats)
    except Exception as e:
        _fail(e, "list categories")


@router.post("/jobs/categories/rename", response_model=APIResponse)
def rename_category(body: CategoryRenameReq, current_user: User = Depends(_gate(JOBS, "EDIT"))):
    try:
        res = svc.rename_category(body.old, body.new, _uname(current_user))
        to = f"'{res['to']}'" if res["to"] else "no category"
        return APIResponse(success=True, message=f"'{res['from']}' → {to} on {res['jobs']} job(s)", data=res)
    except Exception as e:
        _fail(e, "rename category")


@router.post("/jobs/{job_id}/category", response_model=APIResponse)
def set_job_category(job_id: int, body: CategoryReq, current_user: User = Depends(_gate(JOBS, "EDIT"))):
    try:
        j = svc.set_category(job_id, body.category, _uname(current_user))
        return APIResponse(success=True, message=f"'{j['JOB_NAME']}' → {j.get('CATEGORY') or 'no category'}", data=j)
    except Exception as e:
        _fail(e, f"job {job_id}")


@router.get("/jobs/{job_id}", response_model=APIResponse)
def get_job(job_id: int, current_user: User = Depends(get_current_user)):
    j = svc.get_job(job_id)
    if not j:
        raise HTTPException(404, detail=f"Job {job_id} not found")
    return APIResponse(success=True, message="ok", data=j)


@router.post("/jobs/test", response_model=APIResponse)
def test_job(body: JobTestReq, current_user: User = Depends(_gate(JOBS, "RUN", *_RUN_JOBS))):
    try:
        res = svc.test_job(body.model_dump())
        return APIResponse(success=True, message="ok" if res["ok"] else "Checks failed", data=res)
    except Exception as e:
        _fail(e, "test job")


@router.post("/jobs", response_model=APIResponse)
def create_job(body: JobReq, current_user: User = Depends(_gate(JOBS, "CREATE"))):
    try:
        j = svc.create_job(body.model_dump(), _uname(current_user))
        return APIResponse(success=True, message=f"Created '{j['JOB_NAME']}'", data=j)
    except Exception as e:
        _fail(e, "create job")


@router.put("/jobs/{job_id}", response_model=APIResponse)
def update_job(job_id: int, body: JobReq, current_user: User = Depends(_gate(JOBS, "EDIT"))):
    try:
        old = svc.get_job(job_id)
        if old and bool(old.get("ENABLED")) != bool(body.enabled) and not _is_admin(current_user):
            require_access(current_user, JOBS, "STATUS", "Enabling / disabling a job")
        j = svc.update_job(job_id, body.model_dump(), _uname(current_user))
        return APIResponse(success=True, message=f"Updated '{j['JOB_NAME']}'", data=j)
    except Exception as e:
        _fail(e, f"job {job_id}")


@router.post("/jobs/{job_id}/enable", response_model=APIResponse)
def enable_job(job_id: int, enabled: bool = True, current_user: User = Depends(_gate(JOBS, "STATUS"))):
    try:
        j = svc.set_enabled(job_id, enabled, _uname(current_user))
        return APIResponse(success=True, message="Enabled" if enabled else "Disabled", data=j)
    except Exception as e:
        _fail(e, f"job {job_id}")


@router.delete("/jobs/{job_id}", response_model=APIResponse)
def delete_job(job_id: int, drop_table: bool = False, confirm_table: Optional[str] = None,
               current_user: User = Depends(_gate(JOBS, "DELETE"))):
    try:
        res = svc.delete_job(job_id, drop_table, _uname(current_user), confirm_table)
        msg = f"Deleted job{' and dropped ' + res['target_table'] if res['table_dropped'] else ' (local table kept)'}"
        return APIResponse(success=True, message=msg, data=res)
    except Exception as e:
        _fail(e, f"job {job_id}")


@router.post("/jobs/{job_id}/run", response_model=APIResponse)
def run_job(job_id: int, full_reload: bool = False,
            current_user: User = Depends(_gate(JOBS, "RUN", (JOBS, "EDIT")))):
    """Start a MANUAL run and return at once; poll /runs/{run_id} for progress."""
    try:
        run_id = svc.start_run(job_id, "MANUAL", _uname(current_user), full_reload=full_reload)
        get_data_scheduler.submit(run_id)
        return APIResponse(success=True, message=f"Started run #{run_id}", data={"run_id": run_id})
    except Exception as e:
        _fail(e, f"run job {job_id}")


# ── Runs ─────────────────────────────────────────────────────────────────────
@router.get("/runs", response_model=APIResponse)
def list_runs(date_from: Optional[str] = None, date_to: Optional[str] = None,
              job_id: Optional[int] = None, run_type: Optional[str] = None,
              status: Optional[str] = None, limit: int = 200, offset: int = 0,
              category: Optional[str] = None,           # a job category; __NONE__ = jobs without one
              current_user: User = Depends(get_current_user)):
    try:
        data = svc.list_runs(date_from, date_to, job_id, run_type, status, limit, offset, category)
        return APIResponse(success=True, message=f"{data['total']} run(s)", data=data)
    except Exception as e:
        _fail(e, "list runs")


@router.get("/runs/{run_id}", response_model=APIResponse)
def get_run(run_id: int, current_user: User = Depends(get_current_user)):
    r = svc.get_run(run_id)
    if not r:
        raise HTTPException(404, detail=f"Run {run_id} not found")
    return APIResponse(success=True, message="ok", data=r)


# ── Failure Tracker ──────────────────────────────────────────────────────────
@router.get("/failures", response_model=APIResponse)
def failure_report(date_from: Optional[str] = None, date_to: Optional[str] = None,
                   job_id: Optional[int] = None, current_user: User = Depends(get_current_user)):
    """Incidents (a run of failed runs of one job until its next success) that began in the
    IST range, plus every one still open; reason, who resumed it and when, the review."""
    try:
        data = gdf.report(date_from, date_to, job_id)
        return APIResponse(success=True, message=f"{len(data['items'])} incident(s)", data=data)
    except Exception as e:
        _fail(e, "failure report")


@router.put("/failures", response_model=APIResponse)
def review_incidents(body: BulkReviewReq, current_user: User = Depends(_gate(FAILS, "EDIT"))):
    """The same review change on many incidents (fields not sent keep each one's own value)."""
    try:
        fields = body.model_dump(exclude_none=True, exclude={"incidents"})
        res = gdf.save_reviews(body.incidents, fields, _uname(current_user))
        return APIResponse(success=True, message=f"{res['changed']} of {res['asked']} incident(s) changed", data=res)
    except Exception as e:
        _fail(e, "review incidents")


@router.get("/failures/{incident}", response_model=APIResponse)
def failure_incident(incident: int, current_user: User = Depends(get_current_user)):
    """One incident: its failed runs with their reasons, the resume, the review and its log."""
    try:
        return APIResponse(success=True, message="ok", data=gdf.incident(incident))
    except Exception as e:
        _fail(e, f"incident {incident}")


@router.put("/failures/{incident}", response_model=APIResponse)
def review_incident(incident: int, body: ReviewReq,
                    current_user: User = Depends(_gate(FAILS, "EDIT"))):
    """Write an incident's review: status, root cause, permanent fix, owner (logged)."""
    try:
        data = gdf.save_review(incident, body.model_dump(exclude_none=True), _uname(current_user))
        return APIResponse(success=True, message=f"Incident #{incident}: {data['REVIEW_LABEL']}", data=data)
    except Exception as e:
        _fail(e, f"review incident {incident}")


@router.post("/runs/{run_id}/stop", response_model=APIResponse)
def stop_run(run_id: int, current_user: User = Depends(_gate(RUNS, "RUN", (JOBS, "RUN"), (JOBS, "EDIT")))):
    """Stop a running run: the Snowflake query is cancelled / bcp killed, the
    stage table dropped, the run recorded as 'stopped' and the live table left
    as it was. Returns at once; the run ends within a few seconds. (Sync Jobs
    has a Stop button too.)"""
    try:
        r = svc.stop_run(run_id, _uname(current_user))
        msg = (f"Run #{run_id} stopped" if r and r.get("STATUS") == "stopped"
               else f"Stopping run #{run_id}…")
        return APIResponse(success=True, message=msg, data=r)
    except Exception as e:
        _fail(e, f"stop run {run_id}")


# ── Archive (Keep archive copies) ────────────────────────────────────────────
def _file(name: str, data: bytes, media: str) -> Response:
    return Response(content=data, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "Access-Control-Expose-Headers": "Content-Disposition"})


@router.get("/archive", response_model=APIResponse)
def archive_list(current_user: User = Depends(get_current_user)):
    """Jobs with Keep archive on (or an archive left from before): dates, rows, size."""
    try:
        items = gda.archive_jobs()
        return APIResponse(success=True, message=f"{len(items)} archive(s)", data={"items": items})
    except Exception as e:
        _fail(e, "list archives")


@router.get("/archive/{job_id}", response_model=APIResponse)
def archive_meta(job_id: int, current_user: User = Depends(get_current_user)):
    try:
        return APIResponse(success=True, message="ok", data=gda.meta(job_id))
    except Exception as e:
        _fail(e, f"archive of job {job_id}")


@router.get("/archive/{job_id}/days", response_model=APIResponse)
def archive_days(job_id: int, measures: Optional[str] = None, current_user: User = Depends(get_current_user)):
    """One line per archived date: rows and the totals of the number columns."""
    try:
        return APIResponse(success=True, message="ok", data=gda.days(job_id, measures))
    except Exception as e:
        _fail(e, f"archive dates of job {job_id}")


@router.get("/archive/{job_id}/day", response_model=APIResponse)
def archive_day(job_id: int, date: str, group_by: Optional[str] = None, measures: Optional[str] = None,
                current_user: User = Depends(get_current_user)):
    """One date, grouped by the chosen columns (or its first rows when none)."""
    try:
        return APIResponse(success=True, message="ok", data=gda.day(job_id, date, group_by, measures))
    except Exception as e:
        _fail(e, f"archive day of job {job_id}")


@router.get("/archive/{job_id}/compare", response_model=APIResponse)
def archive_compare(job_id: int, a: str, b: str, keys: Optional[str] = None, group_by: Optional[str] = None,
                    measures: Optional[str] = None, current_user: User = Depends(get_current_user)):
    """Two dates by key: new / gone / changed, per group and row by row."""
    try:
        return APIResponse(success=True, message="ok",
                           data=gda.compare(job_id, a, b, keys, group_by, measures))
    except Exception as e:
        _fail(e, f"compare archive of job {job_id}")


@router.get("/archive/{job_id}/export")
def archive_export(job_id: int, date: Optional[str] = None, a: Optional[str] = None, b: Optional[str] = None,
                   keys: Optional[str] = None, measures: Optional[str] = None,
                   current_user: User = Depends(_gate(ARCHIVE, "EXPORT"))):
    """Excel (CSV above 1,000,000 rows) of one date, or of two dates' differences (a + b)."""
    try:
        if a and b:
            return _file(*gda.export_compare(job_id, a, b, keys, measures))
        if not date:
            raise GetDataError("Pick a date to download, or two dates to compare.")
        return _file(*gda.export_day(job_id, date))
    except Exception as e:
        _fail(e, f"download archive of job {job_id}")


# ── Changes (Keep change history) ────────────────────────────────────────────
@router.get("/changes/{job_id}", response_model=APIResponse)
def change_rows(job_id: int, date_from: Optional[str] = None, date_to: Optional[str] = None,
                cols: Optional[str] = None, q: Optional[str] = None, key: Optional[str] = None,
                sort_key: Optional[str] = None, sort_dir: Optional[str] = None, values: bool = True,
                current_user: User = Depends(get_current_user)):
    """What the loads of a job changed: the first 2,000 rows that pass, the count of all of them and each column's
    filter list. cols = JSON {column: GhTable filter}; key = one key's whole history (the dates are ignored)."""
    try:
        return APIResponse(success=True, message="ok",
                           data=gdh.changes(job_id, date_from, date_to, cols, q, key, sort_key, sort_dir, values))
    except Exception as e:
        _fail(e, f"changes of job {job_id}")


@router.get("/changes/{job_id}/export")
def change_export(job_id: int, date_from: Optional[str] = None, date_to: Optional[str] = None,
                  cols: Optional[str] = None, q: Optional[str] = None, key: Optional[str] = None,
                  sort_key: Optional[str] = None, sort_dir: Optional[str] = None,
                  current_user: User = Depends(_gate(ARCHIVE, "EXPORT"))):
    """Excel (CSV above 1,000,000 rows) of every change that passes the filters."""
    try:
        return _file(*gdh.export(job_id, date_from, date_to, cols, q, key, sort_key, sort_dir))
    except Exception as e:
        _fail(e, f"download changes of job {job_id}")
