/* ============================================================================
   050_query_store.sql : automatic plan correction + Query Store options
   Auto Indexing, Phase A, Part 0 (docs/obsidian/Auto Indexing (Design).md)

   Two parts. Each can run alone and can be run again at any time.
     PART A  Automatic plan correction (FORCE_LAST_GOOD_PLAN) for Rep_Data and Claude.
             When a query suddenly gets a slower plan, SQL Server goes back to the last good one by itself,
             and takes that back if it does not help. Needs Enterprise or Developer Edition; on any other
             edition the part says so and does nothing.
     PART B  Query Store options. The size goes from 1,000 MB to 4,096 MB: Rep_Data used 761 of 1,000 MB on
             2026-12-15, and a full Query Store turns READ_ONLY and stops recording.

   Neither part changes data, needs a restart or closes connections.

   install.py runs part A alone with:  --only 050A      and part B alone with:  --only 050B

   UNDO
     ALTER DATABASE [Rep_Data] SET AUTOMATIC_TUNING (FORCE_LAST_GOOD_PLAN = OFF);
     ALTER DATABASE [Claude]   SET AUTOMATIC_TUNING (FORCE_LAST_GOOD_PLAN = OFF);
     ALTER DATABASE [Rep_Data] SET QUERY_STORE (MAX_STORAGE_SIZE_MB = 1000);
     ALTER DATABASE [Claude]   SET QUERY_STORE (MAX_STORAGE_SIZE_MB = 1000);
     -- the other options below already had these values on 2026-12-15
     -- a plan that was forced stays forced until:  EXEC sys.sp_query_store_unforce_plan @query_id, @plan_id;
     -- forced plans:  SELECT query_id, plan_id, plan_forcing_type_desc FROM sys.query_store_plan WHERE is_forced_plan = 1;

   CHECK
     SELECT name, desired_state_desc, actual_state_desc, reason_desc FROM sys.database_automatic_tuning_options;
     SELECT actual_state_desc, current_storage_size_mb, max_storage_size_mb FROM sys.database_query_store_options;
     SELECT reason, score, state, details FROM sys.dm_db_tuning_recommendations;
   ============================================================================ */

-- >>> PART A
SET LOCK_TIMEOUT 10000;   -- never wait behind (or hold up) the app
IF CAST(SERVERPROPERTY('EngineEdition') AS int) = 3
BEGIN
    ALTER DATABASE [Rep_Data] SET AUTOMATIC_TUNING (FORCE_LAST_GOOD_PLAN = ON);
    ALTER DATABASE [Claude]   SET AUTOMATIC_TUNING (FORCE_LAST_GOOD_PLAN = ON);
    PRINT 'Automatic plan correction is ON for Rep_Data and Claude.';
END
ELSE
    PRINT 'Automatic plan correction needs Enterprise or Developer Edition. Nothing changed.';
GO
-- <<< PART A

-- >>> PART B
SET LOCK_TIMEOUT 10000;
ALTER DATABASE [Rep_Data] SET QUERY_STORE = ON
    (OPERATION_MODE = READ_WRITE, QUERY_CAPTURE_MODE = AUTO, MAX_STORAGE_SIZE_MB = 4096,
     INTERVAL_LENGTH_MINUTES = 60, CLEANUP_POLICY = (STALE_QUERY_THRESHOLD_DAYS = 30),
     SIZE_BASED_CLEANUP_MODE = AUTO, WAIT_STATS_CAPTURE_MODE = ON);
ALTER DATABASE [Claude] SET QUERY_STORE = ON
    (OPERATION_MODE = READ_WRITE, QUERY_CAPTURE_MODE = AUTO, MAX_STORAGE_SIZE_MB = 4096,
     INTERVAL_LENGTH_MINUTES = 60, CLEANUP_POLICY = (STALE_QUERY_THRESHOLD_DAYS = 30),
     SIZE_BASED_CLEANUP_MODE = AUTO, WAIT_STATS_CAPTURE_MODE = ON);
PRINT 'Query Store: 4,096 MB, one-hour intervals, 30 days, for Rep_Data and Claude.';
GO
-- <<< PART B
