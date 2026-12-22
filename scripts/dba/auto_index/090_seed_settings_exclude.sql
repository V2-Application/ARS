/* ============================================================================
   090_seed_settings_exclude.sql : start values of ARS_DBA
   Auto Indexing, Phase A (docs/obsidian/Auto Indexing (Design).md)

   Can be run again: only missing rows are added. A value someone changed, or an exclude row someone edited, stays.
   Change a setting with:  EXEC ARS_DBA.dbo.usp_idx_set_setting @key = 'MAINT_STOP_AT', @value = N'05:15', @user = N'name';
   ============================================================================ */
USE [ARS_DBA];
GO
/* APPLY_WINDOWS and the maintenance times: 04:00 to 05:30 IST, Monday to Saturday (agreed with the user on 2026-12-15;
   the design had 01:00-04:30 and 13:30-14:30, and 02:30 for the maintenance).
   Why this hour: the server is free from 01:30 to 05:30 IST, and the Get Data loads start at 06:00 (126 of the 148 runs of
   the last 14 days started between 06:00 and 09:00). GD_RUN stores UTC: read as it is, the same runs look like 00:00 to
   04:00. The end at 05:30 keeps half an hour before the first load. Sunday belongs to CHECKDB. */
INSERT dbo.IDX_SETTINGS (SETTING_KEY, SETTING_VALUE, VALUE_KIND, ALLOWED, DESCRIPTION)
SELECT v.K, v.V, v.KIND, v.ALLOWED, v.ABOUT
FROM (VALUES
    -- Used now (Phase A)
    ('MONITORED_DBS',             N'Rep_Data,Claude', 'DBS',     NULL,           N'Databases the Recorder and the night maintenance look after.'),
    ('ARS_DATA_DB',               N'Rep_Data',        'DBS',     NULL,           N'Database with the ARS job tables (ARS_LISTING_SESSIONS, GD_RUN, ...) for the quiet check.'),
    ('ARS_APP_DB',                N'Claude',          'DBS',     NULL,           N'Database with the MSA job list (msa_storage_jobs) for the quiet check.'),
    ('KEEP_DAYS',                 N'90',              'INT',     N'7-730',       N'Days of snapshots, run log and maintenance log that are kept.'),
    ('APPLY_DAYS',                N'MON,TUE,WED,THU,FRI,SAT', 'DAYS', NULL,      N'Days on which index work is allowed. Sunday is for CHECKDB.'),
    ('APPLY_WINDOWS',             N'04:00-05:30',     'WINDOWS', NULL,           N'Hours (IST) in which index work is allowed; several with a comma. Get Data loads start at 06:00.'),
    ('MAX_CPU_PCT',               N'40',              'INT',     N'5-95',        N'Not quiet when the average CPU of the last 5 minutes is this high (%).'),
    ('MAX_ACTIVE_REQUESTS',       N'5',               'INT',     N'1-200',       N'Not quiet when this many requests are running in the monitored databases.'),
    -- A row left on "running" by a crash stops counting after this time. Limits are above the longest real run
    -- seen on 2026-12-15: listing 12.4 h, allocation batch 4 h, report 2.9 h, background job 51 min.
    ('STALE_LISTING_HOURS',       N'24',              'INT',     N'1-168',       N'A listing run marked RUNNING that started longer ago than this is ignored (hours).'),
    ('STALE_QUEUE_HOURS',         N'24',              'INT',     N'1-168',       N'An allocation queue row (PENDING / IN_PROGRESS) older than this is ignored (hours).'),
    ('STALE_ASYNC_HOURS',         N'6',               'INT',     N'1-168',       N'A background job (DO upload, BDC, ...) with no sign of life for this long is ignored (hours).'),
    ('STALE_REPORT_HOURS',        N'6',               'INT',     N'1-168',       N'A report run marked running that started longer ago than this is ignored (hours).'),
    ('STALE_HIST_HOURS',          N'6',               'INT',     N'1-168',       N'A history-mover run marked RUNNING that started longer ago than this is ignored (hours).'),
    ('STALE_MSA_HOURS',           N'12',              'INT',     N'6-168',       N'An MSA calculation older than this is ignored (hours). Its times are stored in UTC, so 12 works as 6.5 hours.'),
    ('STALE_GD_MINUTES',          N'15',              'INT',     N'2-240',       N'A Get Data load is ignored when its heartbeat (every 30 s) is older than this (minutes).'),
    ('STALE_GRID_MINUTES',        N'30',              'INT',     N'10-600',      N'A grid that Grid Builder started longer ago than this is ignored (minutes). The longest build seen took 11 minutes.'),
    ('STALE_PREBUILD_MINUTES',    N'10',              'INT',     N'5-120',       N'The MSA vs Alloc Review pre-build counts as running when it finished a MAJ_CAT less than this long ago (minutes).'),
    ('MAINT_STOP_AT',             N'05:30',           'TIME',    NULL,           N'The night maintenance stops at this time (IST).'),
    ('MAINT_MIN_MINUTES',         N'20',              'INT',     N'5-120',       N'The night is skipped when the server is still not quiet with this many minutes left.'),
    ('MAINT_RECHECK_SEC',         N'300',             'INT',     N'1-3600',      N'How often the maintenance asks again when the server is not quiet (seconds).'),
    ('MAINT_STATS_MINUTES',       N'20',              'INT',     N'0-120',       N'Minutes at the end of the window kept for statistics.'),
    ('MAINT_MB_PER_MIN',          N'2000',            'INT',     N'50-100000',   N'Expected speed of a rebuild (MB a minute), used to tell whether an index still fits in the time left. Compare with IDX_MAINT_STATE (USED_MB, LAST_SECONDS).'),
    ('MAINT_MAXDOP',              N'4',               'INT',     N'1-16',        N'Processors one rebuild, statistics update or CHECKDB may use (the server has 20).'),
    ('MAINT_MIN_PAGES',           N'1000',            'INT',     N'100-100000',  N'Smaller indexes are left alone (pages of 8 KB; 1,000 = 8 MB).'),
    ('MAINT_REORG_PCT',           N'10',              'INT',     N'1-99',        N'Reorganize an index from this fragmentation (%).'),
    ('MAINT_REBUILD_PCT',         N'40',              'INT',     N'1-99',        N'Rebuild an index from this fragmentation (%).'),
    ('MAINT_STATS_PCT',           N'5',               'INT',     N'1-100',       N'Update statistics when this share of the rows changed (%), or SQRT(rows x 1000) rows.'),
    ('MAINT_LOCK_TIMEOUT_SEC',    N'60',              'INT',     N'5-600',       N'A maintenance command gives up when it waits this long for a lock (seconds).'),
    ('MAINT_OFFLINE_MAX_MB',      N'1024',            'INT',     N'0-100000',    N'Standard Edition only: indexes up to this size may be rebuilt offline (the table is locked meanwhile); bigger ones are reorganized.'),
    -- Not used yet: the Advisor and the Applier of Phase B read these
    ('MODE',                      N'RECOMMEND',       'CHOICE',  N'OFF,RECOMMEND,AUTO_SAFE', N'Phase B. OFF = no automatic work, RECOMMEND = only suggest, AUTO_SAFE = build the safe ones by itself.'),
    ('LOOKBACK_DAYS',             N'7',               'INT',     N'1-90',        N'Phase B. Days of snapshots the Advisor reads.'),
    ('MIN_DAYS_SEEN',             N'3',               'INT',     N'1-90',        N'Phase B. A hint must show on at least this many days.'),
    ('MIN_USES',                  N'50',              'INT',     N'1-1000000',   N'Phase B. Least seeks + scans in the look-back.'),
    ('MIN_IMPACT_PCT',            N'70',              'INT',     N'1-100',       N'Phase B. Least expected gain of a hint (%).'),
    ('MIN_TABLE_ROWS',            N'100000',          'INT',     N'0-1000000000', N'Phase B. Smaller tables get no index.'),
    ('MAX_KEY_COLS',              N'3',               'INT',     N'1-16',        N'Phase B. Most key columns of a new index.'),
    ('MAX_INCLUDE_COLS',          N'5',               'INT',     N'0-50',        N'Phase B. Most included columns; with more, the includes are dropped and the keys kept.'),
    ('MAX_INDEXES_PER_TABLE',     N'10',              'INT',     N'1-50',        N'Phase B. No new index on a table that has this many.'),
    ('MIN_DAYS_BETWEEN_ON_TABLE', N'7',               'INT',     N'0-90',        N'Phase B. Days between two new indexes on one table.'),
    ('MAX_WRITE_READ_RATIO',      N'5',               'INT',     N'1-1000',      N'Phase B. No new index where writes are more than this many times the reads.'),
    ('SAFE_MAX_INDEX_GB',         N'5',               'INT',     N'1-100',       N'Phase B. A bigger index always waits for approval.'),
    ('UNUSED_DAYS',               N'30',              'INT',     N'7-365',       N'Phase B. An automatic index with no reads for this long is dropped.'),
    ('MAX_BUILDS_PER_NIGHT',      N'3',               'INT',     N'1-20',        N'Phase B. Most new indexes in one night.'),
    ('MAX_GB_PER_NIGHT',          N'20',              'INT',     N'1-500',       N'Phase B. Most GB of new indexes in one night.')
) v(K, V, KIND, ALLOWED, ABOUT)
WHERE NOT EXISTS (SELECT 1 FROM dbo.IDX_SETTINGS s WHERE s.SETTING_KEY = v.K);
PRINT CONCAT(@@ROWCOUNT, ' settings added.');
GO

/* Tables the engine leaves alone. [_] = a real underscore.
   SKIP_MAINT = 1: the night maintenance skips them too, because the next run empties and refills them anyway, and a
   paused rebuild would be in the way of the code that drops and makes their indexes. */
DECLARE @data sysname = (SELECT SETTING_VALUE FROM dbo.IDX_SETTINGS WHERE SETTING_KEY = 'ARS_DATA_DB'),
        @app  sysname = (SELECT SETTING_VALUE FROM dbo.IDX_SETTINGS WHERE SETTING_KEY = 'ARS_APP_DB');
INSERT dbo.IDX_EXCLUDE (DB_NAME, TABLE_PATTERN, KIND, SKIP_MAINT, REASON)
SELECT v.DB, v.P, 'EXCLUDE', v.SKIP, v.WHY
FROM (VALUES
    (@data, N'ARS[_]LISTING',                       1, N'Emptied and refilled by every listing run; its indexes belong in that code.'),
    (@data, N'ARS[_]LISTING[_]WORKING',             1, N'Emptied and refilled by every listing run; its indexes belong in that code.'),
    (@data, N'ARS[_]LISTING[_]WORKING[_]PARKED',    1, N'Emptied and refilled by every listing run; its indexes belong in that code.'),
    (@data, N'ARS[_]ALLOC[_]PARKED',                1, N'Emptied and refilled by every listing run; its indexes belong in that code.'),
    (@data, N'ARS[_]ALLOC[_]WORKING',               1, N'Emptied and refilled by every listing run; its indexes belong in that code.'),
    (@data, N'ARS[_]RPT[_]%',                       1, N'Report tables, filled again by each report run.'),
    (@data, N'ZZ%',                                 1, N'Test copies.'),
    (@data, N'%[_][_]STG',                          1, N'Staging tables of Get Data.'),
    (@data, N'GD[_]SF[_]%',                         1, N'Loaded in full by Get Data each time.'),
    (@app,  N'%',                                   0, N'The users database, until it is reviewed. The night maintenance does look after it.')
) v(DB, P, SKIP, WHY)
WHERE v.DB IS NOT NULL AND NOT EXISTS (SELECT 1 FROM dbo.IDX_EXCLUDE e WHERE e.DB_NAME = v.DB AND e.TABLE_PATTERN = v.P);
PRINT CONCAT(@@ROWCOUNT, ' exclude rows added.');

-- History tables: every table of Settings > History & Archive (ARS_HIST_POLICY), with its archive.
DECLARE @policy nvarchar(600) = QUOTENAME(@data) + N'.dbo.ARS_HIST_POLICY', @sql nvarchar(max);
IF OBJECT_ID(@policy, N'U') IS NOT NULL
BEGIN
    SET @sql = N'INSERT dbo.IDX_EXCLUDE (DB_NAME, TABLE_PATTERN, KIND, SKIP_MAINT, REASON)
        SELECT DISTINCT @data, REPLACE(x.T, N''_'', N''[_]''), ''EXCLUDE'', 0, N''Managed by History & Archive, which has its own design.''
        FROM ' + @policy + N' p CROSS APPLY (VALUES (p.TABLE_NAME COLLATE DATABASE_DEFAULT), (p.ARCHIVE_TABLE COLLATE DATABASE_DEFAULT)) x(T)
        WHERE NULLIF(x.T, N'''') IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM dbo.IDX_EXCLUDE e WHERE e.DB_NAME = @data AND e.TABLE_PATTERN = REPLACE(x.T, N''_'', N''[_]''));
        PRINT CONCAT(@@ROWCOUNT, '' history tables added to the exclude list.'');';
    EXEC sys.sp_executesql @sql, N'@data sysname', @data = @data;
END
GO
