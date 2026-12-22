/* ============================================================================
   035_maintenance_procs.sql : night maintenance of ARS_DBA
   Auto Indexing, Phase A, Part 4 (docs/obsidian/Auto Indexing (Design).md)

     usp_idx_maint_index     Mon-Sat 04:00-05:30 IST: indexes, then statistics
     usp_idx_maint_checkdb   Sunday 04:00 IST: CHECKDB

   The work itself is done by Ola Hallengren's IndexOptimize and DatabaseIntegrityCheck (020). These two procedures
   decide what is next and when to stop, because the first nights cannot finish: on 2026-12-15, 68 indexes (65 GB)
   needed a rebuild and 19 (16 GB) a reorganize, and the window is 90 minutes.

   How it carries on the next night
     - One index at a time. The one that has waited longest goes first; among equals (the first night: all of them)
       the biggest first. So a big index starts with the whole window in front of it and is never skipped for ever.
     - An index that would not finish in the time left keeps its place and is first the next night; a smaller one that
       fits is taken now.
     - On Enterprise / Developer Edition a rebuild is ONLINE and RESUMABLE: at the stop time it pauses, and it goes on
       the next night. SQL Server drops a paused rebuild by itself after 24 hours
       (PAUSED_RESUMABLE_INDEX_ABORT_DURATION_MINUTES), so one paused on Saturday starts again on Monday. Nothing is lost
       but the time. To drop one by hand:  ALTER INDEX [name] ON dbo.[table] ABORT;
     - Standard Edition has neither: indexes up to MAINT_OFFLINE_MAX_MB are rebuilt offline (the table is locked for
       that time), bigger ones are only reorganized, which is always online.

   How it stays out of the way
     - It starts only when the server is quiet (usp_idx_is_quiet), checks again every 5 minutes until 20 minutes are
       left, and else skips the night. The check is repeated before every index and every table.
     - A rebuild that cannot get its short lock within 1 minute gives up itself (low priority) instead of holding up ARS.
     - REORGANIZE and UPDATE STATISTICS cannot be told to stop in the middle, so the last one may end a little after 05:30.

   All times are IST. Can be run again at any time. By hand:
     EXEC dbo.usp_idx_maint_index @minutes = 30;                  -- 30 minutes from now, if the server is quiet
     EXEC dbo.usp_idx_maint_index @minutes = 30, @execute = 'N';  -- only print what it would do
   ============================================================================ */
USE [ARS_DBA];
GO
SET ANSI_NULLS ON;
SET QUOTED_IDENTIFIER ON;
GO

/* ---------------------------------------------------------------- sources -- */

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_edition
    @online bit OUTPUT       -- 1 = ONLINE and RESUMABLE index builds are allowed
AS
-- 3 = Enterprise, Developer, Evaluation. Standard (2), Express (4) and the rest must not use ONLINE or RESUMABLE.
SET NOCOUNT ON;
SET @online = CASE WHEN CAST(SERVERPROPERTY('EngineEdition') AS int) = 3 THEN 1 ELSE 0 END;
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_index_list
    @db sysname, @min_pages int
AS
-- Rowstore indexes worth a look. Heaps and columnstore indexes are not part of the night maintenance.
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;
DECLARE @d nvarchar(260) = QUOTENAME(@db), @sql nvarchar(max);
SET @sql = N'
SELECT i.object_id, i.index_id, s.name, o.name, i.name, x.used_mb,
       CASE WHEN EXISTS (SELECT 1 FROM ' + @d + N'.sys.index_resumable_operations r
                         WHERE r.object_id = i.object_id AND r.index_id = i.index_id AND r.state_desc = N''PAUSED'') THEN 1 ELSE 0 END
FROM ' + @d + N'.sys.indexes i
JOIN ' + @d + N'.sys.objects o ON o.object_id = i.object_id AND o.type = ''U'' AND o.is_ms_shipped = 0
JOIN ' + @d + N'.sys.schemas s ON s.schema_id = o.schema_id
JOIN (SELECT object_id, index_id, SUM(used_page_count) AS pages, CAST(SUM(used_page_count) / 128.0 AS decimal(18,2)) AS used_mb
      FROM ' + @d + N'.sys.dm_db_partition_stats GROUP BY object_id, index_id) x
     ON x.object_id = i.object_id AND x.index_id = i.index_id
WHERE i.type IN (1, 2) AND i.is_disabled = 0 AND i.is_hypothetical = 0 AND x.pages >= @min_pages;';
EXEC sys.sp_executesql @sql, N'@min_pages int', @min_pages = @min_pages;
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_is_paused
    @db sysname, @object_id int, @index_id int, @paused bit OUTPUT
AS
SET NOCOUNT ON;
DECLARE @sql nvarchar(max) = N'SET @paused = CASE WHEN EXISTS (SELECT 1 FROM ' + QUOTENAME(@db) + N'.sys.index_resumable_operations
    WHERE object_id = @o AND index_id = @i AND state_desc = N''PAUSED'') THEN 1 ELSE 0 END;';
EXEC sys.sp_executesql @sql, N'@o int, @i int, @paused bit OUTPUT', @o = @object_id, @i = @index_id, @paused = @paused OUTPUT;
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_stats_list
    @db sysname, @level int
AS
-- Tables with statistics that are behind: @level % of the rows changed, or SQRT(rows * 1000) rows changed
-- (the rule of IndexOptimize's @StatisticsModificationLevel).
SET NOCOUNT ON;
SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED;
DECLARE @d nvarchar(260) = QUOTENAME(@db), @sql nvarchar(max);
SET @sql = N'
SELECT o.object_id, s.name, o.name, MAX(p.modification_counter)
FROM ' + @d + N'.sys.stats t
JOIN ' + @d + N'.sys.objects o ON o.object_id = t.object_id AND o.type = ''U'' AND o.is_ms_shipped = 0
JOIN ' + @d + N'.sys.schemas s ON s.schema_id = o.schema_id
CROSS APPLY ' + @d + N'.sys.dm_db_stats_properties(t.object_id, t.stats_id) p
WHERE p.modification_counter > 0 AND p.rows > 0
  AND (p.modification_counter * 100.0 / p.rows >= @level OR p.modification_counter >= SQRT(p.rows * 1000.0))
GROUP BY o.object_id, s.name, o.name;';
EXEC sys.sp_executesql @sql, N'@level int', @level = @level;
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_src_check_list
AS
-- Databases for CHECKDB, the one checked longest ago first.
SET NOCOUNT ON;
SELECT d.name FROM sys.databases d
WHERE d.database_id > 4 AND d.state = 0 AND d.source_database_id IS NULL
ORDER BY CAST(DATABASEPROPERTYEX(d.name, 'LastGoodCheckDbTime') AS datetime), d.name;
GO

/* ------------------------------------------------------------------ helpers -- */

CREATE OR ALTER PROCEDURE dbo.usp_idx_wait_quiet
    @until datetime2(0), @check_cpu bit = 1,
    @is_quiet bit OUTPUT, @reason nvarchar(1000) OUTPUT
AS
-- Checks now and then every MAINT_RECHECK_SEC seconds, until the server is quiet or @until would be passed.
SET NOCOUNT ON;
DECLARE @every int = ISNULL((SELECT TRY_CONVERT(int, SETTING_VALUE) FROM dbo.IDX_SETTINGS WHERE SETTING_KEY = 'MAINT_RECHECK_SEC'), 300), @delay char(8);
SET @delay = CONVERT(char(8), DATEADD(SECOND, @every, CAST('00:00:00' AS datetime)), 108);
WHILE 1 = 1
BEGIN
    EXEC dbo.usp_idx_is_quiet @check_window = 0, @check_cpu = @check_cpu, @show = 0, @is_quiet = @is_quiet OUTPUT, @reason = @reason OUTPUT;
    IF @is_quiet = 1 OR DATEADD(SECOND, @every, SYSDATETIME()) >= @until RETURN;
    WAITFOR DELAY @delay;
END
GO

CREATE OR ALTER PROCEDURE dbo.usp_idx_maint_done
    @db sysname, @kind varchar(5), @object_id int, @index_id int, @schema sysname, @table sysname, @index sysname,
    @used_mb decimal(18,2), @result varchar(12), @seconds int, @error nvarchar(1000)
AS
-- Remembers that this index, or this table's statistics, had its turn.
SET NOCOUNT ON;
UPDATE dbo.IDX_MAINT_STATE SET SCHEMA_NAME = @schema, TABLE_NAME = @table, INDEX_NAME = @index, USED_MB = @used_mb, LAST_TRIED_AT = SYSDATETIME(),
       LAST_RESULT = @result, LAST_SECONDS = @seconds, LAST_ERROR = @error
WHERE DB_NAME = @db AND KIND = @kind AND OBJECT_ID = @object_id AND INDEX_ID = @index_id;
IF @@ROWCOUNT = 0
    INSERT dbo.IDX_MAINT_STATE (DB_NAME, KIND, OBJECT_ID, INDEX_ID, SCHEMA_NAME, TABLE_NAME, INDEX_NAME, USED_MB, LAST_TRIED_AT, LAST_RESULT, LAST_SECONDS, LAST_ERROR)
    VALUES (@db, @kind, @object_id, @index_id, @schema, @table, @index, @used_mb, SYSDATETIME(), @result, @seconds, @error);
GO

/* ----------------------------------------------------- indexes + statistics -- */

CREATE OR ALTER PROCEDURE dbo.usp_idx_maint_index
    @minutes int     = NULL,     -- by hand: work this many minutes from now. NULL = until MAINT_STOP_AT today
    @execute char(1) = 'Y'       -- 'N' = IndexOptimize only prints its commands
AS
SET NOCOUNT ON;
DECLARE @lock int, @run_id bigint, @msg nvarchar(2000);
IF OBJECT_ID(N'dbo.IndexOptimize') IS NULL OR OBJECT_ID(N'dbo.CommandLog') IS NULL
    THROW 50012, N'Ola Hallengren''s IndexOptimize is not installed in this database. Run 020_ola_maintenance_solution.sql first.', 1;

-- Index work and CHECKDB never run together: both take this lock.
EXEC @lock = sys.sp_getapplock @Resource = N'ARS_DBA_MAINT', @LockMode = 'Exclusive', @LockOwner = 'Session', @LockTimeout = 0;
IF @lock < 0 BEGIN PRINT 'Maintenance is already running.'; RETURN; END
UPDATE dbo.IDX_RUN SET STATUS = 'FAILED', ENDED_AT = SYSDATETIME(), ERROR_TEXT = N'The run was cut off.' WHERE KIND IN ('INDEX', 'CHECKDB') AND STATUS = 'RUNNING';
INSERT dbo.IDX_RUN (KIND, STATUS) VALUES ('INDEX', 'RUNNING');
SET @run_id = SCOPE_IDENTITY();

DECLARE @stop_at char(5), @min_left int, @stats_min int, @speed int, @dop int, @pages int, @reorg int, @rebuild int, @stats_pct int,
        @lock_sec int, @offline_mb int, @dbs nvarchar(400);
SELECT @stop_at    = MAX(CASE WHEN SETTING_KEY = 'MAINT_STOP_AT'          THEN SETTING_VALUE END),
       @dbs        = MAX(CASE WHEN SETTING_KEY = 'MONITORED_DBS'          THEN SETTING_VALUE END),
       @min_left   = MAX(CASE WHEN SETTING_KEY = 'MAINT_MIN_MINUTES'      THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @stats_min  = MAX(CASE WHEN SETTING_KEY = 'MAINT_STATS_MINUTES'    THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @speed      = MAX(CASE WHEN SETTING_KEY = 'MAINT_MB_PER_MIN'       THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @dop        = MAX(CASE WHEN SETTING_KEY = 'MAINT_MAXDOP'           THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @pages      = MAX(CASE WHEN SETTING_KEY = 'MAINT_MIN_PAGES'        THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @reorg      = MAX(CASE WHEN SETTING_KEY = 'MAINT_REORG_PCT'        THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @rebuild    = MAX(CASE WHEN SETTING_KEY = 'MAINT_REBUILD_PCT'      THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @stats_pct  = MAX(CASE WHEN SETTING_KEY = 'MAINT_STATS_PCT'        THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @lock_sec   = MAX(CASE WHEN SETTING_KEY = 'MAINT_LOCK_TIMEOUT_SEC' THEN TRY_CONVERT(int, SETTING_VALUE) END),
       @offline_mb = MAX(CASE WHEN SETTING_KEY = 'MAINT_OFFLINE_MAX_MB'   THEN TRY_CONVERT(int, SETTING_VALUE) END)
FROM dbo.IDX_SETTINGS;
SELECT @stop_at = ISNULL(@stop_at, '05:30'), @dbs = ISNULL(@dbs, N'Rep_Data,Claude'), @min_left = ISNULL(@min_left, 20), @stats_min = ISNULL(@stats_min, 20),
       @speed = ISNULL(@speed, 2000), @dop = ISNULL(@dop, 4), @pages = ISNULL(@pages, 1000), @reorg = ISNULL(@reorg, 10), @rebuild = ISNULL(@rebuild, 40),
       @stats_pct = ISNULL(@stats_pct, 5), @lock_sec = ISNULL(@lock_sec, 60), @offline_mb = ISNULL(@offline_mb, 1024);

DECLARE @stop datetime2(0), @index_stop datetime2(0), @quiet bit, @reason nvarchar(1000), @until datetime2(0), @online bit, @status varchar(10) = 'DONE';
SET @stop = CASE WHEN @minutes IS NOT NULL THEN DATEADD(MINUTE, @minutes, SYSDATETIME())
                 ELSE DATEADD(MINUTE, DATEDIFF(MINUTE, '00:00', @stop_at), CAST(CAST(SYSDATETIME() AS date) AS datetime2(0))) END;
-- By hand for a short time: ask for half of that time at the start, not for 20 minutes.
IF @minutes IS NOT NULL AND @min_left > @minutes / 2 SET @min_left = @minutes / 2;
IF @minutes IS NOT NULL AND @stats_min > @minutes / 4 SET @stats_min = @minutes / 4;
SET @index_stop = DATEADD(MINUTE, -@stats_min, @stop);
SET @until = DATEADD(MINUTE, -@min_left, @stop);

IF SYSDATETIME() >= @until
    SELECT @status = 'SKIPPED', @msg = CONCAT(N'Too late to start: work stops at ', @stop_at, N'. By hand, give @minutes.');
ELSE
BEGIN
    EXEC dbo.usp_idx_wait_quiet @until = @until, @check_cpu = 1, @is_quiet = @quiet OUTPUT, @reason = @reason OUTPUT;
    IF @quiet = 0 SELECT @status = 'SKIPPED', @msg = CONCAT(N'The server was not quiet. ', @reason);
END
IF @status = 'SKIPPED'
BEGIN
    UPDATE dbo.IDX_RUN SET ENDED_AT = SYSDATETIME(), STATUS = @status, DETAIL = @msg WHERE RUN_ID = @run_id;
    EXEC sys.sp_releaseapplock @Resource = N'ARS_DBA_MAINT', @LockOwner = 'Session';
    PRINT @msg;
    RETURN;
END

BEGIN TRY
    EXEC dbo.usp_idx_src_edition @online = @online OUTPUT;
    CREATE TABLE #work (ID int IDENTITY(1,1) PRIMARY KEY, DB sysname COLLATE DATABASE_DEFAULT NULL, OBJECT_ID int, INDEX_ID int,
                        SCHEMA_NAME sysname COLLATE DATABASE_DEFAULT, TABLE_NAME sysname COLLATE DATABASE_DEFAULT, INDEX_NAME sysname COLLATE DATABASE_DEFAULT NULL,
                        USED_MB decimal(18,2), IS_PAUSED bit, CHANGED bigint, LAST_AT datetime2(0), TAKEN bit NOT NULL DEFAULT (0));
    DECLARE @list TABLE (ID int IDENTITY(1,1), DB sysname);
    INSERT @list (DB) SELECT DISTINCT LTRIM(RTRIM(value)) FROM STRING_SPLIT(@dbs, N',') WHERE DB_ID(LTRIM(RTRIM(value))) IS NOT NULL;
    DECLARE @i int = 1, @db sysname;

    -- 1. Indexes -----------------------------------------------------------------
    WHILE @i <= (SELECT MAX(ID) FROM @list)
    BEGIN
        SELECT @db = DB FROM @list WHERE ID = @i;
        INSERT #work (OBJECT_ID, INDEX_ID, SCHEMA_NAME, TABLE_NAME, INDEX_NAME, USED_MB, IS_PAUSED) EXEC dbo.usp_idx_src_index_list @db = @db, @min_pages = @pages;
        UPDATE #work SET DB = @db WHERE DB IS NULL;
        SET @i += 1;
    END
    DELETE w FROM #work w WHERE EXISTS (SELECT 1 FROM dbo.IDX_EXCLUDE e WHERE e.SKIP_MAINT = 1 AND e.DB_NAME = w.DB AND w.TABLE_NAME LIKE e.TABLE_PATTERN);
    UPDATE w SET LAST_AT = s.LAST_TRIED_AT FROM #work w
    JOIN dbo.IDX_MAINT_STATE s ON s.DB_NAME = w.DB AND s.KIND = 'INDEX' AND s.OBJECT_ID = w.OBJECT_ID AND s.INDEX_ID = w.INDEX_ID;

    DECLARE @id int, @o int, @x int, @schema sysname, @table sysname, @index sysname, @mb decimal(18,2), @target nvarchar(1100), @dbq nvarchar(260), @high nvarchar(100),
            @resumable char(1) = CASE WHEN @online = 1 THEN 'Y' ELSE 'N' END, @low_wait int = CASE WHEN @online = 1 THEN 1 END,
            @low_after nvarchar(10) = CASE WHEN @online = 1 THEN N'SELF' END, @secs int, @log_from int, @cmd nvarchar(max), @e nvarchar(1000), @en int,
            @t0 datetime2(0), @took int, @result varchar(12), @paused bit, @first bit = 1, @window_min int = DATEDIFF(MINUTE, SYSDATETIME(), @index_stop), @left int,
            @n_rebuilt int = 0, @n_reorg int = 0, @n_none int = 0, @n_paused int = 0, @n_failed int = 0, @n_stats int = 0, @ended nvarchar(1100) = N'all done',
            @log char(1) = CASE WHEN @execute = 'Y' THEN 'Y' ELSE 'N' END;
    WHILE 1 = 1
    BEGIN
        SET @left = DATEDIFF(MINUTE, SYSDATETIME(), @index_stop);
        IF @left < 1 BEGIN SET @ended = N'the time was up'; BREAK; END
        IF @first = 0      -- CPU is left out here: the last rebuild of our own would still show in it
        BEGIN
            EXEC dbo.usp_idx_wait_quiet @until = @index_stop, @check_cpu = 0, @is_quiet = @quiet OUTPUT, @reason = @reason OUTPUT;
            IF @quiet = 0 BEGIN SET @ended = CONCAT(N'stopped, the server was no longer quiet (', @reason, N')'); BREAK; END
            SET @left = DATEDIFF(MINUTE, SYSDATETIME(), @index_stop);
        END
        -- Paused rebuilds first, then the longest waiting, then the biggest; it must fit in the time left. One that is
        -- bigger than the whole window may start as the first of the night, if it can pause.
        SET @id = NULL;
        SELECT TOP (1) @id = ID, @db = DB, @o = OBJECT_ID, @x = INDEX_ID, @schema = SCHEMA_NAME, @table = TABLE_NAME, @index = INDEX_NAME, @mb = USED_MB
        FROM #work
        WHERE TAKEN = 0 AND (IS_PAUSED = 1 OR USED_MB / @speed <= @left OR (@first = 1 AND @online = 1 AND USED_MB / @speed > @window_min))
        ORDER BY IS_PAUSED DESC, ISNULL(LAST_AT, '19000101'), USED_MB DESC, ID;
        IF @id IS NULL
        BEGIN
            IF EXISTS (SELECT 1 FROM #work WHERE TAKEN = 0) SET @ended = N'the rest did not fit in the time left';
            BREAK;
        END
        UPDATE #work SET TAKEN = 1 WHERE ID = @id;

        SELECT @dbq = QUOTENAME(@db), @target = CONCAT(QUOTENAME(@db), N'.', QUOTENAME(@schema), N'.', QUOTENAME(@table), N'.', QUOTENAME(@index)),
               @high = CASE WHEN @online = 1         THEN N'INDEX_REBUILD_ONLINE,INDEX_REORGANIZE'
                            WHEN @mb <= @offline_mb  THEN N'INDEX_REBUILD_OFFLINE,INDEX_REORGANIZE'
                            ELSE N'INDEX_REORGANIZE' END,
               @secs = DATEDIFF(SECOND, SYSDATETIME(), @index_stop), @log_from = ISNULL((SELECT MAX(ID) FROM dbo.CommandLog), 0),
               @t0 = SYSDATETIME(), @e = NULL, @en = NULL, @cmd = NULL, @paused = 0, @first = 0;
        BEGIN TRY
            EXEC dbo.IndexOptimize @Databases = @dbq, @Indexes = @target,
                 @FragmentationLow = NULL, @FragmentationMedium = N'INDEX_REORGANIZE', @FragmentationHigh = @high,
                 @FragmentationLevel1 = @reorg, @FragmentationLevel2 = @rebuild, @MinNumberOfPages = @pages, @MaxDOP = @dop,
                 @Resumable = @resumable, @WaitAtLowPriorityMaxDuration = @low_wait, @WaitAtLowPriorityAbortAfterWait = @low_after,
                 @TimeLimit = @secs, @LockTimeout = @lock_sec, @LogToTable = @log, @Execute = @execute;
        END TRY
        BEGIN CATCH
            SELECT @e = LEFT(ERROR_MESSAGE(), 1000), @en = ERROR_NUMBER();
            IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
            UPDATE dbo.CommandLog SET EndTime = SYSDATETIME(), ErrorNumber = @en, ErrorMessage = @e WHERE ID > @log_from AND EndTime IS NULL;
        END CATCH;
        IF @execute = 'Y'
        BEGIN
            SELECT TOP (1) @cmd = Command, @e = ISNULL(@e, CASE WHEN ErrorNumber <> 0 THEN LEFT(ISNULL(ErrorMessage, CONCAT(N'Error ', ErrorNumber)), 1000) END)
            FROM dbo.CommandLog WHERE ID > @log_from ORDER BY ID DESC;
            EXEC dbo.usp_idx_src_is_paused @db = @db, @object_id = @o, @index_id = @x, @paused = @paused OUTPUT;
            SELECT @took = DATEDIFF(SECOND, @t0, SYSDATETIME()),
                   @result = CASE WHEN @paused = 1 THEN 'PAUSED' WHEN @e IS NOT NULL THEN 'FAILED' WHEN @cmd IS NULL THEN 'NOT_NEEDED'
                                  WHEN @cmd LIKE N'%REORGANIZE%' THEN 'REORGANIZED' ELSE 'REBUILT' END;
            EXEC dbo.usp_idx_maint_done @db, 'INDEX', @o, @x, @schema, @table, @index, @mb, @result, @took, @e;
            SELECT @n_rebuilt += CASE WHEN @result = 'REBUILT' THEN 1 ELSE 0 END, @n_reorg += CASE WHEN @result = 'REORGANIZED' THEN 1 ELSE 0 END,
                   @n_none += CASE WHEN @result = 'NOT_NEEDED' THEN 1 ELSE 0 END, @n_paused += CASE WHEN @result = 'PAUSED' THEN 1 ELSE 0 END,
                   @n_failed += CASE WHEN @result = 'FAILED' THEN 1 ELSE 0 END;
        END
        ELSE IF @e IS NOT NULL BEGIN SET @n_failed += 1; PRINT CONCAT(@target, N': ', @e); END
        IF @paused = 1 BEGIN SET @ended = N'the time was up'; BREAK; END
    END
    SET @msg = CONCAT(N'Indexes: ', @n_rebuilt, N' rebuilt, ', @n_reorg, N' reorganized, ', @n_none, N' not needed, ', @n_paused, N' paused, ', @n_failed, N' failed, ',
                      (SELECT COUNT(*) FROM #work WHERE TAKEN = 0), N' left for the next night (', @ended, N')');
    IF @execute = 'N'
        SET @msg = CONCAT(N'Trial run, nothing was changed. Indexes: ', (SELECT COUNT(*) FROM #work WHERE TAKEN = 1), N' looked at, ', @n_failed, N' failed, ',
                          (SELECT COUNT(*) FROM #work WHERE TAKEN = 0), N' not reached (', @ended, N')');

    -- 2. Statistics, until the stop time --------------------------------------------
    IF @ended NOT LIKE N'stopped%'
    BEGIN
        DELETE #work;
        SET @i = 1;
        WHILE @i <= (SELECT MAX(ID) FROM @list)
        BEGIN
            SELECT @db = DB FROM @list WHERE ID = @i;
            INSERT #work (OBJECT_ID, SCHEMA_NAME, TABLE_NAME, CHANGED) EXEC dbo.usp_idx_src_stats_list @db = @db, @level = @stats_pct;
            UPDATE #work SET DB = @db, INDEX_ID = 0 WHERE DB IS NULL;
            SET @i += 1;
        END
        DELETE w FROM #work w WHERE EXISTS (SELECT 1 FROM dbo.IDX_EXCLUDE e WHERE e.SKIP_MAINT = 1 AND e.DB_NAME = w.DB AND w.TABLE_NAME LIKE e.TABLE_PATTERN);
        UPDATE w SET LAST_AT = s.LAST_TRIED_AT FROM #work w
        JOIN dbo.IDX_MAINT_STATE s ON s.DB_NAME = w.DB AND s.KIND = 'STATS' AND s.OBJECT_ID = w.OBJECT_ID AND s.INDEX_ID = 0;
        SELECT @ended = N'all done', @n_failed = 0;
        WHILE 1 = 1
        BEGIN
            SET @secs = DATEDIFF(SECOND, SYSDATETIME(), @stop);
            IF @secs < 30 BEGIN SET @ended = N'the time was up'; BREAK; END
            SET @id = NULL;
            SELECT TOP (1) @id = ID, @db = DB, @o = OBJECT_ID, @schema = SCHEMA_NAME, @table = TABLE_NAME
            FROM #work WHERE TAKEN = 0 ORDER BY ISNULL(LAST_AT, '19000101'), CHANGED DESC, ID;
            IF @id IS NULL BREAK;
            EXEC dbo.usp_idx_wait_quiet @until = @stop, @check_cpu = 0, @is_quiet = @quiet OUTPUT, @reason = @reason OUTPUT;
            IF @quiet = 0 BEGIN SET @ended = CONCAT(N'stopped, the server was no longer quiet (', @reason, N')'); BREAK; END
            UPDATE #work SET TAKEN = 1 WHERE ID = @id;
            SELECT @dbq = QUOTENAME(@db), @target = CONCAT(QUOTENAME(@db), N'.', QUOTENAME(@schema), N'.', QUOTENAME(@table)),
                   @log_from = ISNULL((SELECT MAX(ID) FROM dbo.CommandLog), 0), @t0 = SYSDATETIME(), @e = NULL, @en = NULL;
            BEGIN TRY
                EXEC dbo.IndexOptimize @Databases = @dbq, @Indexes = @target,
                     @FragmentationLow = NULL, @FragmentationMedium = NULL, @FragmentationHigh = NULL,
                     @UpdateStatistics = N'ALL', @StatisticsModificationLevel = @stats_pct, @MaxDOP = @dop,
                     @TimeLimit = @secs, @LockTimeout = @lock_sec, @LogToTable = @log, @Execute = @execute;
            END TRY
            BEGIN CATCH
                SELECT @e = LEFT(ERROR_MESSAGE(), 1000), @en = ERROR_NUMBER();
                IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
                UPDATE dbo.CommandLog SET EndTime = SYSDATETIME(), ErrorNumber = @en, ErrorMessage = @e WHERE ID > @log_from AND EndTime IS NULL;
            END CATCH;
            IF @execute = 'Y'
            BEGIN
                SELECT @took = DATEDIFF(SECOND, @t0, SYSDATETIME()), @result = CASE WHEN @e IS NULL THEN 'UPDATED' ELSE 'FAILED' END;
                EXEC dbo.usp_idx_maint_done @db, 'STATS', @o, 0, @schema, @table, NULL, NULL, @result, @took, @e;
                SELECT @n_stats += CASE WHEN @e IS NULL THEN 1 ELSE 0 END, @n_failed += CASE WHEN @e IS NULL THEN 0 ELSE 1 END;
            END
            ELSE IF @e IS NOT NULL BEGIN SET @n_failed += 1; PRINT CONCAT(@target, N': ', @e); END
        END
        IF @execute = 'N' SET @msg = CONCAT(@msg, N'. Statistics: ', (SELECT COUNT(*) FROM #work WHERE TAKEN = 1), N' tables looked at, ', @n_failed, N' failed (', @ended, N')');
        ELSE SET @msg = CONCAT(@msg, N'. Statistics: ', @n_stats, N' tables updated, ', @n_failed, N' failed, ', (SELECT COUNT(*) FROM #work WHERE TAKEN = 0), N' left (', @ended, N')');
    END
    -- A single index that failed (for example it could not get its lock) is tried again when its turn comes: the job stays
    -- green, the run is PARTIAL and the reason is in IDX_MAINT_STATE.LAST_ERROR.
    UPDATE dbo.IDX_RUN SET ENDED_AT = SYSDATETIME(), DETAIL = @msg,
           STATUS = CASE WHEN EXISTS (SELECT 1 FROM dbo.IDX_MAINT_STATE s JOIN dbo.IDX_RUN r ON r.RUN_ID = @run_id
                                      WHERE s.LAST_RESULT = 'FAILED' AND s.LAST_TRIED_AT >= r.STARTED_AT) THEN 'PARTIAL' ELSE 'DONE' END
    WHERE RUN_ID = @run_id;
    EXEC sys.sp_releaseapplock @Resource = N'ARS_DBA_MAINT', @LockOwner = 'Session';
    PRINT @msg;
END TRY
BEGIN CATCH
    SET @e = LEFT(ERROR_MESSAGE(), 1000);
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    UPDATE dbo.IDX_RUN SET ENDED_AT = SYSDATETIME(), STATUS = 'FAILED', DETAIL = @msg, ERROR_TEXT = @e WHERE RUN_ID = @run_id;
    EXEC sys.sp_releaseapplock @Resource = N'ARS_DBA_MAINT', @LockOwner = 'Session';
    THROW;
END CATCH;
GO

/* ------------------------------------------------------------------ CHECKDB -- */

CREATE OR ALTER PROCEDURE dbo.usp_idx_maint_checkdb
    @minutes int = NULL,         -- by hand: start databases during this many minutes from now. NULL = until MAINT_STOP_AT today
    @full    bit = NULL          -- 1 = full check, 0 = PHYSICAL_ONLY. NULL = full on the first Sunday (day 1-7) of a month
AS
-- A CHECKDB that has started runs to its end, also after 05:30: only the start of the next database is stopped.
-- It only reads; it repairs nothing. If it finds damage, the job fails; what it found is in the job's step log (sp_help_jobsteplog).
SET NOCOUNT ON;
DECLARE @lock int, @run_id bigint, @msg nvarchar(2000), @err nvarchar(2000), @stop_at char(5), @min_left int, @dop int, @stop datetime2(0), @until datetime2(0),
        @quiet bit, @reason nvarchar(1000), @physical char(1), @db sysname, @dbq nvarchar(260), @i int = 1, @n int = 0, @log_from int, @e nvarchar(1000), @secs int, @rc int;
IF OBJECT_ID(N'dbo.DatabaseIntegrityCheck') IS NULL OR OBJECT_ID(N'dbo.CommandLog') IS NULL
    THROW 50012, N'Ola Hallengren''s DatabaseIntegrityCheck is not installed in this database. Run 020_ola_maintenance_solution.sql first.', 1;
EXEC @lock = sys.sp_getapplock @Resource = N'ARS_DBA_MAINT', @LockMode = 'Exclusive', @LockOwner = 'Session', @LockTimeout = 0;
IF @lock < 0 BEGIN PRINT 'Maintenance is already running.'; RETURN; END
UPDATE dbo.IDX_RUN SET STATUS = 'FAILED', ENDED_AT = SYSDATETIME(), ERROR_TEXT = N'The run was cut off.' WHERE KIND IN ('INDEX', 'CHECKDB') AND STATUS = 'RUNNING';
INSERT dbo.IDX_RUN (KIND, STATUS) VALUES ('CHECKDB', 'RUNNING');
SET @run_id = SCOPE_IDENTITY();

SELECT @stop_at  = ISNULL(MAX(CASE WHEN SETTING_KEY = 'MAINT_STOP_AT'     THEN SETTING_VALUE END), '05:30'),
       @min_left = ISNULL(MAX(CASE WHEN SETTING_KEY = 'MAINT_MIN_MINUTES' THEN TRY_CONVERT(int, SETTING_VALUE) END), 20),
       @dop      = ISNULL(MAX(CASE WHEN SETTING_KEY = 'MAINT_MAXDOP'      THEN TRY_CONVERT(int, SETTING_VALUE) END), 4)
FROM dbo.IDX_SETTINGS;
SET @stop = CASE WHEN @minutes IS NOT NULL THEN DATEADD(MINUTE, @minutes, SYSDATETIME())
                 ELSE DATEADD(MINUTE, DATEDIFF(MINUTE, '00:00', @stop_at), CAST(CAST(SYSDATETIME() AS date) AS datetime2(0))) END;
IF @minutes IS NOT NULL AND @min_left > @minutes / 2 SET @min_left = @minutes / 2;
SET @until = DATEADD(MINUTE, -@min_left, @stop);
SET @physical = CASE WHEN ISNULL(@full, CASE WHEN DAY(SYSDATETIME()) <= 7 THEN 1 ELSE 0 END) = 1 THEN 'N' ELSE 'Y' END;

IF SYSDATETIME() >= @until
    SET @msg = CONCAT(N'Too late to start: work stops at ', @stop_at, N'. By hand, give @minutes.');
ELSE
BEGIN
    EXEC dbo.usp_idx_wait_quiet @until = @until, @check_cpu = 1, @is_quiet = @quiet OUTPUT, @reason = @reason OUTPUT;
    IF @quiet = 0 SET @msg = CONCAT(N'The server was not quiet. ', @reason);
END
IF @msg IS NOT NULL
BEGIN
    UPDATE dbo.IDX_RUN SET ENDED_AT = SYSDATETIME(), STATUS = 'SKIPPED', DETAIL = @msg WHERE RUN_ID = @run_id;
    EXEC sys.sp_releaseapplock @Resource = N'ARS_DBA_MAINT', @LockOwner = 'Session';
    PRINT @msg;
    RETURN;
END

DECLARE @list TABLE (ID int IDENTITY(1,1), DB sysname);
INSERT @list (DB) EXEC dbo.usp_idx_src_check_list;
WHILE @i <= (SELECT MAX(ID) FROM @list)
BEGIN
    SELECT @db = DB, @dbq = QUOTENAME(DB), @e = NULL, @secs = DATEDIFF(SECOND, SYSDATETIME(), @stop), @log_from = ISNULL((SELECT MAX(ID) FROM dbo.CommandLog), 0)
    FROM @list WHERE ID = @i;
    SET @i += 1;
    IF @secs <= 0 BEGIN SET @msg = CONCAT(@msg + N', ', @db, N' not started (time was up)'); CONTINUE; END
    -- No TRY here: a CATCH would stop at the first message. This way every line CHECKDB finds goes to the job's step log;
    -- CommandLog has only the error number.
    SET @rc = 0;
    EXEC @rc = dbo.DatabaseIntegrityCheck @Databases = @dbq, @CheckCommands = N'CHECKDB', @PhysicalOnly = @physical, @NoInformationalMessages = N'Y',
                                          @MaxDOP = @dop, @LogToTable = N'Y';
    SELECT TOP (1) @rc = ErrorNumber FROM dbo.CommandLog WHERE ID > @log_from AND ErrorNumber <> 0 ORDER BY ID DESC;
    IF @rc IS NULL OR @rc <> 0
        SET @e = CONCAT(N'CHECKDB ended with error ', @rc, N'. What it found: EXEC msdb.dbo.sp_help_jobsteplog @job_name = N''ARS_DBA_MAINT_CHECKDB''; or run DBCC CHECKDB (', @dbq, N') WITH NO_INFOMSGS, ALL_ERRORMSGS;');
    IF @e IS NULL SELECT @n += 1, @msg = CONCAT(@msg + N', ', @db, N' OK');
    ELSE SELECT @msg = CONCAT(@msg + N', ', @db, N' FAILED'), @err = LEFT(CONCAT(@err + N'; ', @db, N': ', @e), 2000);
END
SET @msg = CONCAT(CASE WHEN @physical = 'Y' THEN N'CHECKDB (physical): ' ELSE N'CHECKDB (full): ' END, @msg);
UPDATE dbo.IDX_RUN SET ENDED_AT = SYSDATETIME(), DETAIL = @msg, ERROR_TEXT = @err,
       STATUS = CASE WHEN @err IS NULL THEN 'DONE' WHEN @n > 0 THEN 'PARTIAL' ELSE 'FAILED' END WHERE RUN_ID = @run_id;
EXEC sys.sp_releaseapplock @Resource = N'ARS_DBA_MAINT', @LockOwner = 'Session';
PRINT @msg;
IF @err IS NOT NULL THROW 50013, @err, 1;      -- damage or a failed check must be seen: the job fails
GO
