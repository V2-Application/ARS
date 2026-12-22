/* ============================================================================
   030_procs.sql : the Recorder, the quiet check and the settings of ARS_DBA
   Auto Indexing, Phase A (docs/obsidian/Auto Indexing (Design).md)

   Run by a job              usp_idx_record         hourly: copies SQL Server's counters into the IDX_ tables
   Run by hand or the app    usp_idx_is_quiet       is the server free now? 1 / 0 and the reason
                             usp_idx_set_setting    change one setting, checked first
   Helpers                   usp_idx_src_...        each reads one thing from SQL Server and writes nothing
   The night maintenance is in 035_maintenance_procs.sql.

   All times are IST (SYSDATETIME(); the server's clock is IST). Can be run again at any time.
   Nothing here creates, changes or drops a table or an index of ARS.
   ============================================================================ */
USE [ARS_DBA];
GO
SET ANSI_NULLS ON;
SET QUOTED_IDENTIFIER ON;   -- saved with each procedure: the XML reads need it, and SQL Agent has it off
GO

/* ---------------------------------------------------------------- sources -- */

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_db
    @db sysname
AS
-- When did the counters of this database start? No row = the database is not online.
-- The file counters start again from 0 when the database is closed and opened (READ_ONLY, OFFLINE). Seen on HOPC866:
-- Rep_Data's restarted on 2026-12-14 although SQL Server had been up since July.
SET NOCOUNT ON;
SELECT CAST(i.sqlserver_start_time AS datetime2(3)) AS SQL_STARTED_AT,
       CAST(d.create_date AS datetime2(3))          AS DB_CREATED_AT,
       ISNULL((SELECT SUM(f.num_of_bytes_read + f.num_of_bytes_written)
               FROM sys.dm_io_virtual_file_stats(d.database_id, NULL) f), 0) AS FILE_IO_BYTES
FROM sys.databases d CROSS JOIN sys.dm_os_sys_info i
WHERE d.name = @db AND d.state = 0;
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_usage
    @db sysname
AS
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;
DECLARE @d nvarchar(260) = QUOTENAME(@db), @sql nvarchar(max);
SET @sql = N'
SELECT u.object_id, u.index_id, s.name, o.name, i.name,
       u.user_seeks, u.user_scans, u.user_lookups, u.user_updates,
       (SELECT CAST(MAX(v.t) AS datetime2(0)) FROM (VALUES (u.last_user_seek), (u.last_user_scan), (u.last_user_lookup)) v(t))
FROM sys.dm_db_index_usage_stats u
JOIN ' + @d + N'.sys.objects o ON o.object_id = u.object_id AND o.is_ms_shipped = 0
JOIN ' + @d + N'.sys.schemas s ON s.schema_id = o.schema_id
JOIN ' + @d + N'.sys.indexes i ON i.object_id = u.object_id AND i.index_id = u.index_id
WHERE u.database_id = DB_ID(@db);';
EXEC sys.sp_executesql @sql, N'@db sysname', @db = @db;
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_ops
    @db sysname
AS
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;
DECLARE @d nvarchar(260) = QUOTENAME(@db), @sql nvarchar(max);
SET @sql = N'
SELECT x.object_id, x.index_id, s.name, o.name, i.name,
       SUM(x.leaf_insert_count), SUM(x.leaf_update_count), SUM(x.leaf_delete_count + x.leaf_ghost_count),
       SUM(x.row_lock_wait_count),      SUM(x.row_lock_wait_in_ms),
       SUM(x.page_lock_wait_count),     SUM(x.page_lock_wait_in_ms),
       SUM(x.page_latch_wait_count),    SUM(x.page_latch_wait_in_ms),
       SUM(x.page_io_latch_wait_count), SUM(x.page_io_latch_wait_in_ms)
FROM sys.dm_db_index_operational_stats(DB_ID(@db), NULL, NULL, NULL) x
JOIN ' + @d + N'.sys.objects o ON o.object_id = x.object_id AND o.is_ms_shipped = 0
JOIN ' + @d + N'.sys.schemas s ON s.schema_id = o.schema_id
JOIN ' + @d + N'.sys.indexes i ON i.object_id = x.object_id AND i.index_id = x.index_id
GROUP BY x.object_id, x.index_id, s.name, o.name, i.name;';
EXEC sys.sp_executesql @sql, N'@db sysname', @db = @db;
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_missing
    @db sysname
AS
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;
DECLARE @d nvarchar(260) = QUOTENAME(@db), @sql nvarchar(max);
SET @sql = N'
SELECT HASHBYTES(''SHA2_256'', CONCAT(CAST(@db AS nvarchar(max)), N''|'', s.name, N''|'', o.name, N''|'',
                                      d.equality_columns, N''|'', d.inequality_columns, N''|'', d.included_columns)),
       s.name, o.name, d.equality_columns, d.inequality_columns, d.included_columns,
       SUM(g.user_seeks), SUM(g.user_scans), MAX(g.avg_total_user_cost), MAX(g.avg_user_impact)
FROM sys.dm_db_missing_index_details d
JOIN sys.dm_db_missing_index_groups j ON j.index_handle = d.index_handle
JOIN sys.dm_db_missing_index_group_stats g ON g.group_handle = j.index_group_handle
JOIN ' + @d + N'.sys.objects o ON o.object_id = d.object_id AND o.is_ms_shipped = 0
JOIN ' + @d + N'.sys.schemas s ON s.schema_id = o.schema_id
WHERE d.database_id = DB_ID(@db)
GROUP BY s.name, o.name, d.equality_columns, d.inequality_columns, d.included_columns;';
EXEC sys.sp_executesql @sql, N'@db sysname', @db = @db;
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_size
    @db sysname
AS
-- Rows and size come from sys.dm_db_partition_stats only. Never join sys.allocation_units here: it has 2-3 rows per
-- partition, so the rows would count 2-3 times.
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;
DECLARE @d nvarchar(260) = QUOTENAME(@db), @sql nvarchar(max);
SET @sql = N'
SELECT ps.object_id, ps.index_id, s.name, o.name, i.name, i.type_desc,
       SUM(ps.row_count), CAST(SUM(ps.used_page_count) / 128.0 AS decimal(18,2)), MAX(p.data_compression_desc)
FROM ' + @d + N'.sys.dm_db_partition_stats ps
JOIN ' + @d + N'.sys.objects o    ON o.object_id = ps.object_id AND o.is_ms_shipped = 0
JOIN ' + @d + N'.sys.schemas s    ON s.schema_id = o.schema_id
JOIN ' + @d + N'.sys.indexes i    ON i.object_id = ps.object_id AND i.index_id = ps.index_id
JOIN ' + @d + N'.sys.partitions p ON p.partition_id = ps.partition_id
GROUP BY ps.object_id, ps.index_id, s.name, o.name, i.name, i.type_desc;';
EXEC sys.sp_executesql @sql;
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_queries
    @db sysname,
    @since datetime2(0)      -- IST: only Query Store hours that started after this and are finished
AS
-- The 50 heaviest by CPU and the 50 longest by time, per finished hour. Query Store keeps its hours in UTC, so in IST
-- they run from half past to half past.
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;
DECLARE @d nvarchar(260) = QUOTENAME(@db), @sql nvarchar(max);
SET @sql = N'
WITH iv AS (
    SELECT runtime_stats_interval_id AS id, CAST(SWITCHOFFSET(start_time, ''+05:30'') AS datetime2(0)) AS start_ist
    FROM ' + @d + N'.sys.query_store_runtime_stats_interval
    WHERE start_time > TODATETIMEOFFSET(@since, ''+05:30'')
      AND end_time <= TODATETIMEOFFSET(SYSDATETIME(), ''+05:30'')),
a AS (
    SELECT iv.start_ist, p.query_id, MAX(p.plan_id) AS plan_id, SUM(r.count_executions) AS n,
           SUM(r.avg_cpu_time * r.count_executions) AS cpu_us, SUM(r.avg_duration * r.count_executions) AS dur_us,
           SUM(r.avg_logical_io_reads * r.count_executions) AS reads
    FROM iv
    JOIN ' + @d + N'.sys.query_store_runtime_stats r ON r.runtime_stats_interval_id = iv.id
    JOIN ' + @d + N'.sys.query_store_plan p ON p.plan_id = r.plan_id
    GROUP BY iv.start_ist, p.query_id),
k AS (
    SELECT a.*, ROW_NUMBER() OVER (PARTITION BY start_ist ORDER BY cpu_us DESC) AS by_cpu,
                ROW_NUMBER() OVER (PARTITION BY start_ist ORDER BY dur_us DESC) AS by_dur
    FROM a WHERE n > 0)
SELECT k.start_ist, k.query_id, q.query_hash, k.plan_id, k.n,
       CAST(k.cpu_us / k.n / 1000.0 AS decimal(18,3)), CAST(k.dur_us / k.n / 1000.0 AS decimal(18,3)),
       CAST(k.reads / k.n AS decimal(18,1))
FROM k
JOIN ' + @d + N'.sys.query_store_query q ON q.query_id = k.query_id
WHERE k.by_cpu <= 50 OR k.by_dur <= 50;';
EXEC sys.sp_executesql @sql, N'@since datetime2(0)', @since = @since;
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_query_text
    @db sysname
AS
-- Text and tables of the queries in the caller's #need (QUERY_ID, PLAN_ID).
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;
DECLARE @d nvarchar(260) = QUOTENAME(@db), @sql nvarchar(max);
SET @sql = N'
SELECT n.QUERY_ID, LEFT(t.query_sql_text, 4000), LEFT(x.names, 4000)
FROM #need n
JOIN ' + @d + N'.sys.query_store_query q ON q.query_id = n.QUERY_ID
JOIN ' + @d + N'.sys.query_store_query_text t ON t.query_text_id = q.query_text_id
OUTER APPLY (SELECT CASE WHEN DATALENGTH(r.query_plan) < 4000000 THEN TRY_CONVERT(xml, r.query_plan) END AS px
             FROM ' + @d + N'.sys.query_store_plan r WHERE r.plan_id = n.PLAN_ID) p
OUTER APPLY (SELECT STRING_AGG(CAST(y.name AS nvarchar(max)), N'', '') WITHIN GROUP (ORDER BY y.name) AS names
             FROM (SELECT DISTINCT PARSENAME(o.v.value(''@Table'', ''nvarchar(300)''), 1) AS name
                   FROM p.px.nodes(''declare namespace s="http://schemas.microsoft.com/sqlserver/2004/07/showplan"; //s:Object[@Table]'') o(v)) y
             WHERE y.name NOT LIKE N''#%'' AND y.name NOT LIKE N''@%'') x;';
EXEC sys.sp_executesql @sql;
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_load
    @dbs nvarchar(400),          -- count running requests in these databases
    @cpu_pct int OUTPUT,         -- whole machine, average of the last 5 minutes
    @active int OUTPUT,
    @heavy nvarchar(400) OUTPUT  -- a backup, restore, CHECKDB or shrink that is running
AS
SET NOCOUNT ON;
SELECT @cpu_pct = AVG(100 - z.idle)
FROM (SELECT TOP (5) y.r.value('(./Record/SchedulerMonitorEvent/SystemHealth/SystemIdle)[1]', 'int') AS idle
      FROM (SELECT b.[timestamp] AS ts, CONVERT(xml, b.record) AS r
            FROM sys.dm_os_ring_buffers b
            WHERE b.ring_buffer_type = N'RING_BUFFER_SCHEDULER_MONITOR' AND b.record LIKE N'%<SystemHealth>%') y
      ORDER BY y.ts DESC) z;
SELECT @active = COUNT(CASE WHEN d.id IS NOT NULL AND r.command <> N'WAITFOR' AND r.status IN (N'running', N'runnable', N'suspended') THEN 1 END),
       @heavy = MAX(CASE WHEN r.command LIKE N'BACKUP%' OR r.command LIKE N'RESTORE%' OR r.command LIKE N'DBCC%' THEN r.command END)
FROM sys.dm_exec_requests r
JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id
LEFT JOIN (SELECT DISTINCT DB_ID(LTRIM(RTRIM(value))) AS id FROM STRING_SPLIT(@dbs, N',')) d ON d.id = r.database_id
WHERE s.is_user_process = 1 AND r.session_id <> @@SPID;
GO

/* ------------------------------------------------------------- is it quiet -- */

CREATE OR ALTER PROCEDURE dbo.usp_idx_is_quiet
    @check_window bit = 1,                 -- 1 = the time must also be inside APPLY_DAYS + APPLY_WINDOWS
    @check_cpu    bit = 1,                 -- 0 = leave CPU out (used between two builds of our own)
    @show         bit = 1,                 -- 1 = also return the answer as a row
    @now          datetime2(0)  = NULL,    -- "would it be quiet at ...?"; NULL = now
    @is_quiet     bit           = NULL OUTPUT,
    @reason       nvarchar(1000) = NULL OUTPUT,
    @jobs         nvarchar(1000) = NULL OUTPUT,
    @cpu_pct      int           = NULL OUTPUT,
    @active       int           = NULL OUTPUT
AS
/* Is the server free for index work? All must be true:
     1. the time is inside the window (only when @check_window = 1);
     2. no ARS job is running;
     3. CPU and the number of running requests are low, and no backup, restore or CHECKDB is running.
   A job row that a crash left on "running" must not block for ever, so every job has an age limit (STALE_... settings).
   On 2026-12-15 ARS_ASYNC_JOBS still had a "running" row from August.
   When a check itself fails, the answer is "not quiet" with the error: better a missed night than a build during a run. */
SET NOCOUNT ON;
SET LOCK_TIMEOUT 5000;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;

DECLARE @data_db sysname, @app_db sysname, @dbs nvarchar(400), @max_cpu int, @max_req int, @days nvarchar(400), @windows nvarchar(400),
        @h_listing int, @h_queue int, @h_async int, @h_report int, @h_hist int, @h_msa int, @m_gd int, @m_grid int, @m_pre int;
SELECT @data_db   = MAX(CASE WHEN SETTING_KEY = 'ARS_DATA_DB'         THEN SETTING_VALUE END),
       @app_db    = MAX(CASE WHEN SETTING_KEY = 'ARS_APP_DB'          THEN SETTING_VALUE END),
       @dbs       = MAX(CASE WHEN SETTING_KEY = 'MONITORED_DBS'       THEN SETTING_VALUE END),
       @days      = MAX(CASE WHEN SETTING_KEY = 'APPLY_DAYS'          THEN SETTING_VALUE END),
       @windows   = MAX(CASE WHEN SETTING_KEY = 'APPLY_WINDOWS'       THEN SETTING_VALUE END),
       @max_cpu   = MAX(CASE WHEN SETTING_KEY = 'MAX_CPU_PCT'         THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @max_req   = MAX(CASE WHEN SETTING_KEY = 'MAX_ACTIVE_REQUESTS' THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @h_listing = MAX(CASE WHEN SETTING_KEY = 'STALE_LISTING_HOURS' THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @h_queue   = MAX(CASE WHEN SETTING_KEY = 'STALE_QUEUE_HOURS'   THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @h_async   = MAX(CASE WHEN SETTING_KEY = 'STALE_ASYNC_HOURS'   THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @h_report  = MAX(CASE WHEN SETTING_KEY = 'STALE_REPORT_HOURS'  THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @h_hist    = MAX(CASE WHEN SETTING_KEY = 'STALE_HIST_HOURS'    THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @h_msa     = MAX(CASE WHEN SETTING_KEY = 'STALE_MSA_HOURS'     THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @m_gd      = MAX(CASE WHEN SETTING_KEY = 'STALE_GD_MINUTES'    THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @m_grid    = MAX(CASE WHEN SETTING_KEY = 'STALE_GRID_MINUTES'  THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @m_pre     = MAX(CASE WHEN SETTING_KEY = 'STALE_PREBUILD_MINUTES' THEN TRY_CONVERT(int, SETTING_VALUE) END)
FROM dbo.IDX_SETTINGS;
SELECT @data_db = ISNULL(@data_db, N'Rep_Data'), @app_db = ISNULL(@app_db, N'Claude'), @dbs = ISNULL(@dbs, N'Rep_Data,Claude'),
       @max_cpu = ISNULL(@max_cpu, 40), @max_req = ISNULL(@max_req, 5), @h_listing = ISNULL(@h_listing, 24), @h_queue = ISNULL(@h_queue, 24),
       @h_async = ISNULL(@h_async, 6), @h_report = ISNULL(@h_report, 6), @h_hist = ISNULL(@h_hist, 6), @h_msa = ISNULL(@h_msa, 12),
       @m_gd = ISNULL(@m_gd, 15), @m_grid = ISNULL(@m_grid, 30), @m_pre = ISNULL(@m_pre, 10), @now = ISNULL(@now, SYSDATETIME()), @reason = NULL, @jobs = NULL, @cpu_pct = NULL, @active = NULL;

-- 1. The window
IF @check_window = 1
BEGIN
    DECLARE @day char(3) = SUBSTRING('MONTUEWEDTHUFRISATSUN', (DATEDIFF(DAY, '19000101', @now) % 7) * 3 + 1, 3),   -- 1900-01-01 was a Monday
            @hm char(5) = CONVERT(char(5), @now, 108);
    IF NOT EXISTS (SELECT 1 FROM STRING_SPLIT(ISNULL(@days, N''), N',') WHERE LTRIM(RTRIM(value)) = @day)
       OR NOT EXISTS (SELECT 1 FROM STRING_SPLIT(ISNULL(@windows, N''), N',')
                      WHERE @hm >= LEFT(LTRIM(value), 5) AND @hm < SUBSTRING(LTRIM(value), 7, 5))
        SET @reason = CONCAT(@day, N' ', @hm, N' is outside the window (', @days, N' ', @windows, N')');
END

-- 2. ARS jobs. Get Data (GD_RUN) and the MSA jobs still store UTC; everything else here is IST
--    (docs/obsidian/Time Standard (IST).md). When Get Data is switched to IST, ARS_TIME_IST_SWITCH gets a row.
DECLARE @gd_shift int = 330, @sql nvarchar(max), @n int, @since datetime2(0), @full nvarchar(600);
BEGIN TRY
    SET @full = QUOTENAME(@data_db) + N'.dbo.ARS_TIME_IST_SWITCH';
    IF OBJECT_ID(@full, N'U') IS NOT NULL
    BEGIN
        SET @sql = N'IF EXISTS (SELECT 1 FROM ' + @full + N' WHERE PART = N''STEP1'' AND UNDONE_AT IS NULL) SET @shift = 0;';
        EXEC sys.sp_executesql @sql, N'@shift int OUTPUT', @shift = @gd_shift OUTPUT;
    END
END TRY
BEGIN CATCH
    SET @reason = CONCAT(@reason + N'; ', N'could not read ARS_TIME_IST_SWITCH: ', LEFT(ERROR_MESSAGE(), 150));
END CATCH;

DECLARE @sig TABLE (ID int PRIMARY KEY, LABEL nvarchar(60), DB sysname, TBL sysname, AT_COL nvarchar(200), RUNNING nvarchar(200), MAX_MIN int, HOW_MANY nvarchar(60) DEFAULT (N'COUNT(*)'));
INSERT @sig (ID, LABEL, DB, TBL, AT_COL, RUNNING, MAX_MIN) VALUES
    (1, N'Listing run',      @data_db, N'ARS_LISTING_SESSIONS',   N'STARTED_AT',                     N'STATUS = ''RUNNING''',                             @h_listing * 60),
    (2, N'Get Data load',    @data_db, N'GD_RUN',
        N'DATEADD(MINUTE, ' + CAST(@gd_shift AS nvarchar(10)) + N', ISNULL(HEARTBEAT_AT, STARTED_AT))', N'STATUS = ''running''',                          @m_gd),
    (3, N'Allocation queue', @data_db, N'ARS_ALLOC_MAJCAT_QUEUE', N'ISNULL(PICKED_AT, CREATED_AT)',  N'STATUS IN (''PENDING'', ''IN_PROGRESS'')',         @h_queue * 60),
    (4, N'Background job',   @data_db, N'ARS_ASYNC_JOBS',         N'ISNULL(updated_at, created_at)', N'status IN (''pending'', ''queued'', ''running'')', @h_async * 60),
    (5, N'Report run',       @data_db, N'ARS_REPORT_RUNS',        N'STARTED_AT',                     N'STATUS = ''running''',                             @h_report * 60),
    (6, N'History mover',    @data_db, N'ARS_HIST_RUN_LOG',       N'STARTED_AT',                     N'STATUS = ''RUNNING'' AND ENDED_AT IS NULL',        @h_hist * 60),
    -- UTC times: the limit of 12 hours works as 6.5 hours until this part is switched to IST
    (7, N'MSA calculation',  @app_db,  N'msa_storage_jobs',       N'ISNULL(started_at, created_at)', N'status IN (''pending'', ''queued'', ''running'')', @h_msa * 60),
    -- A backend that starts writes Interrupted over every Running grid although the build goes on, so a fresh Interrupted counts too
    (8, N'Grid Builder',     @data_db, N'ARS_GRID_BUILDER',       N'updated_at',                     N'last_run_status IN (''Running'', ''Interrupted'')', @m_grid),
    (9, N'MSA vs Alloc build', @data_db, N'ARS_RPT_MSA_ALLOC_BUILD', N'STARTED_AT',                  N'STATUS = ''RUNNING''',                             @h_report * 60);
-- After a build the app works out the rest for up to 14 hours (Business Rule RPT_REVIEW_PREBUILD). Its state is only in the app's
-- memory, but every finished MAJ_CAT leaves a row here: the longest gap in 10 runs (5 to 15 December 2026) was under 4 minutes.
INSERT @sig (ID, LABEL, DB, TBL, AT_COL, RUNNING, MAX_MIN, HOW_MANY) VALUES
    (10, N'MSA vs Alloc pre-build', @data_db, N'ARS_RPT_MSA_ALLOC_FIT', N'BUILT_AT', N'1 = 1', @m_pre, N'COUNT(DISTINCT BATCH_ID)');

DECLARE @i int = 1, @label nvarchar(60), @at nvarchar(200), @run nvarchar(200), @min int, @many nvarchar(60);
WHILE @i <= 10
BEGIN
    SELECT @label = LABEL, @full = QUOTENAME(DB) + N'.dbo.' + QUOTENAME(TBL), @at = AT_COL, @run = RUNNING, @min = MAX_MIN, @many = HOW_MANY FROM @sig WHERE ID = @i;
    BEGIN TRY
        IF OBJECT_ID(@full, N'U') IS NOT NULL      -- a table this server does not have is simply not checked
        BEGIN
            SELECT @n = 0, @since = NULL,
                   @sql = N'SELECT @n = ' + @many + N', @since = MAX(' + @at + N') FROM ' + @full + N' WITH (NOLOCK) WHERE ' + @run
                        + N' AND ' + @at + N' > DATEADD(MINUTE, -@min, @now);';
            EXEC sys.sp_executesql @sql, N'@min int, @now datetime2(0), @n int OUTPUT, @since datetime2(0) OUTPUT',
                 @min = @min, @now = @now, @n = @n OUTPUT, @since = @since OUTPUT;
            IF @n > 0 SET @jobs = CONCAT(@jobs + N', ', @label, N' (', @n, N')');
        END
    END TRY
    BEGIN CATCH
        SET @reason = CONCAT(@reason + N'; ', N'could not check ', @label, N': ', LEFT(ERROR_MESSAGE(), 150));
    END CATCH;
    SET @i += 1;
END
IF @jobs IS NOT NULL SET @reason = CONCAT(@reason + N'; ', N'ARS is running: ', @jobs);

-- 3. Load
DECLARE @heavy nvarchar(400);
BEGIN TRY
    EXEC dbo.usp_idx_src_load @dbs = @dbs, @cpu_pct = @cpu_pct OUTPUT, @active = @active OUTPUT, @heavy = @heavy OUTPUT;
    IF @check_cpu = 1 AND ISNULL(@cpu_pct, 0) >= @max_cpu
        SET @reason = CONCAT(@reason + N'; ', N'CPU is ', @cpu_pct, N' % (limit ', @max_cpu, N' %)');
    IF ISNULL(@active, 0) >= @max_req
        SET @reason = CONCAT(@reason + N'; ', @active, N' requests are running (limit ', @max_req, N')');
    IF @heavy IS NOT NULL
        SET @reason = CONCAT(@reason + N'; ', @heavy, N' is running');
END TRY
BEGIN CATCH
    SET @reason = CONCAT(@reason + N'; ', N'could not read the server load: ', LEFT(ERROR_MESSAGE(), 150));
END CATCH;

SET @is_quiet = CASE WHEN @reason IS NULL THEN 1 ELSE 0 END;
IF @show = 1
    SELECT @is_quiet AS IS_QUIET, ISNULL(@reason, N'Quiet') AS REASON, @cpu_pct AS CPU_PCT, @active AS ACTIVE_REQUESTS,
           @jobs AS ARS_JOBS_RUNNING, @now AS CHECKED_AT;
GO

/* ---------------------------------------------------------------- settings -- */

CREATE OR ALTER PROCEDURE dbo.usp_idx_set_setting
    @key varchar(50), @value nvarchar(400), @user nvarchar(128)
AS
-- Changes one setting after checking the value. An unknown key or a wrong value is refused and nothing changes.
SET NOCOUNT ON;
DECLARE @kind varchar(10), @allowed nvarchar(200), @msg nvarchar(600), @v nvarchar(400) = LTRIM(RTRIM(@value));
SELECT @kind = VALUE_KIND, @allowed = ALLOWED FROM dbo.IDX_SETTINGS WHERE SETTING_KEY = @key;
IF @kind IS NULL
    SET @msg = CONCAT(N'Unknown setting: ', @key);
ELSE IF NULLIF(LTRIM(RTRIM(@user)), N'') IS NULL
    SET @msg = N'Say who changes the setting (@user).';
ELSE IF NULLIF(@v, N'') IS NULL
    SET @msg = CONCAT(@key, N' needs a value.');
ELSE IF @kind = 'INT' AND (TRY_CONVERT(int, @v) IS NULL
        OR TRY_CONVERT(int, @v) NOT BETWEEN CAST(LEFT(@allowed, CHARINDEX(N'-', @allowed) - 1) AS int)
                                        AND CAST(SUBSTRING(@allowed, CHARINDEX(N'-', @allowed) + 1, 20) AS int))
    SET @msg = CONCAT(@key, N' must be a whole number from ', REPLACE(@allowed, N'-', N' to '), N'.');
ELSE IF @key IN ('MAINT_REORG_PCT', 'MAINT_REBUILD_PCT')       -- IndexOptimize refuses to work otherwise
        AND (SELECT MAX(CASE WHEN SETTING_KEY = 'MAINT_REORG_PCT'   THEN CAST(CASE WHEN @key = SETTING_KEY THEN @v ELSE SETTING_VALUE END AS int) END)
                  - MAX(CASE WHEN SETTING_KEY = 'MAINT_REBUILD_PCT' THEN CAST(CASE WHEN @key = SETTING_KEY THEN @v ELSE SETTING_VALUE END AS int) END)
             FROM dbo.IDX_SETTINGS WHERE SETTING_KEY IN ('MAINT_REORG_PCT', 'MAINT_REBUILD_PCT')) >= 0
    SET @msg = N'MAINT_REORG_PCT must be lower than MAINT_REBUILD_PCT.';
ELSE IF @kind = 'TIME' AND (@v NOT LIKE N'[0-2][0-9]:[0-5][0-9]' OR TRY_CONVERT(time, @v) IS NULL)
    SET @msg = CONCAT(@key, N' must be a time like 05:30.');
ELSE IF @kind = 'WINDOWS' AND EXISTS (
        SELECT 1 FROM STRING_SPLIT(@v, N',') s CROSS APPLY (SELECT LTRIM(RTRIM(s.value)) AS w) x
        WHERE x.w NOT LIKE N'[0-2][0-9]:[0-5][0-9]-[0-2][0-9]:[0-5][0-9]'
           OR TRY_CONVERT(time, LEFT(x.w, 5)) IS NULL OR TRY_CONVERT(time, RIGHT(x.w, 5)) IS NULL OR LEFT(x.w, 5) >= RIGHT(x.w, 5))
    SET @msg = CONCAT(@key, N' must be like 04:00-05:30 (several with a comma), each starting before it ends.');
ELSE IF @kind = 'DAYS' AND EXISTS (SELECT 1 FROM STRING_SPLIT(@v, N',') WHERE LTRIM(RTRIM(value)) NOT IN (N'MON', N'TUE', N'WED', N'THU', N'FRI', N'SAT', N'SUN'))
    SET @msg = CONCAT(@key, N' must be days like MON,TUE,SUN.');
ELSE IF @kind = 'CHOICE' AND NOT EXISTS (SELECT 1 FROM STRING_SPLIT(@allowed, N',') WHERE value = @v)
    SET @msg = CONCAT(@key, N' must be one of: ', REPLACE(@allowed, N',', N', '), N'.');
ELSE IF @kind = 'DBS' AND EXISTS (SELECT 1 FROM STRING_SPLIT(@v, N',') WHERE DB_ID(LTRIM(RTRIM(value))) IS NULL)
    SET @msg = CONCAT(@key, N': no such database on this server in "', @v, N'".');
IF @msg IS NOT NULL THROW 50010, @msg, 1;

IF @kind IN ('DAYS', 'CHOICE') SET @v = UPPER(@v);
IF @kind IN ('DAYS', 'WINDOWS', 'DBS') SET @v = REPLACE(@v, N' ', N'');
UPDATE dbo.IDX_SETTINGS SET SETTING_VALUE = @v, UPDATED_BY = LTRIM(RTRIM(@user)), UPDATED_AT = SYSDATETIME() WHERE SETTING_KEY = @key;
SELECT SETTING_KEY, SETTING_VALUE, UPDATED_BY, UPDATED_AT FROM dbo.IDX_SETTINGS WHERE SETTING_KEY = @key;
GO

/* ---------------------------------------------------------------- recorder -- */

CREATE OR ALTER PROCEDURE dbo.usp_idx_record
    @dbs nvarchar(400) = NULL    -- NULL = the MONITORED_DBS setting
AS
/* One run: for each database the counters (all or nothing, in one transaction), the sizes once a day, and the heaviest
   queries of the finished Query Store hours; then one activity sample, and the clean-up of rows older than KEEP_DAYS.
   If a part fails, the others still run and the job shows as failed with the reason. The next run covers the gap,
   because differences are always taken against the last run that worked.
   What cannot be known: counts between the last run and a reset, at most one hour. */
SET NOCOUNT ON;
SET XACT_ABORT ON;
SET LOCK_TIMEOUT 15000;      -- wait at most 15 s behind a table change in the app
DECLARE @lock int, @run_id bigint, @err nvarchar(2000), @detail nvarchar(2000), @keep int;
EXEC @lock = sys.sp_getapplock @Resource = N'ARS_DBA_RECORD', @LockMode = 'Exclusive', @LockOwner = 'Session', @LockTimeout = 0;
IF @lock < 0 BEGIN PRINT 'The Recorder is already running.'; RETURN; END
-- We hold the lock, so a run still marked RUNNING was cut off.
UPDATE dbo.IDX_RUN SET STATUS = 'FAILED', ENDED_AT = SYSDATETIME(), ERROR_TEXT = N'The run was cut off.' WHERE KIND = 'RECORD' AND STATUS = 'RUNNING';
INSERT dbo.IDX_RUN (KIND, STATUS) VALUES ('RECORD', 'RUNNING');
SET @run_id = SCOPE_IDENTITY();

IF @dbs IS NULL SELECT @dbs = SETTING_VALUE FROM dbo.IDX_SETTINGS WHERE SETTING_KEY = 'MONITORED_DBS';
SET @dbs = ISNULL(@dbs, N'Rep_Data,Claude');
SET @keep = ISNULL((SELECT TRY_CONVERT(int, SETTING_VALUE) FROM dbo.IDX_SETTINGS WHERE SETTING_KEY = 'KEEP_DAYS'), 90);

-- One time for the whole run, always later than the run before.
DECLARE @snap datetime2(0) = SYSDATETIME(), @last datetime2(0);
SELECT @last = MAX(x.t) FROM (SELECT MAX(SNAP_AT) AS t FROM dbo.IDX_DB_STATE UNION ALL SELECT MAX(SAMPLED_AT) FROM dbo.IDX_ACTIVITY) x;
IF @last >= @snap SET @snap = DATEADD(SECOND, 1, @last);

CREATE TABLE #db (SQL_STARTED_AT datetime2(3), DB_CREATED_AT datetime2(3), FILE_IO_BYTES bigint);
CREATE TABLE #usage (OBJECT_ID int, INDEX_ID int, SCHEMA_NAME sysname COLLATE DATABASE_DEFAULT, TABLE_NAME sysname COLLATE DATABASE_DEFAULT,
                     INDEX_NAME sysname COLLATE DATABASE_DEFAULT NULL, SEEKS bigint, SCANS bigint, LOOKUPS bigint, UPDATES bigint, LAST_READ_AT datetime2(0));
CREATE TABLE #ops (OBJECT_ID int, INDEX_ID int, SCHEMA_NAME sysname COLLATE DATABASE_DEFAULT, TABLE_NAME sysname COLLATE DATABASE_DEFAULT,
                   INDEX_NAME sysname COLLATE DATABASE_DEFAULT NULL, INSERTS bigint, UPDATES bigint, DELETES bigint, RL_N bigint, RL_MS bigint,
                   PL_N bigint, PL_MS bigint, LA_N bigint, LA_MS bigint, IO_N bigint, IO_MS bigint);
CREATE TABLE #missing (HINT_HASH binary(32), SCHEMA_NAME sysname COLLATE DATABASE_DEFAULT, TABLE_NAME sysname COLLATE DATABASE_DEFAULT,
                       EQ nvarchar(max) COLLATE DATABASE_DEFAULT, INEQ nvarchar(max) COLLATE DATABASE_DEFAULT, INCL nvarchar(max) COLLATE DATABASE_DEFAULT,
                       SEEKS bigint, SCANS bigint, AVG_COST float, AVG_IMPACT float);
CREATE TABLE #size (OBJECT_ID int, INDEX_ID int, SCHEMA_NAME sysname COLLATE DATABASE_DEFAULT, TABLE_NAME sysname COLLATE DATABASE_DEFAULT,
                    INDEX_NAME sysname COLLATE DATABASE_DEFAULT NULL, KIND nvarchar(60) COLLATE DATABASE_DEFAULT, ROW_COUNT bigint, USED_MB decimal(18,2),
                    COMPRESSION nvarchar(60) COLLATE DATABASE_DEFAULT);
CREATE TABLE #q (SNAP_AT datetime2(0), QUERY_ID bigint, QUERY_HASH binary(8), PLAN_ID bigint, EXEC_COUNT bigint,
                 AVG_CPU_MS decimal(18,3), AVG_DURATION_MS decimal(18,3), AVG_LOGICAL_READS decimal(18,1));
CREATE TABLE #need (QUERY_ID bigint PRIMARY KEY, PLAN_ID bigint);
CREATE TABLE #text (QUERY_ID bigint, SQL_TEXT nvarchar(4000) COLLATE DATABASE_DEFAULT, TABLES nvarchar(4000) COLLATE DATABASE_DEFAULT);

DECLARE @list TABLE (ID int IDENTITY(1,1), DB sysname);
INSERT @list (DB) SELECT DISTINCT LTRIM(RTRIM(value)) FROM STRING_SPLIT(@dbs, N',') WHERE LTRIM(RTRIM(value)) <> N'';
DECLARE @i int = 1, @db sysname, @started datetime2(3), @created datetime2(3), @io bigint, @prev datetime2(0),
        @p_started datetime2(3), @p_created datetime2(3), @p_io bigint, @why nvarchar(100), @reset bit, @from datetime2(0),
        @n_usage int, @n_missing int, @n_ops int, @since datetime2(0);
WHILE @i <= (SELECT MAX(ID) FROM @list)
BEGIN
    SELECT @db = DB, @started = NULL FROM @list WHERE ID = @i;
    SET @i += 1;

    -- Counters -------------------------------------------------------------------
    BEGIN TRY
        DELETE #db; DELETE #usage; DELETE #ops; DELETE #missing;
        INSERT #db EXEC dbo.usp_idx_src_db @db = @db;
        SELECT @started = SQL_STARTED_AT, @created = DB_CREATED_AT, @io = FILE_IO_BYTES FROM #db;
        IF @started IS NULL
        BEGIN
            SET @err = CONCAT(@err + N'; ', @db, N' is not online');
            CONTINUE;
        END
        INSERT #usage   EXEC dbo.usp_idx_src_usage   @db = @db;
        INSERT #ops     EXEC dbo.usp_idx_src_ops     @db = @db;
        INSERT #missing EXEC dbo.usp_idx_src_missing @db = @db;

        -- Did the counters start again since the run before?
        SELECT @prev = NULL, @p_started = NULL, @p_created = NULL, @p_io = NULL;
        SELECT TOP (1) @prev = SNAP_AT, @p_started = SQL_STARTED_AT, @p_created = DB_CREATED_AT, @p_io = FILE_IO_BYTES
        FROM dbo.IDX_DB_STATE WHERE DB_NAME = @db ORDER BY SNAP_AT DESC;
        SET @why = CASE WHEN @prev IS NULL           THEN N'First run'
                        WHEN @p_started <> @started  THEN N'SQL Server restarted'
                        WHEN @p_created <> @created  THEN N'Database restored or attached'
                        WHEN @io < @p_io             THEN N'Database was closed and opened' END;
        SET @reset = CASE WHEN @why IS NULL THEN 0 ELSE 1 END;
        -- From when do this run's numbers count? Normally from the run before; after a restart, from the restart.
        SET @from = CASE WHEN @prev IS NULL OR @p_started <> @started THEN CASE WHEN @created > @started THEN @created ELSE @started END
                         WHEN @p_created <> @created AND @created > @prev THEN @created
                         ELSE @prev END;

        BEGIN TRANSACTION;
        INSERT dbo.IDX_DB_STATE (DB_NAME, SNAP_AT, SQL_STARTED_AT, DB_CREATED_AT, FILE_IO_BYTES, IS_RESET, RESET_WHY, COUNTED_FROM)
        VALUES (@db, @snap, @started, @created, @io, @reset, @why, @from);

        -- Difference = now minus before. k = 1: take the old number off. k = 0: this counter started again (the whole
        -- database, or only this index: dropped and made again, or another index under the same number), so the number
        -- itself is what was added since then.
        INSERT dbo.IDX_USAGE_SNAPSHOT (SNAP_AT, DB_NAME, OBJECT_ID, INDEX_ID, SCHEMA_NAME, TABLE_NAME, INDEX_NAME, CUM_SEEKS, CUM_SCANS, CUM_LOOKUPS,
                                       CUM_UPDATES, SEEKS, SCANS, LOOKUPS, UPDATES, LAST_READ_AT, IS_RESET)
        SELECT @snap, @db, n.OBJECT_ID, n.INDEX_ID, n.SCHEMA_NAME, n.TABLE_NAME, n.INDEX_NAME, n.SEEKS, n.SCANS, n.LOOKUPS, n.UPDATES,
               n.SEEKS - z.k * ISNULL(p.CUM_SEEKS, 0), n.SCANS - z.k * ISNULL(p.CUM_SCANS, 0),
               n.LOOKUPS - z.k * ISNULL(p.CUM_LOOKUPS, 0), n.UPDATES - z.k * ISNULL(p.CUM_UPDATES, 0), n.LAST_READ_AT, 1 - z.k
        FROM #usage n
        LEFT JOIN dbo.IDX_USAGE_SNAPSHOT p ON p.SNAP_AT = @prev AND p.DB_NAME = @db AND p.OBJECT_ID = n.OBJECT_ID AND p.INDEX_ID = n.INDEX_ID
        CROSS APPLY (SELECT CASE WHEN @reset = 1 OR n.SEEKS < p.CUM_SEEKS OR n.SCANS < p.CUM_SCANS OR n.LOOKUPS < p.CUM_LOOKUPS OR n.UPDATES < p.CUM_UPDATES
                                   OR (p.SNAP_AT IS NOT NULL AND ISNULL(p.INDEX_NAME, N'') <> ISNULL(n.INDEX_NAME, N'')) THEN 0 ELSE 1 END AS k) z;
        SET @n_usage = @@ROWCOUNT;

        INSERT dbo.IDX_OPS_SNAPSHOT (SNAP_AT, DB_NAME, OBJECT_ID, INDEX_ID, SCHEMA_NAME, TABLE_NAME, INDEX_NAME,
               CUM_INSERTS, CUM_UPDATES, CUM_DELETES, CUM_ROW_LOCK_WAITS, CUM_ROW_LOCK_MS, CUM_PAGE_LOCK_WAITS, CUM_PAGE_LOCK_MS,
               CUM_LATCH_WAITS, CUM_LATCH_MS, CUM_IO_LATCH_WAITS, CUM_IO_LATCH_MS,
               INSERTS, UPDATES, DELETES, ROW_LOCK_WAITS, ROW_LOCK_MS, PAGE_LOCK_WAITS, PAGE_LOCK_MS, LATCH_WAITS, LATCH_MS, IO_LATCH_WAITS, IO_LATCH_MS, IS_RESET)
        SELECT @snap, @db, n.OBJECT_ID, n.INDEX_ID, n.SCHEMA_NAME, n.TABLE_NAME, n.INDEX_NAME,
               n.INSERTS, n.UPDATES, n.DELETES, n.RL_N, n.RL_MS, n.PL_N, n.PL_MS, n.LA_N, n.LA_MS, n.IO_N, n.IO_MS,
               n.INSERTS - z.k * ISNULL(p.CUM_INSERTS, 0), n.UPDATES - z.k * ISNULL(p.CUM_UPDATES, 0), n.DELETES - z.k * ISNULL(p.CUM_DELETES, 0),
               n.RL_N - z.k * ISNULL(p.CUM_ROW_LOCK_WAITS, 0),  n.RL_MS - z.k * ISNULL(p.CUM_ROW_LOCK_MS, 0),
               n.PL_N - z.k * ISNULL(p.CUM_PAGE_LOCK_WAITS, 0), n.PL_MS - z.k * ISNULL(p.CUM_PAGE_LOCK_MS, 0),
               n.LA_N - z.k * ISNULL(p.CUM_LATCH_WAITS, 0),     n.LA_MS - z.k * ISNULL(p.CUM_LATCH_MS, 0),
               n.IO_N - z.k * ISNULL(p.CUM_IO_LATCH_WAITS, 0),  n.IO_MS - z.k * ISNULL(p.CUM_IO_LATCH_MS, 0),
               1 - z.k
        FROM #ops n
        LEFT JOIN dbo.IDX_OPS_SNAPSHOT p ON p.SNAP_AT = @prev AND p.DB_NAME = @db AND p.OBJECT_ID = n.OBJECT_ID AND p.INDEX_ID = n.INDEX_ID
        CROSS APPLY (SELECT CASE WHEN @reset = 1 OR n.INSERTS < p.CUM_INSERTS OR n.UPDATES < p.CUM_UPDATES OR n.DELETES < p.CUM_DELETES
                                   OR n.RL_N < p.CUM_ROW_LOCK_WAITS OR n.RL_MS < p.CUM_ROW_LOCK_MS OR n.PL_N < p.CUM_PAGE_LOCK_WAITS OR n.PL_MS < p.CUM_PAGE_LOCK_MS
                                   OR n.LA_N < p.CUM_LATCH_WAITS OR n.LA_MS < p.CUM_LATCH_MS OR n.IO_N < p.CUM_IO_LATCH_WAITS OR n.IO_MS < p.CUM_IO_LATCH_MS
                                   OR (p.SNAP_AT IS NOT NULL AND ISNULL(p.INDEX_NAME, N'') <> ISNULL(n.INDEX_NAME, N'')) THEN 0 ELSE 1 END AS k) z;
        SET @n_ops = @@ROWCOUNT;

        UPDATE h SET LAST_SEEN_AT = @snap FROM dbo.IDX_MISSING_HINT h JOIN #missing n ON n.HINT_HASH = h.HINT_HASH;
        INSERT dbo.IDX_MISSING_HINT (HINT_HASH, DB_NAME, SCHEMA_NAME, TABLE_NAME, EQUALITY_COLS, INEQUALITY_COLS, INCLUDED_COLS, FIRST_SEEN_AT, LAST_SEEN_AT)
        SELECT n.HINT_HASH, @db, n.SCHEMA_NAME, n.TABLE_NAME, n.EQ, n.INEQ, n.INCL, @snap, @snap
        FROM #missing n WHERE NOT EXISTS (SELECT 1 FROM dbo.IDX_MISSING_HINT h WHERE h.HINT_HASH = n.HINT_HASH);
        INSERT dbo.IDX_MISSING_SNAPSHOT (SNAP_AT, DB_NAME, HINT_HASH, CUM_SEEKS, CUM_SCANS, SEEKS, SCANS, AVG_COST, AVG_IMPACT, IS_RESET)
        SELECT @snap, @db, n.HINT_HASH, n.SEEKS, n.SCANS, n.SEEKS - z.k * ISNULL(p.CUM_SEEKS, 0), n.SCANS - z.k * ISNULL(p.CUM_SCANS, 0), n.AVG_COST, n.AVG_IMPACT, 1 - z.k
        FROM #missing n
        LEFT JOIN dbo.IDX_MISSING_SNAPSHOT p ON p.SNAP_AT = @prev AND p.DB_NAME = @db AND p.HINT_HASH = n.HINT_HASH
        CROSS APPLY (SELECT CASE WHEN @reset = 1 OR n.SEEKS < p.CUM_SEEKS OR n.SCANS < p.CUM_SCANS THEN 0 ELSE 1 END AS k) z;
        SET @n_missing = @@ROWCOUNT;
        COMMIT TRANSACTION;
        SET @detail = CONCAT(@detail + N'; ', @db, N': ', @n_usage, N' used indexes, ', @n_ops, N' with row work, ', @n_missing, N' hints', N' (' + @why + N')');
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        SET @err = CONCAT(@err + N'; ', @db, N' counters: ', LEFT(ERROR_MESSAGE(), 300));
    END CATCH;

    -- Sizes, once a day ------------------------------------------------------------
    BEGIN TRY
        IF NOT EXISTS (SELECT 1 FROM dbo.IDX_SIZE_SNAPSHOT WHERE SNAP_DATE = CAST(@snap AS date) AND DB_NAME = @db)
        BEGIN
            DELETE #size;
            INSERT #size EXEC dbo.usp_idx_src_size @db = @db;
            INSERT dbo.IDX_SIZE_SNAPSHOT (SNAP_DATE, DB_NAME, OBJECT_ID, INDEX_ID, SCHEMA_NAME, TABLE_NAME, INDEX_NAME, KIND, ROW_COUNT, USED_MB, COMPRESSION)
            SELECT CAST(@snap AS date), @db, OBJECT_ID, INDEX_ID, SCHEMA_NAME, TABLE_NAME, INDEX_NAME, KIND, ROW_COUNT, USED_MB, COMPRESSION FROM #size;
        END
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        SET @err = CONCAT(@err + N'; ', @db, N' sizes: ', LEFT(ERROR_MESSAGE(), 300));
    END CATCH;

    -- Heaviest queries of every finished Query Store hour not stored yet (at most the last 24 hours) ------------
    BEGIN TRY
        DELETE #q; DELETE #need; DELETE #text;
        SELECT @since = MAX(SNAP_AT) FROM dbo.IDX_QUERY_SNAPSHOT WHERE DB_NAME = @db;
        IF @since IS NULL OR @since < DATEADD(HOUR, -24, @snap) SET @since = DATEADD(HOUR, -24, @snap);
        INSERT #q EXEC dbo.usp_idx_src_queries @db = @db, @since = @since;
        INSERT #need (QUERY_ID, PLAN_ID)
        SELECT n.QUERY_ID, MAX(n.PLAN_ID) FROM #q n
        WHERE NOT EXISTS (SELECT 1 FROM dbo.IDX_QUERY_TEXT t WHERE t.DB_NAME = @db AND t.QUERY_ID = n.QUERY_ID AND t.QUERY_HASH = n.QUERY_HASH)
        GROUP BY n.QUERY_ID;
        IF EXISTS (SELECT 1 FROM #need) INSERT #text EXEC dbo.usp_idx_src_query_text @db = @db;
        BEGIN TRANSACTION;
        UPDATE t SET LAST_SEEN_AT = @snap FROM dbo.IDX_QUERY_TEXT t
        WHERE t.DB_NAME = @db AND EXISTS (SELECT 1 FROM #q n WHERE n.QUERY_ID = t.QUERY_ID AND n.QUERY_HASH = t.QUERY_HASH);
        INSERT dbo.IDX_QUERY_TEXT (DB_NAME, QUERY_ID, QUERY_HASH, TABLES, SQL_TEXT, FIRST_SEEN_AT, LAST_SEEN_AT)
        SELECT @db, x.QUERY_ID, (SELECT TOP (1) n.QUERY_HASH FROM #q n WHERE n.QUERY_ID = x.QUERY_ID), x.TABLES, x.SQL_TEXT, @snap, @snap FROM #text x;
        INSERT dbo.IDX_QUERY_SNAPSHOT (DB_NAME, SNAP_AT, QUERY_ID, QUERY_HASH, EXEC_COUNT, AVG_CPU_MS, AVG_DURATION_MS, AVG_LOGICAL_READS)
        SELECT @db, SNAP_AT, QUERY_ID, QUERY_HASH, EXEC_COUNT, AVG_CPU_MS, AVG_DURATION_MS, AVG_LOGICAL_READS FROM #q;
        COMMIT TRANSACTION;
    END TRY
    BEGIN CATCH
        IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
        SET @err = CONCAT(@err + N'; ', @db, N' queries: ', LEFT(ERROR_MESSAGE(), 300));
    END CATCH;
END

-- How busy is the server now? --------------------------------------------------------
BEGIN TRY
    DECLARE @quiet bit, @reason nvarchar(1000), @jobs nvarchar(1000), @cpu int, @active int;
    EXEC dbo.usp_idx_is_quiet @check_window = 0, @show = 0, @is_quiet = @quiet OUTPUT, @reason = @reason OUTPUT, @jobs = @jobs OUTPUT,
                              @cpu_pct = @cpu OUTPUT, @active = @active OUTPUT;
    INSERT dbo.IDX_ACTIVITY (SAMPLED_AT, CPU_PCT, ACTIVE_REQUESTS, ARS_JOBS_RUNNING, IS_QUIET, WHY) VALUES (@snap, @cpu, @active, @jobs, @quiet, @reason);
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    SET @err = CONCAT(@err + N'; ', N'activity: ', LEFT(ERROR_MESSAGE(), 300));
END CATCH;

-- Clean-up: rows older than KEEP_DAYS, 20,000 at a time --------------------------------
BEGIN TRY
    DECLARE @cut datetime2(0) = DATEADD(DAY, -@keep, @snap), @rows int = 1;
    WHILE @rows > 0 BEGIN DELETE TOP (20000) dbo.IDX_USAGE_SNAPSHOT   WHERE SNAP_AT < @cut; SET @rows = @@ROWCOUNT; END; SET @rows = 1;
    WHILE @rows > 0 BEGIN DELETE TOP (20000) dbo.IDX_OPS_SNAPSHOT     WHERE SNAP_AT < @cut; SET @rows = @@ROWCOUNT; END; SET @rows = 1;
    WHILE @rows > 0 BEGIN DELETE TOP (20000) dbo.IDX_MISSING_SNAPSHOT WHERE SNAP_AT < @cut; SET @rows = @@ROWCOUNT; END; SET @rows = 1;
    WHILE @rows > 0 BEGIN DELETE TOP (20000) dbo.IDX_SIZE_SNAPSHOT    WHERE SNAP_DATE < CAST(@cut AS date); SET @rows = @@ROWCOUNT; END; SET @rows = 1;
    WHILE @rows > 0 BEGIN DELETE TOP (20000) dbo.IDX_QUERY_SNAPSHOT   WHERE SNAP_AT < @cut; SET @rows = @@ROWCOUNT; END;
    DELETE dbo.IDX_QUERY_TEXT   WHERE LAST_SEEN_AT < @cut;
    DELETE dbo.IDX_MISSING_HINT WHERE LAST_SEEN_AT < @cut;
    DELETE dbo.IDX_DB_STATE     WHERE SNAP_AT < @cut;
    DELETE dbo.IDX_ACTIVITY     WHERE SAMPLED_AT < @cut;
    DELETE dbo.IDX_RUN          WHERE STARTED_AT < @cut;
    DELETE dbo.IDX_MAINT_STATE  WHERE LAST_TRIED_AT < @cut;
    IF OBJECT_ID(N'dbo.CommandLog', N'U') IS NOT NULL DELETE dbo.CommandLog WHERE StartTime < @cut;   -- Ola's log
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    SET @err = CONCAT(@err + N'; ', N'clean-up: ', LEFT(ERROR_MESSAGE(), 300));
END CATCH;

UPDATE dbo.IDX_RUN SET ENDED_AT = SYSDATETIME(), DETAIL = @detail, ERROR_TEXT = @err,
       STATUS = CASE WHEN @err IS NULL THEN 'DONE' WHEN @detail IS NULL THEN 'FAILED' ELSE 'PARTIAL' END WHERE RUN_ID = @run_id;
EXEC sys.sp_releaseapplock @Resource = N'ARS_DBA_RECORD', @LockOwner = 'Session';
IF @err IS NOT NULL THROW 50011, @err, 1;      -- the job shows as failed
GO
