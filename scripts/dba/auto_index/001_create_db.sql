/* ============================================================================
   001_create_db.sql : the ARS_DBA database
   Auto Indexing, Phase A (docs/obsidian/Auto Indexing (Design).md, section 3)

   ARS_DBA holds only database-care tables and procedures. The app does not need it to run.
   - Files go to the instance's default data and log folders (HOPC871: D:\ARS_DB\Data and D:\ARS_DB\Log).
   - SIMPLE recovery. Server collation, so it matches tempdb and msdb.
   Can be run again: an existing ARS_DBA is kept, only the options are set.

   UNDO (removes every recorded snapshot too; run 040's undo first so no job points at it)
     USE [master]; ALTER DATABASE [ARS_DBA] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE [ARS_DBA];
   ============================================================================ */
USE [master];
GO
IF DB_ID(N'ARS_DBA') IS NULL
BEGIN
    DECLARE @data nvarchar(260) = CAST(SERVERPROPERTY('InstanceDefaultDataPath') AS nvarchar(260)),
            @log  nvarchar(260) = CAST(SERVERPROPERTY('InstanceDefaultLogPath')  AS nvarchar(260)),
            @sql  nvarchar(max);
    SET @sql = N'CREATE DATABASE [ARS_DBA]
        ON PRIMARY (NAME = N''ARS_DBA'',     FILENAME = N''' + REPLACE(@data, N'''', N'''''') + N'ARS_DBA.mdf'',     SIZE = 512MB, FILEGROWTH = 256MB)
        LOG ON     (NAME = N''ARS_DBA_log'', FILENAME = N''' + REPLACE(@log,  N'''', N'''''') + N'ARS_DBA_log.ldf'', SIZE = 256MB, FILEGROWTH = 256MB);';
    EXEC sys.sp_executesql @sql;
    PRINT 'Database ARS_DBA created.';
END
ELSE
    PRINT 'Database ARS_DBA is already there.';
GO
ALTER DATABASE [ARS_DBA] SET RECOVERY SIMPLE;
ALTER DATABASE [ARS_DBA] SET AUTO_CLOSE OFF, AUTO_SHRINK OFF, PAGE_VERIFY CHECKSUM;
GO
-- Readers (the Phase B page) do not wait for the Recorder's writes.
IF EXISTS (SELECT 1 FROM sys.databases WHERE name = N'ARS_DBA' AND is_read_committed_snapshot_on = 0)
    ALTER DATABASE [ARS_DBA] SET READ_COMMITTED_SNAPSHOT ON WITH ROLLBACK IMMEDIATE;
GO
-- Owned by the built-in administrator, not by the person who ran the script.
DECLARE @sa sysname = SUSER_SNAME(0x01), @sql nvarchar(400);
SET @sql = N'ALTER AUTHORIZATION ON DATABASE::[ARS_DBA] TO ' + QUOTENAME(@sa) + N';';
EXEC sys.sp_executesql @sql;
GO
