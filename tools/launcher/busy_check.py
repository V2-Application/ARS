"""Is ARS work running that a backend restart would kill?  Used by START_SERVERS.cmd update (2026-12-14).

  (no option)  before both processes restart (update)
  --pages      before only the pages restart: while the jobs process runs (JOBS_PROCESS, jobs_main.py) a Get Data
               load goes on, so it does not count. Without a jobs process this is the same check as without.

Exit codes:
  0  nothing running
  2  a listing run, a background job or a Get Data load is running (each one listed)  -> do not restart
  3  only long SQL (> 60 s) from THIS server is running (listed)                       -> ask the user
  1  the database could not be checked

Run with the folder's backend venv:  backend\\venv\\Scripts\\python.exe tools\\launcher\\busy_check.py
Reads only (WITH (NOLOCK)); writes nothing.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.normpath(os.path.join(HERE, "..", "..", "backend"))

# (label, SQL, hard). hard = a restart kills it -> refuse. The time windows skip stale rows (a run whose backend died
# long ago and never got its end stamp, e.g. an old "running" job from August).
CHECKS = [
    ("Listing run",
     "SELECT SESSION_ID, USER_NAME, STARTED_AT FROM ARS_LISTING_SESSIONS WITH (NOLOCK) "
     "WHERE STATUS = 'RUNNING' AND STARTED_AT > DATEADD(HOUR, -24, SYSDATETIME())", True),
    ("Background job (DO upload, BDC, ...)",
     "SELECT job_id, kind, started_by, created_at FROM ARS_ASYNC_JOBS WITH (NOLOCK) "
     "WHERE status IN ('running', 'queued') AND created_at > DATEADD(HOUR, -6, SYSDATETIME())", True),
    ("Get Data load",
     "SELECT RUN_ID, JOB_NAME, STEP, STARTED_AT FROM GD_RUN WITH (NOLOCK) "
     "WHERE STATUS = 'running' AND ISNULL(HEARTBEAT_AT, STARTED_AT) > DATEADD(MINUTE, -15, {gd_now})", True),
    # Long SQL from THIS server only (the backend runs here; a restart cuts only its own requests). A manual upload
    # or a report is a plain web request and shows up here. Needs VIEW SERVER STATE; without it: "not checked".
    ("Long SQL from this server (> 60 s)",
     "SELECT r.session_id, DATEDIFF(SECOND, r.start_time, GETDATE()) AS secs, s.program_name, "
     "       LEFT(ISNULL(t.text, ''), 80) AS sql_text "
     "FROM sys.dm_exec_requests r "
     "JOIN sys.dm_exec_sessions s ON s.session_id = r.session_id "
     "OUTER APPLY sys.dm_exec_sql_text(r.sql_handle) t "
     "WHERE s.is_user_process = 1 AND r.session_id <> @@SPID AND s.host_name = HOST_NAME() "
     "AND DATEDIFF(SECOND, r.start_time, GETDATE()) > 60", False),
]


def checks(pages_only: bool) -> list:
    """The checks to run. Get Data writes its times on its own clock (UTC until its IST switch): with SYSDATETIME()
    a running load looked hours old and was never seen (fixed 2026-12-15)."""
    import jobs_main
    from app.core import ist_time, process_role
    skip = ("Get Data load",) if pages_only and process_role.wanted() and jobs_main.running() else ()
    return [(label, sql.replace("{gd_now}", ist_time.db_now(ist_time.STEP1)), hard)
            for label, sql, hard in CHECKS if label not in skip]


def main(pages_only: bool = False) -> int:
    try:
        from sqlalchemy import text
        from app.database.session import get_data_engine
        hard = soft = False
        with get_data_engine().connect() as conn:
            db = conn.execute(text("SELECT @@SERVERNAME + ' / ' + DB_NAME()")).scalar()
            print(f"[..] Checking for running work on {db} ...")
            for label, sql, is_hard in checks(pages_only):
                try:
                    rows = conn.execute(text(sql)).fetchall()
                except Exception as e:          # a table may not exist on an older DB, or no permission
                    print(f"[WARN] {label}: not checked ({str(e).splitlines()[0][:100]})")
                    continue
                for r in rows:
                    print(f"[BUSY] {label}: " + " | ".join("" if v is None else str(v) for v in r))
                    hard = hard or is_hard
                    soft = soft or not is_hard
        if hard:
            return 2
        if soft:
            return 3
        print("[OK] No listing run, background job, Get Data load or long SQL running.")
        return 0
    except Exception as e:
        print(f"[WARN] Could not check the database: {str(e).splitlines()[0][:200] if str(e) else e!r}")
        return 1


if __name__ == "__main__":
    sys.path.insert(0, BACKEND)
    os.chdir(BACKEND)                 # the app reads backend\.env from the working folder
    sys.exit(main("--pages" in sys.argv[1:]))
