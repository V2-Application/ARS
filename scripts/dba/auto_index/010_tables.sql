/* ============================================================================
   010_tables.sql : tables of ARS_DBA
   Auto Indexing, Phase A (docs/obsidian/Auto Indexing (Design).md, section 3)

   Every time is IST (SYSDATETIME(); the server's clock is IST).
   Can be run again: a table that exists is left as it is, with its rows.
   Phase B adds IDX_RECOMMENDATION and IDX_ACTION_LOG; they are not made here.

   How the counter tables work
     SQL Server's own counters only go up, and start again from 0 when SQL Server restarts or the database changes
     state (READ_ONLY, OFFLINE, restore). Every run stores the counter as it is (CUM_...) and what was added since
     the run before (the other columns). IDX_DB_STATE says, for each run and database, from when that difference
     counts (COUNTED_FROM) and whether the counters had started again (IS_RESET).
   ============================================================================ */
USE [ARS_DBA];
GO
-- Settings: one row per key. Change a value with usp_idx_set_setting, which checks it first.
IF OBJECT_ID(N'dbo.IDX_SETTINGS', N'U') IS NULL
CREATE TABLE dbo.IDX_SETTINGS (
    SETTING_KEY    varchar(50)    NOT NULL,
    SETTING_VALUE  nvarchar(400)  NOT NULL,
    VALUE_KIND     varchar(10)    NOT NULL,   -- INT / TIME / WINDOWS / DAYS / CHOICE / DBS
    ALLOWED        nvarchar(200)  NULL,       -- INT: 'low-high'; CHOICE: 'A,B,C'
    DESCRIPTION    nvarchar(600)  NOT NULL,
    UPDATED_BY     nvarchar(128)  NOT NULL CONSTRAINT DF_IDX_SETTINGS_BY DEFAULT (N'system'),
    UPDATED_AT     datetime2(0)   NOT NULL CONSTRAINT DF_IDX_SETTINGS_AT DEFAULT (SYSDATETIME()),
    CONSTRAINT PK_IDX_SETTINGS PRIMARY KEY CLUSTERED (SETTING_KEY)
);
GO
-- Tables the engine leaves alone. TABLE_PATTERN is a LIKE pattern: write [_] for a real underscore.
IF OBJECT_ID(N'dbo.IDX_EXCLUDE', N'U') IS NULL
CREATE TABLE dbo.IDX_EXCLUDE (
    EXCLUDE_ID     int IDENTITY(1,1) NOT NULL,
    DB_NAME        sysname        NOT NULL,
    TABLE_PATTERN  nvarchar(200)  NOT NULL,
    KIND           varchar(12)    NOT NULL,   -- EXCLUDE = no automatic index; REVIEW_ONLY = only with approval
    SKIP_MAINT     bit            NOT NULL CONSTRAINT DF_IDX_EXCLUDE_SM DEFAULT (0),   -- 1 = the night maintenance skips it too
    REASON         nvarchar(400)  NOT NULL,
    ADDED_BY       nvarchar(128)  NOT NULL CONSTRAINT DF_IDX_EXCLUDE_BY DEFAULT (N'system'),
    ADDED_AT       datetime2(0)   NOT NULL CONSTRAINT DF_IDX_EXCLUDE_AT DEFAULT (SYSDATETIME()),
    CONSTRAINT PK_IDX_EXCLUDE PRIMARY KEY CLUSTERED (EXCLUDE_ID),
    CONSTRAINT UQ_IDX_EXCLUDE UNIQUE (DB_NAME, TABLE_PATTERN),
    CONSTRAINT CK_IDX_EXCLUDE CHECK (KIND IN ('EXCLUDE', 'REVIEW_ONLY'))
);
GO
-- One row per run of any ARS_DBA job: what it did, or why it did nothing.
IF OBJECT_ID(N'dbo.IDX_RUN', N'U') IS NULL
CREATE TABLE dbo.IDX_RUN (
    RUN_ID         bigint IDENTITY(1,1) NOT NULL,
    KIND           varchar(12)    NOT NULL,   -- RECORD / INDEX / CHECKDB
    STARTED_AT     datetime2(0)   NOT NULL CONSTRAINT DF_IDX_RUN_AT DEFAULT (SYSDATETIME()),
    ENDED_AT       datetime2(0)   NULL,
    STATUS         varchar(10)    NOT NULL,   -- RUNNING / DONE / PARTIAL / SKIPPED / FAILED
    DETAIL         nvarchar(2000) NULL,
    ERROR_TEXT     nvarchar(2000) NULL,
    CONSTRAINT PK_IDX_RUN PRIMARY KEY CLUSTERED (RUN_ID),
    CONSTRAINT CK_IDX_RUN CHECK (STATUS IN ('RUNNING', 'DONE', 'PARTIAL', 'SKIPPED', 'FAILED'))
);
GO
-- One row per Recorder run and database: the reset check.
IF OBJECT_ID(N'dbo.IDX_DB_STATE', N'U') IS NULL
CREATE TABLE dbo.IDX_DB_STATE (
    DB_NAME        sysname        NOT NULL,
    SNAP_AT        datetime2(0)   NOT NULL,
    SQL_STARTED_AT datetime2(3)   NOT NULL,
    DB_CREATED_AT  datetime2(3)   NOT NULL,   -- changes when the database is restored or attached
    FILE_IO_BYTES  bigint         NOT NULL,   -- read + written since the database was opened; goes down when it was closed
    IS_RESET       bit            NOT NULL,   -- 1 = the counters started again since the run before (also on the first run)
    RESET_WHY      nvarchar(100)  NULL,
    COUNTED_FROM   datetime2(0)   NOT NULL,   -- this run's differences count from here to SNAP_AT
    CONSTRAINT PK_IDX_DB_STATE PRIMARY KEY CLUSTERED (DB_NAME, SNAP_AT)
);
GO
-- Reads and writes per index (sys.dm_db_index_usage_stats), every run.
IF OBJECT_ID(N'dbo.IDX_USAGE_SNAPSHOT', N'U') IS NULL
CREATE TABLE dbo.IDX_USAGE_SNAPSHOT (
    SNAP_AT        datetime2(0)   NOT NULL,
    DB_NAME        sysname        NOT NULL,
    OBJECT_ID      int            NOT NULL,
    INDEX_ID       int            NOT NULL,
    SCHEMA_NAME    sysname        NOT NULL,
    TABLE_NAME     sysname        NOT NULL,
    INDEX_NAME     sysname        NULL,       -- NULL = the table itself (a heap)
    CUM_SEEKS      bigint         NOT NULL,
    CUM_SCANS      bigint         NOT NULL,
    CUM_LOOKUPS    bigint         NOT NULL,
    CUM_UPDATES    bigint         NOT NULL,
    SEEKS          bigint         NOT NULL,
    SCANS          bigint         NOT NULL,
    LOOKUPS        bigint         NOT NULL,
    UPDATES        bigint         NOT NULL,
    LAST_READ_AT   datetime2(0)   NULL,
    IS_RESET       bit            NOT NULL,   -- 1 = this index's counter started again
    CONSTRAINT PK_IDX_USAGE_SNAPSHOT PRIMARY KEY CLUSTERED (SNAP_AT, DB_NAME, OBJECT_ID, INDEX_ID) WITH (DATA_COMPRESSION = PAGE)
);
GO
-- Row changes and waits per index (sys.dm_db_index_operational_stats), every run.
IF OBJECT_ID(N'dbo.IDX_OPS_SNAPSHOT', N'U') IS NULL
CREATE TABLE dbo.IDX_OPS_SNAPSHOT (
    SNAP_AT            datetime2(0) NOT NULL,
    DB_NAME            sysname      NOT NULL,
    OBJECT_ID          int          NOT NULL,
    INDEX_ID           int          NOT NULL,
    SCHEMA_NAME        sysname      NOT NULL,
    TABLE_NAME         sysname      NOT NULL,
    INDEX_NAME         sysname      NULL,
    CUM_INSERTS        bigint       NOT NULL,
    CUM_UPDATES        bigint       NOT NULL,
    CUM_DELETES        bigint       NOT NULL,
    CUM_ROW_LOCK_WAITS bigint       NOT NULL,
    CUM_ROW_LOCK_MS    bigint       NOT NULL,
    CUM_PAGE_LOCK_WAITS bigint      NOT NULL,
    CUM_PAGE_LOCK_MS   bigint       NOT NULL,
    CUM_LATCH_WAITS    bigint       NOT NULL,
    CUM_LATCH_MS       bigint       NOT NULL,
    CUM_IO_LATCH_WAITS bigint       NOT NULL,
    CUM_IO_LATCH_MS    bigint       NOT NULL,
    INSERTS            bigint       NOT NULL,
    UPDATES            bigint       NOT NULL,
    DELETES            bigint       NOT NULL,
    ROW_LOCK_WAITS     bigint       NOT NULL,
    ROW_LOCK_MS        bigint       NOT NULL,
    PAGE_LOCK_WAITS    bigint       NOT NULL,
    PAGE_LOCK_MS       bigint       NOT NULL,
    LATCH_WAITS        bigint       NOT NULL,
    LATCH_MS           bigint       NOT NULL,
    IO_LATCH_WAITS     bigint       NOT NULL,
    IO_LATCH_MS        bigint       NOT NULL,
    IS_RESET           bit          NOT NULL,
    CONSTRAINT PK_IDX_OPS_SNAPSHOT PRIMARY KEY CLUSTERED (SNAP_AT, DB_NAME, OBJECT_ID, INDEX_ID) WITH (DATA_COMPRESSION = PAGE)
);
GO
-- Missing-index hints: the columns once per hint (they are long), the numbers per run in IDX_MISSING_SNAPSHOT.
IF OBJECT_ID(N'dbo.IDX_MISSING_HINT', N'U') IS NULL
CREATE TABLE dbo.IDX_MISSING_HINT (
    HINT_HASH       binary(32)     NOT NULL,  -- of database, table and the three column lists
    DB_NAME         sysname        NOT NULL,
    SCHEMA_NAME     sysname        NOT NULL,
    TABLE_NAME      sysname        NOT NULL,
    EQUALITY_COLS   nvarchar(max)  NULL,
    INEQUALITY_COLS nvarchar(max)  NULL,
    INCLUDED_COLS   nvarchar(max)  NULL,
    FIRST_SEEN_AT   datetime2(0)   NOT NULL,
    LAST_SEEN_AT    datetime2(0)   NOT NULL,
    CONSTRAINT PK_IDX_MISSING_HINT PRIMARY KEY CLUSTERED (HINT_HASH)
);
GO
IF OBJECT_ID(N'dbo.IDX_MISSING_SNAPSHOT', N'U') IS NULL
CREATE TABLE dbo.IDX_MISSING_SNAPSHOT (
    SNAP_AT        datetime2(0)   NOT NULL,
    DB_NAME        sysname        NOT NULL,
    HINT_HASH      binary(32)     NOT NULL,
    CUM_SEEKS      bigint         NOT NULL,
    CUM_SCANS      bigint         NOT NULL,
    SEEKS          bigint         NOT NULL,
    SCANS          bigint         NOT NULL,
    AVG_COST       float          NOT NULL,   -- SQL Server's averages since its counter started
    AVG_IMPACT     float          NOT NULL,
    IS_RESET       bit            NOT NULL,
    CONSTRAINT PK_IDX_MISSING_SNAPSHOT PRIMARY KEY CLUSTERED (SNAP_AT, DB_NAME, HINT_HASH) WITH (DATA_COMPRESSION = PAGE)
);
GO
-- Size and rows of every table and index, once a day.
IF OBJECT_ID(N'dbo.IDX_SIZE_SNAPSHOT', N'U') IS NULL
CREATE TABLE dbo.IDX_SIZE_SNAPSHOT (
    SNAP_DATE      date           NOT NULL,
    DB_NAME        sysname        NOT NULL,
    OBJECT_ID      int            NOT NULL,
    INDEX_ID       int            NOT NULL,
    SCHEMA_NAME    sysname        NOT NULL,
    TABLE_NAME     sysname        NOT NULL,
    INDEX_NAME     sysname        NULL,
    KIND           nvarchar(60)   NOT NULL,   -- HEAP / CLUSTERED / NONCLUSTERED / ... COLUMNSTORE
    ROW_COUNT      bigint         NOT NULL,
    USED_MB        decimal(18,2)  NOT NULL,
    COMPRESSION    nvarchar(60)   NULL,
    CONSTRAINT PK_IDX_SIZE_SNAPSHOT PRIMARY KEY CLUSTERED (SNAP_DATE, DB_NAME, OBJECT_ID, INDEX_ID) WITH (DATA_COMPRESSION = PAGE)
);
GO
-- The heaviest queries per finished Query Store hour: numbers here, text and tables once in IDX_QUERY_TEXT.
IF OBJECT_ID(N'dbo.IDX_QUERY_SNAPSHOT', N'U') IS NULL
CREATE TABLE dbo.IDX_QUERY_SNAPSHOT (
    DB_NAME          sysname       NOT NULL,
    SNAP_AT          datetime2(0)  NOT NULL,  -- start of the Query Store hour (IST), not the time of the run
    QUERY_ID         bigint        NOT NULL,
    QUERY_HASH       binary(8)     NOT NULL,
    EXEC_COUNT       bigint        NOT NULL,
    AVG_CPU_MS       decimal(18,3) NOT NULL,
    AVG_DURATION_MS  decimal(18,3) NOT NULL,
    AVG_LOGICAL_READS decimal(18,1) NOT NULL,
    CONSTRAINT PK_IDX_QUERY_SNAPSHOT PRIMARY KEY CLUSTERED (DB_NAME, SNAP_AT, QUERY_ID) WITH (DATA_COMPRESSION = PAGE)
);
GO
IF OBJECT_ID(N'dbo.IDX_QUERY_TEXT', N'U') IS NULL
CREATE TABLE dbo.IDX_QUERY_TEXT (
    DB_NAME        sysname        NOT NULL,
    QUERY_ID       bigint         NOT NULL,
    QUERY_HASH     binary(8)      NOT NULL,   -- part of the key: Query Store reuses its ids after it is cleared
    TABLES         nvarchar(4000) NULL,       -- tables in the query's plan
    SQL_TEXT       nvarchar(4000) NULL,       -- first 4,000 characters
    FIRST_SEEN_AT  datetime2(0)   NOT NULL,
    LAST_SEEN_AT   datetime2(0)   NOT NULL,
    CONSTRAINT PK_IDX_QUERY_TEXT PRIMARY KEY CLUSTERED (DB_NAME, QUERY_ID, QUERY_HASH) WITH (DATA_COMPRESSION = PAGE)
);
GO
-- One sample a run: how busy the server was. Phase B learns the quiet hours from it.
IF OBJECT_ID(N'dbo.IDX_ACTIVITY', N'U') IS NULL
CREATE TABLE dbo.IDX_ACTIVITY (
    SAMPLED_AT       datetime2(0)   NOT NULL,
    CPU_PCT          int            NULL,     -- whole machine, average of the last 5 minutes
    ACTIVE_REQUESTS  int            NULL,     -- running requests in the monitored databases
    ARS_JOBS_RUNNING nvarchar(1000) NULL,
    IS_QUIET         bit            NOT NULL,
    WHY              nvarchar(1000) NULL,
    CONSTRAINT PK_IDX_ACTIVITY PRIMARY KEY CLUSTERED (SAMPLED_AT)
);
GO
-- Night maintenance: when each index, and each table's statistics, last had its turn.
-- The longest-waiting goes first, so a night that runs out of time carries on the next night.
IF OBJECT_ID(N'dbo.IDX_MAINT_STATE', N'U') IS NULL
CREATE TABLE dbo.IDX_MAINT_STATE (
    DB_NAME        sysname        NOT NULL,
    KIND           varchar(5)     NOT NULL,   -- INDEX / STATS
    OBJECT_ID      int            NOT NULL,
    INDEX_ID       int            NOT NULL,   -- 0 for STATS (the whole table)
    SCHEMA_NAME    sysname        NOT NULL,
    TABLE_NAME     sysname        NOT NULL,
    INDEX_NAME     sysname        NULL,
    USED_MB        decimal(18,2)  NULL,
    LAST_TRIED_AT  datetime2(0)   NOT NULL,
    LAST_RESULT    varchar(12)    NOT NULL,   -- REBUILT / REORGANIZED / UPDATED / NOT_NEEDED / PAUSED / FAILED
    LAST_SECONDS   int            NULL,
    LAST_ERROR     nvarchar(1000) NULL,
    CONSTRAINT PK_IDX_MAINT_STATE PRIMARY KEY CLUSTERED (DB_NAME, KIND, OBJECT_ID, INDEX_ID)
);
GO
