"""
Get Data — table definitions (Rep_data, self-healing DDL).

    GD_VIEW          Snowflake views created through the module (live copy)
    GD_VIEW_VERSION  every saved version of a view's SQL (audit trail)
    GD_JOB           sync-job definitions (source → local table, GD_SF_* by default)
    GD_RUN           run history — one row per run, AUTO or MANUAL
    GD_SETTING       module settings (key/value), e.g. DEFAULT_PREFIX for new jobs,
                     FAIL_MAIL_TO = who gets a mail when a run fails
    GD_FAIL_REVIEW   Failure Tracker: root cause / fix / owner / status of an incident
    GD_FAIL_REVIEW_LOG  every change to a review (who, when, from → to)
    GD_CHANGE_LOG    Keep change history: what a load changed in a job's local table
                     (key, column, old value, new value) — get_data_history
    <TABLE>__ARCH    a job's dated archive copies (Keep archive) — made by
                     get_data_archive on the first archived run, not here

The GD_SF_ prefix belongs to synced data tables only — no metadata table may
use it. A job may use another prefix or none (USE_PREFIX / TARGET_PREFIX); the
metadata tables are then protected by name (get_data_sync_service.RESERVED_TABLES). GD_JOB / GD_RUN are source-agnostic (SOURCE_TYPE) so the later Excel,
DataV2 and SAP pages write into the same history. Reference DDL for DBAs lives in
backend/scripts/038_get_data_module.sql — keep the two in sync.
Spec: frontend/public/docs/manual/get_data.md.
"""
import threading

from sqlalchemy import text

from app.database.session import get_data_engine

VIEW_TABLE = "GD_VIEW"
VIEW_VERSION_TABLE = "GD_VIEW_VERSION"
JOB_TABLE = "GD_JOB"
RUN_TABLE = "GD_RUN"
SETTING_TABLE = "GD_SETTING"    # module settings (key/value), e.g. DEFAULT_PREFIX
REVIEW_TABLE = "GD_FAIL_REVIEW"          # Failure Tracker: the review of an incident (get_data_failures)
REVIEW_LOG_TABLE = "GD_FAIL_REVIEW_LOG"  # every change to a review
CHANGE_TABLE = "GD_CHANGE_LOG"           # Keep change history: values changed by a load (get_data_history)

_ready = False
_ready_lock = threading.Lock()


def ensure_tables(force: bool = False) -> None:
    """Create the module's tables if missing. Cheap after the first call."""
    global _ready
    if _ready and not force:
        return
    with _ready_lock:
        if _ready and not force:
            return
        eng = get_data_engine()
        with eng.begin() as c:
            c.execute(text(f"""
                IF OBJECT_ID('dbo.{VIEW_TABLE}', 'U') IS NULL
                CREATE TABLE dbo.{VIEW_TABLE} (
                    VIEW_ID       INT IDENTITY(1,1) PRIMARY KEY,
                    VIEW_NAME     NVARCHAR(128)  NOT NULL,
                    SF_DATABASE   NVARCHAR(128)  NOT NULL,
                    SF_SCHEMA     NVARCHAR(128)  NOT NULL,
                    DESCRIPTION   NVARCHAR(500)  NULL,
                    VIEW_SQL      NVARCHAR(MAX)  NOT NULL,
                    VERSION       INT            NOT NULL DEFAULT 1,
                    COLUMN_COUNT  INT            NULL,
                    ROW_COUNT     BIGINT         NULL,
                    STATUS        NVARCHAR(20)   NOT NULL DEFAULT 'active',
                    CREATED_BY    NVARCHAR(128)  NULL,
                    CREATED_AT    DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME(),
                    UPDATED_BY    NVARCHAR(128)  NULL,
                    UPDATED_AT    DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME()
                )
            """))
            c.execute(text(f"""
                IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='UX_{VIEW_TABLE}_name')
                CREATE UNIQUE INDEX UX_{VIEW_TABLE}_name
                    ON dbo.{VIEW_TABLE} (SF_DATABASE, SF_SCHEMA, VIEW_NAME)
            """))
            c.execute(text(f"""
                IF OBJECT_ID('dbo.{VIEW_VERSION_TABLE}', 'U') IS NULL
                CREATE TABLE dbo.{VIEW_VERSION_TABLE} (
                    VERSION_ID    INT IDENTITY(1,1) PRIMARY KEY,
                    VIEW_ID       INT            NOT NULL,
                    VERSION       INT            NOT NULL,
                    ACTION        NVARCHAR(20)   NOT NULL,   -- created | replaced | dropped
                    VIEW_SQL      NVARCHAR(MAX)  NULL,
                    COLUMN_COUNT  INT            NULL,
                    ROW_COUNT     BIGINT         NULL,
                    CHANGED_BY    NVARCHAR(128)  NULL,
                    CHANGED_AT    DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME()
                )
            """))
            c.execute(text(f"""
                IF OBJECT_ID('dbo.{JOB_TABLE}', 'U') IS NULL
                CREATE TABLE dbo.{JOB_TABLE} (
                    JOB_ID          INT IDENTITY(1,1) PRIMARY KEY,
                    JOB_NAME        NVARCHAR(200)  NOT NULL,
                    DESCRIPTION     NVARCHAR(500)  NULL,
                    SOURCE_TYPE     NVARCHAR(20)   NOT NULL DEFAULT 'SNOWFLAKE',
                    SOURCE_OBJECT   NVARCHAR(400)  NOT NULL,   -- DB.SCHEMA.NAME
                    TARGET_TABLE    NVARCHAR(128)  NOT NULL,   -- GD_SF_* in Rep_data
                    LOAD_MODE       NVARCHAR(20)   NOT NULL DEFAULT 'replace',
                    KEY_COLS        NVARCHAR(MAX)  NULL,       -- JSON list
                    WATERMARK_COL   NVARCHAR(128)  NULL,
                    WATERMARK_VALUE NVARCHAR(100)  NULL,
                    TRIGGER_TYPE    NVARCHAR(20)   NOT NULL DEFAULT 'manual',
                    SCHEDULE_CONFIG NVARCHAR(MAX)  NULL,       -- JSON, times in IST
                    RETRY_ON_FAIL   BIT            NOT NULL DEFAULT 1,
                    RETRY_DELAY_MIN INT            NOT NULL DEFAULT 15,
                    ENABLED         BIT            NOT NULL DEFAULT 1,
                    NEXT_RUN_AT     DATETIME2(0)   NULL,       -- UTC
                    RETRY_AT        DATETIME2(0)   NULL,       -- UTC
                    LOCK_RUN_ID     BIGINT         NULL,
                    LOCK_HEARTBEAT  DATETIME2(0)   NULL,
                    LAST_RUN_ID     BIGINT         NULL,
                    LAST_RUN_AT     DATETIME2(0)   NULL,
                    LAST_STATUS     NVARCHAR(20)   NULL,
                    LAST_ROWS       BIGINT         NULL,
                    LAST_MESSAGE    NVARCHAR(1000) NULL,
                    CREATED_BY      NVARCHAR(128)  NULL,
                    CREATED_AT      DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME(),
                    UPDATED_BY      NVARCHAR(128)  NULL,
                    UPDATED_AT      DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME()
                )
            """))
            # Self-heal (2026-10-03): column mapping — rename / skip source columns.
            # COLUMN_MAP = what the user chose; APPLIED_COLUMN_MAP = the local
            # names the table actually has (so a rename can be done in place).
            for col in ("COLUMN_MAP", "APPLIED_COLUMN_MAP"):
                c.execute(text(f"""
                    IF COL_LENGTH('dbo.{JOB_TABLE}', '{col}') IS NULL
                    ALTER TABLE dbo.{JOB_TABLE} ADD {col} NVARCHAR(MAX) NULL
                """))
            # Self-heal (2026-10-01): per-job loader choice and the empty-source guard.
            c.execute(text(f"""
                IF COL_LENGTH('dbo.{JOB_TABLE}', 'LOADER_PREF') IS NULL
                ALTER TABLE dbo.{JOB_TABLE} ADD LOADER_PREF NVARCHAR(10) NOT NULL
                    CONSTRAINT DF_{JOB_TABLE}_LOADER_PREF DEFAULT 'bulk'
            """))
            c.execute(text(f"""
                IF COL_LENGTH('dbo.{JOB_TABLE}', 'ALLOW_EMPTY') IS NULL
                ALTER TABLE dbo.{JOB_TABLE} ADD ALLOW_EMPTY BIT NOT NULL
                    CONSTRAINT DF_{JOB_TABLE}_ALLOW_EMPTY DEFAULT 0
            """))
            # Self-heal (2026-10-14): "When the source changes" trigger. WATCH_CONFIG
            # = the user's settings (JSON); the rest is the change watcher's state.
            # Tokens are Snowflake SYSTEM$LAST_CHANGE_COMMIT_TIME values (ns, as text).
            for col, ddl in (("WATCH_CONFIG", "NVARCHAR(MAX) NULL"),
                             ("NEXT_CHECK_AT", "DATETIME2(0) NULL"),
                             ("CHANGE_TOKEN", "NVARCHAR(40) NULL"),
                             ("CHANGE_AT", "DATETIME2(0) NULL"),
                             ("CHANGE_TABLE", "NVARCHAR(400) NULL"),
                             ("SYNCED_TOKEN", "NVARCHAR(40) NULL"),
                             ("CHECKED_AT", "DATETIME2(0) NULL"),
                             ("CHECK_STATE", "NVARCHAR(20) NULL"),
                             ("CHECK_MESSAGE", "NVARCHAR(400) NULL")):
                c.execute(text(f"""
                    IF COL_LENGTH('dbo.{JOB_TABLE}', '{col}') IS NULL
                    ALTER TABLE dbo.{JOB_TABLE} ADD {col} {ddl}
                """))
            # Self-heal (2026-11-05): table prefix per job. USE_PREFIX = add
            # TARGET_PREFIX to the typed name (existing jobs: on, GD_SF_ — as
            # before). TARGET_ADOPTED = 1 when the job took over a table Get Data
            # didn't make (dropping it on delete then needs its name typed back).
            for col, ddl in (("USE_PREFIX", f"BIT NOT NULL CONSTRAINT DF_{JOB_TABLE}_USE_PREFIX DEFAULT 1"),
                             ("TARGET_PREFIX", f"NVARCHAR(30) NOT NULL CONSTRAINT DF_{JOB_TABLE}_TARGET_PREFIX "
                                               f"DEFAULT 'GD_SF_'"),
                             ("TARGET_ADOPTED", f"BIT NOT NULL CONSTRAINT DF_{JOB_TABLE}_TARGET_ADOPTED DEFAULT 0")):
                c.execute(text(f"""
                    IF COL_LENGTH('dbo.{JOB_TABLE}', '{col}') IS NULL
                    ALTER TABLE dbo.{JOB_TABLE} ADD {col} {ddl}
                """))
            # Self-heal (2026-11-10): Keep archive — a dated copy of the local table
            # in <TABLE>__ARCH after every successful run, for ARCHIVE_DAYS days,
            # filed under the newest ARCHIVE_DATE_COL value (else the run day, IST).
            for col, ddl in (("ARCHIVE_ON", f"BIT NOT NULL CONSTRAINT DF_{JOB_TABLE}_ARCHIVE_ON DEFAULT 0"),
                             ("ARCHIVE_DAYS", f"INT NOT NULL CONSTRAINT DF_{JOB_TABLE}_ARCHIVE_DAYS DEFAULT 30"),
                             ("ARCHIVE_DATE_COL", "NVARCHAR(128) NULL"),
                             # 2026-11-19: the job's category (free text, NULL = none) —
                             # Sync Jobs groups and filters by it, Run History filters by it.
                             ("CATEGORY", "NVARCHAR(60) NULL"),
                             # 2026-12-16: Keep change history — what each load changed goes to
                             # GD_CHANGE_LOG for HISTORY_DAYS days; HISTORY_SKIP = JSON list of the
                             # columns left out (every other column is watched, new ones too).
                             ("HISTORY_ON", f"BIT NOT NULL CONSTRAINT DF_{JOB_TABLE}_HISTORY_ON DEFAULT 0"),
                             ("HISTORY_DAYS", f"INT NOT NULL CONSTRAINT DF_{JOB_TABLE}_HISTORY_DAYS DEFAULT 365"),
                             ("HISTORY_SKIP", "NVARCHAR(MAX) NULL")):
                c.execute(text(f"""
                    IF COL_LENGTH('dbo.{JOB_TABLE}', '{col}') IS NULL
                    ALTER TABLE dbo.{JOB_TABLE} ADD {col} {ddl}
                """))
            c.execute(text(f"""
                IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_{JOB_TABLE}_due')
                CREATE INDEX IX_{JOB_TABLE}_due
                    ON dbo.{JOB_TABLE} (ENABLED, TRIGGER_TYPE, NEXT_RUN_AT)
            """))
            c.execute(text(f"""
                IF OBJECT_ID('dbo.{RUN_TABLE}', 'U') IS NULL
                CREATE TABLE dbo.{RUN_TABLE} (
                    RUN_ID             BIGINT IDENTITY(1,1) PRIMARY KEY,
                    JOB_ID             INT            NOT NULL,
                    JOB_NAME           NVARCHAR(200)  NULL,
                    SOURCE_TYPE        NVARCHAR(20)   NOT NULL DEFAULT 'SNOWFLAKE',
                    SOURCE_OBJECT      NVARCHAR(400)  NULL,
                    TARGET_TABLE       NVARCHAR(128)  NULL,
                    LOAD_MODE          NVARCHAR(20)   NULL,
                    RUN_TYPE           NVARCHAR(10)   NOT NULL,   -- AUTO | MANUAL
                    TRIGGERED_BY       NVARCHAR(128)  NULL,
                    ATTEMPT            INT            NOT NULL DEFAULT 1,
                    FULL_RELOAD        BIT            NOT NULL DEFAULT 0,
                    STATUS             NVARCHAR(20)   NOT NULL DEFAULT 'running',
                    STEP               NVARCHAR(200)  NULL,
                    SOURCE_ROWS        BIGINT         NULL,
                    ROWS_LOADED        BIGINT         NULL,
                    ROWS_INSERTED      BIGINT         NULL,
                    ROWS_UPDATED       BIGINT         NULL,
                    TARGET_ROWS_BEFORE BIGINT         NULL,
                    TARGET_ROWS_AFTER  BIGINT         NULL,
                    WATERMARK_FROM     NVARCHAR(100)  NULL,
                    WATERMARK_TO       NVARCHAR(100)  NULL,
                    SF_QUERY_ID        NVARCHAR(100)  NULL,
                    STARTED_AT         DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME(),
                    HEARTBEAT_AT       DATETIME2(0)   NULL,
                    COMPLETED_AT       DATETIME2(0)   NULL,
                    DURATION_MS        BIGINT         NULL,
                    MESSAGE            NVARCHAR(4000) NULL
                )
            """))
            # Self-heal: which loader a run used (bulk | classic), added 2026-10-01.
            c.execute(text(f"""
                IF COL_LENGTH('dbo.{RUN_TABLE}', 'LOADER') IS NULL
                ALTER TABLE dbo.{RUN_TABLE} ADD LOADER NVARCHAR(20) NULL
            """))
            # Self-heal: the column mapping a run used (source → local name), 2026-10-03.
            c.execute(text(f"""
                IF COL_LENGTH('dbo.{RUN_TABLE}', 'COLUMN_MAP') IS NULL
                ALTER TABLE dbo.{RUN_TABLE} ADD COLUMN_MAP NVARCHAR(MAX) NULL
            """))
            # Self-heal: Stop on a running run (STATUS 'stopped'), 2026-10-14.
            for col, ddl in (("STOP_REQUESTED_AT", "DATETIME2(0) NULL"),
                             ("STOP_REQUESTED_BY", "NVARCHAR(128) NULL")):
                c.execute(text(f"""
                    IF COL_LENGTH('dbo.{RUN_TABLE}', '{col}') IS NULL
                    ALTER TABLE dbo.{RUN_TABLE} ADD {col} {ddl}
                """))
            # Self-heal (2026-11-10): the failure mail of a run (get_data_notify) —
            # SENT | FAILED | NOT_SENT, and to whom or why not; and what a run's archive
            # step did — the date it was filed under, rows copied, done | failed (NULL = archive off).
            for col, ddl in (("MAIL_STATUS", "NVARCHAR(20) NULL"),
                             ("MAIL_NOTE", "NVARCHAR(500) NULL"),
                             ("ARCHIVE_DATE", "DATE NULL"),
                             ("ARCHIVE_ROWS", "BIGINT NULL"),
                             ("ARCHIVE_STATUS", "NVARCHAR(10) NULL"),
                             # 2026-11-19: where a run's time went — DURATION_MS is the whole run;
                             # ARCHIVE_MS = its archive step (copy + clean-up), WAIT_MS = time
                             # queued for a free run slot. Get Data's own time = the rest.
                             ("ARCHIVE_MS", "BIGINT NULL"),
                             ("WAIT_MS", "BIGINT NULL"),
                             # 2026-12-16: the change history of this load — values saved,
                             # done | failed (NULL = off, or nothing to compare with).
                             ("HISTORY_ROWS", "BIGINT NULL"),
                             ("HISTORY_STATUS", "NVARCHAR(10) NULL")):
                c.execute(text(f"""
                    IF COL_LENGTH('dbo.{RUN_TABLE}', '{col}') IS NULL
                    ALTER TABLE dbo.{RUN_TABLE} ADD {col} {ddl}
                """))
            # 2026-12-16: Keep change history. CHANGE_TYPE CHANGED (one row per value) | NEW | GONE
            # (one row per key, no column). Many rows repeat, so it is page-compressed.
            c.execute(text(f"""
                IF OBJECT_ID('dbo.{CHANGE_TABLE}', 'U') IS NULL
                BEGIN
                    CREATE TABLE dbo.{CHANGE_TABLE} (
                        CHANGE_ID    BIGINT IDENTITY(1,1) NOT NULL,
                        JOB_ID       INT             NOT NULL,
                        RUN_ID       BIGINT          NOT NULL,
                        CHANGED_AT   DATETIME2(0)    NOT NULL,   -- IST
                        CHANGE_TYPE  NVARCHAR(10)    NOT NULL,
                        KEY_VALUE    NVARCHAR(400)   NOT NULL,
                        COLUMN_NAME  NVARCHAR(128)   NULL,
                        OLD_VALUE    NVARCHAR(1000)  NULL,
                        NEW_VALUE    NVARCHAR(1000)  NULL
                    );
                    CREATE UNIQUE CLUSTERED INDEX CX_{CHANGE_TABLE}
                        ON dbo.{CHANGE_TABLE} (JOB_ID, CHANGED_AT, CHANGE_ID) WITH (DATA_COMPRESSION = PAGE);
                    CREATE INDEX IX_{CHANGE_TABLE}_key
                        ON dbo.{CHANGE_TABLE} (JOB_ID, KEY_VALUE) WITH (DATA_COMPRESSION = PAGE);
                END
            """))
            # 2026-11-05: module settings kept in the DB (shared by every server,
            # changed on the Sync Jobs page, no .env / restart). DEFAULT_PREFIX =
            # the table prefix a new sync job starts with; FAIL_MAIL_TO (2026-11-10)
            # = who gets a mail when a run fails.
            c.execute(text(f"""
                IF OBJECT_ID('dbo.{SETTING_TABLE}', 'U') IS NULL
                CREATE TABLE dbo.{SETTING_TABLE} (
                    SETTING_KEY    NVARCHAR(64)   NOT NULL PRIMARY KEY,
                    SETTING_VALUE  NVARCHAR(400)  NULL,
                    UPDATED_BY     NVARCHAR(128)  NULL,
                    UPDATED_AT     DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME()
                )
            """))
            # 2026-11-10: Failure Tracker. Incidents are read from GD_RUN (a run of
            # failed runs of one job until its next success, named by its first
            # failed run); only the review is stored, and every change is logged.
            c.execute(text(f"""
                IF OBJECT_ID('dbo.{REVIEW_TABLE}', 'U') IS NULL
                CREATE TABLE dbo.{REVIEW_TABLE} (
                    FIRST_RUN_ID   BIGINT          NOT NULL PRIMARY KEY,
                    JOB_ID         INT             NOT NULL,
                    REVIEW_STATUS  NVARCHAR(20)    NOT NULL DEFAULT 'PENDING',
                    ROOT_CAUSE     NVARCHAR(1000)  NULL,
                    ACTION         NVARCHAR(1000)  NULL,
                    OWNER          NVARCHAR(200)   NULL,
                    UPDATED_BY     NVARCHAR(128)   NULL,
                    UPDATED_AT     DATETIME2(0)    NOT NULL DEFAULT SYSDATETIME()
                )
            """))
            c.execute(text(f"""
                IF OBJECT_ID('dbo.{REVIEW_LOG_TABLE}', 'U') IS NULL
                CREATE TABLE dbo.{REVIEW_LOG_TABLE} (
                    LOG_ID         BIGINT IDENTITY(1,1) PRIMARY KEY,
                    FIRST_RUN_ID   BIGINT          NOT NULL,
                    CHANGED_BY     NVARCHAR(128)   NULL,
                    CHANGED_AT     DATETIME2(0)    NOT NULL DEFAULT SYSDATETIME(),
                    CHANGES        NVARCHAR(4000)  NULL
                )
            """))
            c.execute(text(f"""
                IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_{REVIEW_LOG_TABLE}_run')
                CREATE INDEX IX_{REVIEW_LOG_TABLE}_run ON dbo.{REVIEW_LOG_TABLE} (FIRST_RUN_ID, LOG_ID DESC)
            """))
            c.execute(text(f"""
                IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_{RUN_TABLE}_job')
                CREATE INDEX IX_{RUN_TABLE}_job ON dbo.{RUN_TABLE} (JOB_ID, RUN_ID DESC)
            """))
            c.execute(text(f"""
                IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name='IX_{RUN_TABLE}_started')
                CREATE INDEX IX_{RUN_TABLE}_started ON dbo.{RUN_TABLE} (STARTED_AT DESC)
                    INCLUDE (RUN_TYPE, STATUS, ROWS_LOADED)
            """))
        _ready = True
