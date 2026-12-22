/* ============================================================================
   040_agent_jobs.sql : SQL Agent jobs of ARS_DBA
   Auto Indexing, Phase A (docs/obsidian/Auto Indexing (Design).md)

     ARS_DBA_IDX_1_RECORD     every hour at :35                 EXEC dbo.usp_idx_record
     ARS_DBA_MAINT_INDEX      Monday to Saturday 04:00 IST      EXEC dbo.usp_idx_maint_index     (stops by 05:30)
     ARS_DBA_MAINT_CHECKDB    Sunday 04:00 IST                  EXEC dbo.usp_idx_maint_checkdb

   Why 04:00 (agreed with the user on 2026-12-15)
     The server is free from 01:30 to 05:30 IST (Query Store, 14 and 15 December), and the Get Data loads start at 06:00:
     126 of the 148 runs of the last 14 days started between 06:00 and 09:00 IST. GD_RUN stores UTC, so there they read
     00:30 to 03:30.
   Why :35
     Query Store counts in UTC hours, which end at half past in IST. At :35 the last hour is finished.

   What a job printed: the job history keeps only 4,000 characters, the step log keeps all of the last run:
     EXEC msdb.dbo.sp_help_jobsteplog @job_name = N'ARS_DBA_MAINT_CHECKDB';

   No backup job: backups are out of scope (user, 2026-12-14). No mail and no alerts yet (user, 2026-12-15).

   Can be run again: a job that exists gets the step and the schedule of this file. A job someone switched off stays off.
   Express Edition has no SQL Agent: the file says so and does nothing.

   UNDO
     EXEC msdb.dbo.sp_delete_job @job_name = N'ARS_DBA_IDX_1_RECORD',  @delete_unused_schedule = 1;
     EXEC msdb.dbo.sp_delete_job @job_name = N'ARS_DBA_MAINT_INDEX',   @delete_unused_schedule = 1;
     EXEC msdb.dbo.sp_delete_job @job_name = N'ARS_DBA_MAINT_CHECKDB', @delete_unused_schedule = 1;
   SWITCH ONE OFF FOR A WHILE
     EXEC msdb.dbo.sp_update_job @job_name = N'ARS_DBA_MAINT_INDEX', @enabled = 0;
   ============================================================================ */
USE [msdb];
GO
IF CAST(SERVERPROPERTY('EngineEdition') AS int) = 4
    PRINT 'Express Edition has no SQL Agent. No jobs made.';
ELSE
BEGIN
    SET XACT_ABORT ON;
    DECLARE @jobs TABLE (ID int PRIMARY KEY, NAME sysname, ABOUT nvarchar(512), STEP nvarchar(400),
                         FREQ_TYPE int, FREQ_INTERVAL int, SUB_TYPE int, SUB_INTERVAL int, RECURRENCE int, START_TIME int);
    -- FREQ_TYPE 4 = daily, 8 = weekly. Weekly FREQ_INTERVAL adds up days: Sunday 1, Monday 2, ... Saturday 64; Monday to Saturday = 126.
    -- SUB_TYPE 8 = every SUB_INTERVAL hours, 1 = once.
    INSERT @jobs VALUES
        (1, N'ARS_DBA_IDX_1_RECORD',  N'Copies the index-use counters of SQL Server into ARS_DBA every hour. Reads only; changes nothing in ARS.',
            N'EXEC dbo.usp_idx_record;',        4, 1,   8, 1, 0, 3500),
        (2, N'ARS_DBA_MAINT_INDEX',   N'Index and statistics care, Monday to Saturday 04:00 to 05:30 IST. Skips when an ARS job is running.',
            N'EXEC dbo.usp_idx_maint_index;',   8, 126, 1, 0, 1, 40000),
        (3, N'ARS_DBA_MAINT_CHECKDB', N'CHECKDB, Sunday 04:00 IST. Skips when an ARS job is running. Reads only; repairs nothing.',
            N'EXEC dbo.usp_idx_maint_checkdb;', 8, 1,   1, 0, 1, 40000);

    DECLARE @i int = 1, @name sysname, @about nvarchar(512), @step nvarchar(400), @ft int, @fi int, @st int, @si int, @rc int, @t int,
            @owner sysname = SUSER_SNAME(0x01), @job uniqueidentifier, @schedule sysname, @category sysname = N'Database Maintenance';
    IF NOT EXISTS (SELECT 1 FROM msdb.dbo.syscategories WHERE name = @category AND category_class = 1) SET @category = N'[Uncategorized (Local)]';

    BEGIN TRANSACTION;
    WHILE @i <= 3
    BEGIN
        SELECT @name = NAME, @about = ABOUT, @step = STEP, @ft = FREQ_TYPE, @fi = FREQ_INTERVAL, @st = SUB_TYPE, @si = SUB_INTERVAL, @rc = RECURRENCE,
               @t = START_TIME, @schedule = NAME, @job = NULL FROM @jobs WHERE ID = @i;
        SELECT @job = job_id FROM msdb.dbo.sysjobs WHERE name = @name;
        IF @job IS NULL
        BEGIN
            EXEC msdb.dbo.sp_add_job @job_name = @name, @description = @about, @category_name = @category, @owner_login_name = @owner,
                 @enabled = 1, @notify_level_eventlog = 2, @job_id = @job OUTPUT;
            EXEC msdb.dbo.sp_add_jobserver @job_id = @job, @server_name = N'(local)';
            PRINT CONCAT('Job ', @name, ' made.');
        END
        ELSE
        BEGIN
            EXEC msdb.dbo.sp_update_job @job_id = @job, @description = @about;      -- on or off stays as it is
            IF EXISTS (SELECT 1 FROM msdb.dbo.sysjobsteps WHERE job_id = @job) EXEC msdb.dbo.sp_delete_jobstep @job_id = @job, @step_id = 0;
            IF EXISTS (SELECT 1 FROM msdb.dbo.sysjobschedules js JOIN msdb.dbo.sysschedules s ON s.schedule_id = js.schedule_id WHERE js.job_id = @job AND s.name = @schedule)
                EXEC msdb.dbo.sp_delete_jobschedule @job_id = @job, @name = @schedule;
            PRINT CONCAT('Job ', @name, ' brought up to date.');
        END
        EXEC msdb.dbo.sp_add_jobstep @job_id = @job, @step_name = N'Run', @subsystem = N'TSQL', @command = @step, @database_name = N'ARS_DBA', @on_success_action = 1, @on_fail_action = 2, @flags = 8;
        EXEC msdb.dbo.sp_update_job @job_id = @job, @start_step_id = 1;
        EXEC msdb.dbo.sp_add_jobschedule @job_id = @job, @name = @schedule, @enabled = 1, @freq_type = @ft, @freq_interval = @fi,
             @freq_subday_type = @st, @freq_subday_interval = @si, @freq_recurrence_factor = @rc, @active_start_time = @t;
        SET @i += 1;
    END
    COMMIT TRANSACTION;
END
GO
