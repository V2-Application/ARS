/* ============================================================================
   038 · Get Data module (Rep_data)
   ----------------------------------------------------------------------------
   Reference DDL. The app creates these tables itself on first use
   (app/services/get_data_schema.py) — keep both in sync. Idempotent.

     GD_VIEW          Snowflake views created through the module
     GD_VIEW_VERSION  every saved version of a view's SQL
     GD_JOB           sync jobs: Snowflake view/table → local GD_SF_* table
     GD_RUN           run history, one row per run (AUTO | MANUAL)

   Synced data tables are created by the loader and always start with GD_SF_.
   No metadata table may use that prefix.
   Spec: frontend/public/docs/manual/get_data.md
   ============================================================================ */

IF OBJECT_ID('dbo.GD_VIEW', 'U') IS NULL
CREATE TABLE dbo.GD_VIEW (
    VIEW_ID       INT IDENTITY(1,1) PRIMARY KEY,
    VIEW_NAME     NVARCHAR(128)  NOT NULL,
    SF_DATABASE   NVARCHAR(128)  NOT NULL,
    SF_SCHEMA     NVARCHAR(128)  NOT NULL,
    DESCRIPTION   NVARCHAR(500)  NULL,
    VIEW_SQL      NVARCHAR(MAX)  NOT NULL,
    VERSION       INT            NOT NULL DEFAULT 1,
    COLUMN_COUNT  INT            NULL,
    ROW_COUNT     BIGINT         NULL,
    STATUS        NVARCHAR(20)   NOT NULL DEFAULT 'active',     -- active | dropped
    CREATED_BY    NVARCHAR(128)  NULL,
    CREATED_AT    DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME(),
    UPDATED_BY    NVARCHAR(128)  NULL,
    UPDATED_AT    DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME()
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'UX_GD_VIEW_name')
CREATE UNIQUE INDEX UX_GD_VIEW_name ON dbo.GD_VIEW (SF_DATABASE, SF_SCHEMA, VIEW_NAME);
GO

IF OBJECT_ID('dbo.GD_VIEW_VERSION', 'U') IS NULL
CREATE TABLE dbo.GD_VIEW_VERSION (
    VERSION_ID    INT IDENTITY(1,1) PRIMARY KEY,
    VIEW_ID       INT            NOT NULL,
    VERSION       INT            NOT NULL,
    ACTION        NVARCHAR(20)   NOT NULL,                      -- created | replaced | dropped
    VIEW_SQL      NVARCHAR(MAX)  NULL,
    COLUMN_COUNT  INT            NULL,
    ROW_COUNT     BIGINT         NULL,
    CHANGED_BY    NVARCHAR(128)  NULL,
    CHANGED_AT    DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME()
);
GO

IF OBJECT_ID('dbo.GD_JOB', 'U') IS NULL
CREATE TABLE dbo.GD_JOB (
    JOB_ID          INT IDENTITY(1,1) PRIMARY KEY,
    JOB_NAME        NVARCHAR(200)  NOT NULL,
    DESCRIPTION     NVARCHAR(500)  NULL,
    SOURCE_TYPE     NVARCHAR(20)   NOT NULL DEFAULT 'SNOWFLAKE',
    SOURCE_OBJECT   NVARCHAR(400)  NOT NULL,                    -- DB.SCHEMA.NAME
    TARGET_TABLE    NVARCHAR(128)  NOT NULL,                    -- GD_SF_* by default (USE_PREFIX / TARGET_PREFIX)
    LOAD_MODE       NVARCHAR(20)   NOT NULL DEFAULT 'replace',  -- replace | incremental | append
    KEY_COLS        NVARCHAR(MAX)  NULL,                        -- JSON list
    WATERMARK_COL   NVARCHAR(128)  NULL,
    WATERMARK_VALUE NVARCHAR(100)  NULL,                        -- last loaded max (UTC for timestamps)
    TRIGGER_TYPE    NVARCHAR(20)   NOT NULL DEFAULT 'manual',   -- manual | schedule | on_change
    SCHEDULE_CONFIG NVARCHAR(MAX)  NULL,                        -- JSON, times in IST
    RETRY_ON_FAIL   BIT            NOT NULL DEFAULT 1,
    RETRY_DELAY_MIN INT            NOT NULL DEFAULT 15,
    ENABLED         BIT            NOT NULL DEFAULT 1,
    NEXT_RUN_AT     DATETIME2(0)   NULL,                        -- UTC
    RETRY_AT        DATETIME2(0)   NULL,                        -- UTC
    LOCK_RUN_ID     BIGINT         NULL,                        -- run holding the job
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
);
GO
-- 2026-10-03: column mapping. COLUMN_MAP = the user's choice, JSON
-- [{"source":"WERKS","name":"ST_CD","load":true}, ...]; APPLIED_COLUMN_MAP = the
-- local names the table has now, JSON {"WERKS":"ST_CD"}, used to rename in place.
IF COL_LENGTH('dbo.GD_JOB', 'COLUMN_MAP') IS NULL
ALTER TABLE dbo.GD_JOB ADD COLUMN_MAP NVARCHAR(MAX) NULL;
GO
IF COL_LENGTH('dbo.GD_JOB', 'APPLIED_COLUMN_MAP') IS NULL
ALTER TABLE dbo.GD_JOB ADD APPLIED_COLUMN_MAP NVARCHAR(MAX) NULL;
GO
IF COL_LENGTH('dbo.GD_RUN', 'COLUMN_MAP') IS NULL
ALTER TABLE dbo.GD_RUN ADD COLUMN_MAP NVARCHAR(MAX) NULL;
GO
-- 2026-10-01: per-job loader (bulk default | classic) and the empty-source guard
IF COL_LENGTH('dbo.GD_JOB', 'LOADER_PREF') IS NULL
ALTER TABLE dbo.GD_JOB ADD LOADER_PREF NVARCHAR(10) NOT NULL CONSTRAINT DF_GD_JOB_LOADER_PREF DEFAULT 'bulk';
GO
IF COL_LENGTH('dbo.GD_JOB', 'ALLOW_EMPTY') IS NULL
ALTER TABLE dbo.GD_JOB ADD ALLOW_EMPTY BIT NOT NULL CONSTRAINT DF_GD_JOB_ALLOW_EMPTY DEFAULT 0;
GO
-- 2026-10-14: "When the source changes" trigger (TRIGGER_TYPE 'on_change').
-- WATCH_CONFIG = settings JSON {tables, check_every_min, quiet_min, window_start,
-- window_end, weekdays, min_gap_min, safety_time}. SCHEDULE_CONFIG / NEXT_RUN_AT
-- hold the optional daily safety run. The rest is the change watcher's state;
-- tokens are Snowflake SYSTEM$LAST_CHANGE_COMMIT_TIME values (ns, as text).
IF COL_LENGTH('dbo.GD_JOB', 'WATCH_CONFIG') IS NULL ALTER TABLE dbo.GD_JOB ADD WATCH_CONFIG NVARCHAR(MAX) NULL;
IF COL_LENGTH('dbo.GD_JOB', 'NEXT_CHECK_AT') IS NULL ALTER TABLE dbo.GD_JOB ADD NEXT_CHECK_AT DATETIME2(0) NULL;
IF COL_LENGTH('dbo.GD_JOB', 'CHANGE_TOKEN') IS NULL ALTER TABLE dbo.GD_JOB ADD CHANGE_TOKEN NVARCHAR(40) NULL;
IF COL_LENGTH('dbo.GD_JOB', 'CHANGE_AT') IS NULL ALTER TABLE dbo.GD_JOB ADD CHANGE_AT DATETIME2(0) NULL;
IF COL_LENGTH('dbo.GD_JOB', 'CHANGE_TABLE') IS NULL ALTER TABLE dbo.GD_JOB ADD CHANGE_TABLE NVARCHAR(400) NULL;
IF COL_LENGTH('dbo.GD_JOB', 'SYNCED_TOKEN') IS NULL ALTER TABLE dbo.GD_JOB ADD SYNCED_TOKEN NVARCHAR(40) NULL;
IF COL_LENGTH('dbo.GD_JOB', 'CHECKED_AT') IS NULL ALTER TABLE dbo.GD_JOB ADD CHECKED_AT DATETIME2(0) NULL;
IF COL_LENGTH('dbo.GD_JOB', 'CHECK_STATE') IS NULL ALTER TABLE dbo.GD_JOB ADD CHECK_STATE NVARCHAR(20) NULL;
IF COL_LENGTH('dbo.GD_JOB', 'CHECK_MESSAGE') IS NULL ALTER TABLE dbo.GD_JOB ADD CHECK_MESSAGE NVARCHAR(400) NULL;
GO
-- 2026-11-05: table prefix per job. USE_PREFIX = add TARGET_PREFIX to the typed name
-- (existing jobs: on, 'GD_SF_' — unchanged). TARGET_ADOPTED = 1 when the job took over a
-- table Get Data didn't make; dropping it on delete then needs its name typed back.
IF COL_LENGTH('dbo.GD_JOB', 'USE_PREFIX') IS NULL
ALTER TABLE dbo.GD_JOB ADD USE_PREFIX BIT NOT NULL CONSTRAINT DF_GD_JOB_USE_PREFIX DEFAULT 1;
IF COL_LENGTH('dbo.GD_JOB', 'TARGET_PREFIX') IS NULL
ALTER TABLE dbo.GD_JOB ADD TARGET_PREFIX NVARCHAR(30) NOT NULL CONSTRAINT DF_GD_JOB_TARGET_PREFIX DEFAULT 'GD_SF_';
IF COL_LENGTH('dbo.GD_JOB', 'TARGET_ADOPTED') IS NULL
ALTER TABLE dbo.GD_JOB ADD TARGET_ADOPTED BIT NOT NULL CONSTRAINT DF_GD_JOB_TARGET_ADOPTED DEFAULT 0;
GO
-- 2026-11-05: module settings in the DB (shared by every server, set on the Sync Jobs
-- page — no .env). DEFAULT_PREFIX = the table prefix a new sync job starts with;
-- FAIL_MAIL_TO (2026-11-10) = the addresses mailed when a run fails.
IF OBJECT_ID('dbo.GD_SETTING', 'U') IS NULL
CREATE TABLE dbo.GD_SETTING (
    SETTING_KEY    NVARCHAR(64)   NOT NULL PRIMARY KEY,
    SETTING_VALUE  NVARCHAR(400)  NULL,
    UPDATED_BY     NVARCHAR(128)  NULL,
    UPDATED_AT     DATETIME2(0)   NOT NULL DEFAULT SYSDATETIME()
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_GD_JOB_due')
CREATE INDEX IX_GD_JOB_due ON dbo.GD_JOB (ENABLED, TRIGGER_TYPE, NEXT_RUN_AT);
GO

IF OBJECT_ID('dbo.GD_RUN', 'U') IS NULL
CREATE TABLE dbo.GD_RUN (
    RUN_ID             BIGINT IDENTITY(1,1) PRIMARY KEY,
    JOB_ID             INT            NOT NULL,
    JOB_NAME           NVARCHAR(200)  NULL,
    SOURCE_TYPE        NVARCHAR(20)   NOT NULL DEFAULT 'SNOWFLAKE',
    SOURCE_OBJECT      NVARCHAR(400)  NULL,
    TARGET_TABLE       NVARCHAR(128)  NULL,
    LOAD_MODE          NVARCHAR(20)   NULL,
    RUN_TYPE           NVARCHAR(10)   NOT NULL,                 -- AUTO | MANUAL
    TRIGGERED_BY       NVARCHAR(128)  NULL,
    ATTEMPT            INT            NOT NULL DEFAULT 1,       -- 2 = automatic retry
    FULL_RELOAD        BIT            NOT NULL DEFAULT 0,
    STATUS             NVARCHAR(20)   NOT NULL DEFAULT 'running', -- running | success | failed | skipped | stopped
    STEP               NVARCHAR(200)  NULL,
    SOURCE_ROWS        BIGINT         NULL,                     -- rows Snowflake returned
    ROWS_LOADED        BIGINT         NULL,                     -- rows that reached SQL Server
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
);
GO
-- 2026-10-01: which loader a run used — bulk (bcp) or classic (parameterised inserts)
IF COL_LENGTH('dbo.GD_RUN', 'LOADER') IS NULL
ALTER TABLE dbo.GD_RUN ADD LOADER NVARCHAR(20) NULL;
GO
-- 2026-10-14: Stop on a running run. The worker running it polls these; the run
-- ends as STATUS 'stopped' with the live table unchanged.
IF COL_LENGTH('dbo.GD_RUN', 'STOP_REQUESTED_AT') IS NULL
ALTER TABLE dbo.GD_RUN ADD STOP_REQUESTED_AT DATETIME2(0) NULL;
GO
IF COL_LENGTH('dbo.GD_RUN', 'STOP_REQUESTED_BY') IS NULL
ALTER TABLE dbo.GD_RUN ADD STOP_REQUESTED_BY NVARCHAR(128) NULL;
GO
-- 2026-11-10: the failure mail of a run (GD_SETTING FAIL_MAIL_TO) — SENT | FAILED |
-- NOT_SENT, and to whom or why not. Also set on a retry's "recovered" mail.
IF COL_LENGTH('dbo.GD_RUN', 'MAIL_STATUS') IS NULL
ALTER TABLE dbo.GD_RUN ADD MAIL_STATUS NVARCHAR(20) NULL;
GO
IF COL_LENGTH('dbo.GD_RUN', 'MAIL_NOTE') IS NULL
ALTER TABLE dbo.GD_RUN ADD MAIL_NOTE NVARCHAR(500) NULL;
GO
-- 2026-11-10: Failure Tracker. An incident (a run of failed runs of one job until its
-- next success) is read from GD_RUN and named by its first failed run; only its review
-- is stored here, and every change is logged.
IF OBJECT_ID('dbo.GD_FAIL_REVIEW', 'U') IS NULL
CREATE TABLE dbo.GD_FAIL_REVIEW (
    FIRST_RUN_ID   BIGINT          NOT NULL PRIMARY KEY,   -- the incident's first failed run
    JOB_ID         INT             NOT NULL,
    REVIEW_STATUS  NVARCHAR(20)    NOT NULL DEFAULT 'PENDING', -- PENDING | IN_PROGRESS | FIXED | NO_ACTION
    ROOT_CAUSE     NVARCHAR(1000)  NULL,
    ACTION         NVARCHAR(1000)  NULL,                    -- the permanent fix
    OWNER          NVARCHAR(200)   NULL,
    UPDATED_BY     NVARCHAR(128)   NULL,
    UPDATED_AT     DATETIME2(0)    NOT NULL DEFAULT SYSDATETIME()
);
GO
IF OBJECT_ID('dbo.GD_FAIL_REVIEW_LOG', 'U') IS NULL
CREATE TABLE dbo.GD_FAIL_REVIEW_LOG (
    LOG_ID         BIGINT IDENTITY(1,1) PRIMARY KEY,
    FIRST_RUN_ID   BIGINT          NOT NULL,
    CHANGED_BY     NVARCHAR(128)   NULL,
    CHANGED_AT     DATETIME2(0)    NOT NULL DEFAULT SYSDATETIME(),
    CHANGES        NVARCHAR(4000)  NULL                     -- JSON [{field, from, to}]
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_GD_FAIL_REVIEW_LOG_run')
CREATE INDEX IX_GD_FAIL_REVIEW_LOG_run ON dbo.GD_FAIL_REVIEW_LOG (FIRST_RUN_ID, LOG_ID DESC);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_GD_RUN_job')
CREATE INDEX IX_GD_RUN_job ON dbo.GD_RUN (JOB_ID, RUN_ID DESC);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_GD_RUN_started')
CREATE INDEX IX_GD_RUN_started ON dbo.GD_RUN (STARTED_AT DESC) INCLUDE (RUN_TYPE, STATUS, ROWS_LOADED);
GO

-- 2026-11-10: Keep archive — a dated copy of a job's local table in <TABLE>__ARCH after every
-- successful run, for ARCHIVE_DAYS days (the archive table itself is made by the first
-- archived run: _GD_SNAP_DATE DATE, _GD_ARCHIVED_AT DATETIME2(0) + the table's columns,
-- clustered columnstore). The run records what its copy did.
IF COL_LENGTH('dbo.GD_JOB', 'ARCHIVE_ON') IS NULL
ALTER TABLE dbo.GD_JOB ADD ARCHIVE_ON BIT NOT NULL CONSTRAINT DF_GD_JOB_ARCHIVE_ON DEFAULT 0;
GO
IF COL_LENGTH('dbo.GD_JOB', 'ARCHIVE_DAYS') IS NULL
ALTER TABLE dbo.GD_JOB ADD ARCHIVE_DAYS INT NOT NULL CONSTRAINT DF_GD_JOB_ARCHIVE_DAYS DEFAULT 30;
GO
IF COL_LENGTH('dbo.GD_JOB', 'ARCHIVE_DATE_COL') IS NULL
ALTER TABLE dbo.GD_JOB ADD ARCHIVE_DATE_COL NVARCHAR(128) NULL;
GO
IF COL_LENGTH('dbo.GD_RUN', 'ARCHIVE_DATE') IS NULL
ALTER TABLE dbo.GD_RUN ADD ARCHIVE_DATE DATE NULL;
GO
IF COL_LENGTH('dbo.GD_RUN', 'ARCHIVE_ROWS') IS NULL
ALTER TABLE dbo.GD_RUN ADD ARCHIVE_ROWS BIGINT NULL;
GO
IF COL_LENGTH('dbo.GD_RUN', 'ARCHIVE_STATUS') IS NULL
ALTER TABLE dbo.GD_RUN ADD ARCHIVE_STATUS NVARCHAR(10) NULL;
GO
-- 2026-11-19: where a run's time went. DURATION_MS = the whole run; ARCHIVE_MS = its archive
-- step (copy + clean-up); WAIT_MS = queued for a free run slot. Get Data's own time = the rest.
IF COL_LENGTH('dbo.GD_RUN', 'ARCHIVE_MS') IS NULL
ALTER TABLE dbo.GD_RUN ADD ARCHIVE_MS BIGINT NULL;
GO
IF COL_LENGTH('dbo.GD_RUN', 'WAIT_MS') IS NULL
ALTER TABLE dbo.GD_RUN ADD WAIT_MS BIGINT NULL;
GO
-- 2026-11-19: the job's category (free text, NULL = none): Sync Jobs groups / filters by it.
IF COL_LENGTH('dbo.GD_JOB', 'CATEGORY') IS NULL
ALTER TABLE dbo.GD_JOB ADD CATEGORY NVARCHAR(60) NULL;
GO

-- 2026-12-16: Keep change history - what each load changed in a job's local table (key, column, old value, new
-- value) goes to GD_CHANGE_LOG for HISTORY_DAYS days. HISTORY_SKIP = JSON list of the columns left out.
IF COL_LENGTH('dbo.GD_JOB', 'HISTORY_ON') IS NULL
ALTER TABLE dbo.GD_JOB ADD HISTORY_ON BIT NOT NULL CONSTRAINT DF_GD_JOB_HISTORY_ON DEFAULT 0;
GO
IF COL_LENGTH('dbo.GD_JOB', 'HISTORY_DAYS') IS NULL
ALTER TABLE dbo.GD_JOB ADD HISTORY_DAYS INT NOT NULL CONSTRAINT DF_GD_JOB_HISTORY_DAYS DEFAULT 365;
GO
IF COL_LENGTH('dbo.GD_JOB', 'HISTORY_SKIP') IS NULL
ALTER TABLE dbo.GD_JOB ADD HISTORY_SKIP NVARCHAR(MAX) NULL;
GO
IF COL_LENGTH('dbo.GD_RUN', 'HISTORY_ROWS') IS NULL
ALTER TABLE dbo.GD_RUN ADD HISTORY_ROWS BIGINT NULL;
GO
IF COL_LENGTH('dbo.GD_RUN', 'HISTORY_STATUS') IS NULL
ALTER TABLE dbo.GD_RUN ADD HISTORY_STATUS NVARCHAR(10) NULL;
GO
IF OBJECT_ID('dbo.GD_CHANGE_LOG', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.GD_CHANGE_LOG (
        CHANGE_ID    BIGINT IDENTITY(1,1) NOT NULL,
        JOB_ID       INT             NOT NULL,
        RUN_ID       BIGINT          NOT NULL,
        CHANGED_AT   DATETIME2(0)    NOT NULL,   -- IST
        CHANGE_TYPE  NVARCHAR(10)    NOT NULL,   -- CHANGED | NEW | GONE
        KEY_VALUE    NVARCHAR(400)   NOT NULL,
        COLUMN_NAME  NVARCHAR(128)   NULL,
        OLD_VALUE    NVARCHAR(1000)  NULL,
        NEW_VALUE    NVARCHAR(1000)  NULL
    );
    CREATE UNIQUE CLUSTERED INDEX CX_GD_CHANGE_LOG
        ON dbo.GD_CHANGE_LOG (JOB_ID, CHANGED_AT, CHANGE_ID) WITH (DATA_COMPRESSION = PAGE);
    CREATE INDEX IX_GD_CHANGE_LOG_key
        ON dbo.GD_CHANGE_LOG (JOB_ID, KEY_VALUE) WITH (DATA_COMPRESSION = PAGE);
END
GO
