"""
ARS - Auto Replenishment System - FastAPI Application
======================================================
Enterprise-grade backend for multi-store retail management.
"""
import os
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

from app.core.config import get_settings
from app.database.session import PoolBusy, check_db_connection, SessionLocal, enable_rcsi, Base, system_engine, reconcile_columns
from app.core import process_role
from app.services.background_duties import start_duties, stop_duties, env_enabled, env_watcher
from app.services.server_watch import deep as _health_deep, server_watch
from app.services import version_service
from app.api.v1.router import api_router
from app.middleware.exception_handler import global_exception_handler, request_logging_middleware, auto_free_space_middleware
from app.middleware.compression import add_compression
from app.middleware.background_calls import BackgroundCallsMiddleware
from app.middleware.request_gate import RequestGate, turns_for

settings = get_settings()

# ============================================================================
# Logging Configuration
# ============================================================================
logger.remove()
logger.add(sys.stderr, level=settings.LOG_LEVEL, format="{time:YYYY-MM-DD HH:mm:ss} | {level} | {message}")
os.makedirs("logs", exist_ok=True)
logger.add(
    settings.LOG_FILE,
    rotation="10 MB",
    retention="30 days",
    level=settings.LOG_LEVEL,
    format="{time:YYYY-MM-DD HH:mm:ss} | {level} | {name}:{function}:{line} | {message}",
)


# ============================================================================
# Application Lifespan
# ============================================================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown events."""
    logger.info(f"Starting {settings.APP_NAME} v{settings.APP_VERSION}")

    # Show the resolved DB target (JSON overrides → env defaults) so it is
    # obvious from logs which server the app actually connected to.
    db_cfg = settings._db()
    logger.info(
        f"Database target → server={db_cfg['server']} "
        f"port={db_cfg.get('port') or '(default)'} "
        f"system_db={db_cfg['system_database']} "
        f"data_db={db_cfg['data_database']} "
        f"user={db_cfg['username']}"
    )

    # Check database connection
    if check_db_connection():
        logger.info("✅ Database connection successful")
    else:
        logger.error("❌ Database connection failed!")

    # RCSI is a planned DBA step (ALTER DATABASE in a quiet window). The old
    # attempt on every start never succeeded on HOPC866; opt in via .env.
    if settings.DB_ENABLE_RCSI_AT_START:
        enable_rcsi()

    # Prewarm ARS_PEND_ALC / ARS_BDC_HISTORY / ARS_PEND_ALC_OPERATIONS once at
    # startup. This is what /pend-alc/bdc-generate used to do per-request,
    # which took Sch-M (schema-modification) locks on ARS_PEND_ALC and blocked
    # every other session until "Generate BDC" finished. Doing it once here
    # means the hot path never runs DDL.
    try:
        from app.database.session import data_engine
        from app.services.pend_alc_service import prewarm_pend_alc_tables
        prewarm_pend_alc_tables(data_engine)
    except Exception as e:
        logger.warning(f"pend_alc prewarm skipped: {e}")

    # Ensure all model tables exist (auto-create new ones)
    try:
        import app.models.rbac  # noqa - register models with Base
        import app.models.rls   # noqa
        import app.models.audit # noqa
        Base.metadata.create_all(bind=system_engine, checkfirst=True)
        logger.info("System DB tables verified")
        # create_all only handles MISSING TABLES — never adds new columns
        # to existing ones. Run reconcile_columns to ALTER TABLE ADD any
        # model columns that exist in code but not in the live DB
        # (e.g. upload_jobs.validation_errors after a model update).
        added = reconcile_columns(system_engine)
        if added:
            logger.info(f"Schema reconcile added columns: {added}")
        # Users: email no longer unique (only mobile_no), default extra fields once
        from app.services.user_fields import ensure_schema as ensure_user_fields
        ensure_user_fields(system_engine)
    except Exception as e:
        logger.warning(f"Table auto-create: {e}")

    # Create super admin + seed permissions if needed
    try:
        from app.services.auth_service import create_super_admin_if_needed, seed_permissions_if_needed
        db = SessionLocal()
        try:
            create_super_admin_if_needed(db)
            seed_permissions_if_needed(db)
        finally:
            db.close()
    except Exception as e:
        logger.warning(f"Bootstrap skipped: {e}")

    logger.info(f"✅ {settings.APP_NAME} started on {settings.HOST}:{settings.PORT}")

    # Schedulers, tempdb cleaner and the start-up job clean-up run on the prod
    # server only (SCHEDULERS_ENABLED=false on every other machine).
    # SCHEDULERS_ENABLED is read from this server's .env; Settings → Server (or a
    # hand edit of .env) turns the timed duties on or off live via env_watcher.
    # With the second process on (JOBS_PROCESS, Settings → Server) Get Data, reports, SAP pulls and approval mails
    # run in jobs_main.py; this process keeps the rest.
    if process_role.decide() == "pages":
        logger.info("Second process is ON: Get Data loads, reports, SAP pulls and approval mails go to the jobs process")
        try:
            from app.services import job_queue
            job_queue.ensure_tables()
        except Exception as e:
            logger.warning(f"Job queue tables: {e}")
    else:
        try:
            from app.services import job_worker
            job_worker.take_back()      # switched off again: jobs still in the queue are done here
        except Exception as e:
            logger.warning(f"Job queue: {e}")
    start_duties(env_enabled(), part=process_role.role())
    env_watcher.start()
    server_watch.start()       # says in the log when the server stands and what holds it
    # PROD only (VERSION_MASTER, Settings > Server): new code since the last start = the next version with its features
    version_service.check_at_start()

    yield
    logger.warning(f"Shutting down {settings.APP_NAME}...")

    server_watch.stop()
    env_watcher.stop()
    stop_duties()          # shutdown clean-up only if the duties are on here now

    logger.info(f"✅ {settings.APP_NAME} stopped")


# ============================================================================
# Create FastAPI App
# ============================================================================
app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="ARS - Auto Replenishment System",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
    redirect_slashes=False,
)

# Store debug flag for exception handler
app.state.debug = settings.DEBUG

# ============================================================================
# Middleware
# ============================================================================
# Added first = innermost. Order, outside in: gzip → CORS → background calls →
# request gate → auto free-space hook → request log → routes.
app.middleware("http")(request_logging_middleware)
app.middleware("http")(auto_free_space_middleware)
# Fewer requests at once than database connections; the others wait their turn (app/middleware/request_gate.py).
app.add_middleware(RequestGate, turns=turns_for(settings.DB_POOL_SIZE + settings.DB_MAX_OVERFLOW),
                   wait=settings.DB_POOL_TIMEOUT)
# ?background=true on any /api/ request: 202 + a call id at once, the request runs
# behind and the page polls /api/v1/calls/{id} (Cloudflare ends requests after 100 s).
# Outside the log + clean-up hook so both see the real work, not the 202.
app.add_middleware(BackgroundCallsMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# gzip for answers of 2 KB and more (app/middleware/compression.py) — added last = outermost
add_compression(app)
app.add_exception_handler(Exception, global_exception_handler)

# The store / product master is locked by a load and no earlier list is held (rls_scope.master_rows):
# a clear "try again" instead of an Internal server error.
from app.services.rls_scope import MasterUnavailable as _MasterUnavailable
from fastapi.responses import JSONResponse as _JSONResponse


@app.exception_handler(_MasterUnavailable)
async def _master_unavailable_handler(request, exc):
    return _JSONResponse(status_code=503, headers={"Retry-After": "60"},
                         content={"success": False, "message": str(exc), "detail": str(exc)})


@app.exception_handler(PoolBusy)
async def _pool_busy_handler(request, exc):
    return await _master_unavailable_handler(request, exc)

# Log 422 validation errors to terminal so we can debug
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.encoders import jsonable_encoder

def _describe_validation_error(err: dict) -> str:
    """One pydantic error -> 'Username must be at least 3 characters (entered 2)'."""
    loc = [str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path")]
    field = loc[-1].replace("_", " ").capitalize() if loc else "Request"
    ctx = err.get("ctx") or {}
    value = err.get("input")
    kind = err.get("type", "")
    if kind == "missing":
        return f"{field} is required"
    if kind == "string_too_short":
        got = f" (entered {len(value)})" if isinstance(value, str) else ""
        return f"{field} must be at least {ctx.get('min_length')} characters{got}"
    if kind == "string_too_long":
        got = f" (entered {len(value)})" if isinstance(value, str) else ""
        return f"{field} must be at most {ctx.get('max_length')} characters{got}"
    return f"{field}: {err.get('msg', 'invalid value')}"


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request, exc):
    errors = exc.errors()
    logger.error(f"422 Validation Error on {request.method} {request.url.path}: {errors}")
    # `detail` is a readable sentence for toasts; raw pydantic list stays under `errors`.
    detail = "; ".join(_describe_validation_error(e) for e in errors) or "Invalid request"
    return JSONResponse(status_code=422, content={"detail": detail, "errors": jsonable_encoder(errors)})

# ============================================================================
# Routes
# ============================================================================
app.include_router(api_router)


@app.get("/", tags=["Health"])
async def root():
    return {
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "status": "running",
        "docs": "/docs",
    }


@app.get("/health", tags=["Health"])
async def health_check():
    """Is the server up? Answers at once and asks no database, so a slow answer means the server itself stands.
    The databases, the pools and the last stop: /health/deep."""
    return {"status": "healthy", "version": settings.APP_VERSION, "environment": settings.APP_ENV}


@app.get("/health/deep", tags=["Health"])
async def health_deep():
    """Both databases (3 s at most), connection pools, requests and the last time the server stood.
    503 when a database does not answer."""
    d = await _health_deep()
    ok = d.pop("ok")
    return _JSONResponse(status_code=200 if ok else 503,
                         content={"status": "healthy" if ok else "degraded", **d, "version": settings.APP_VERSION,
                                  "environment": settings.APP_ENV})


# ============================================================================
# Entry Point
# ============================================================================
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
        workers=1 if settings.DEBUG else 4,
    )

# ============================================================================
# Static Frontend Serving (production)
# ============================================================================
import os
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

# ARS_STATIC_DIR lets a local prod run serve a fresh build (frontend/dist) without overwriting the committed static/.
static_dir = os.environ.get("ARS_STATIC_DIR") or os.path.join(os.path.dirname(__file__), "static")
if os.path.exists(static_dir) and os.path.exists(os.path.join(static_dir, "index.html")):
    # Serve static assets (JS, CSS, images)
    app.mount("/assets", StaticFiles(directory=os.path.join(static_dir, "assets")), name="static-assets")
    
    # Catch-all: serve index.html for SPA routing (must be LAST)
    @app.get("/{full_path:path}", tags=["Frontend"], include_in_schema=False)
    def serve_frontend(full_path: str):
        # Don't intercept API routes or docs. An unknown API path is a 404 —
        # a bare `return` here answered 200 with a `null` body, which hid
        # missing routes (e.g. a backend started before a module was added).
        if full_path.startswith(("api/", "docs", "redoc", "openapi", "health")):
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail=f"Not Found: /{full_path}")
        file_path = os.path.join(static_dir, full_path)
        if os.path.exists(file_path) and os.path.isfile(file_path):
            return FileResponse(file_path)
        return FileResponse(os.path.join(static_dir, "index.html"))
