@echo off
:: ============================================================
::  ARS v5 - set up and run the servers: DEV, PROD, STOP, CHECK, SETUP
::
::  Works from any branch folder (D:\ARS_PROJECT\main, D:\ARS_PROJECT\dev, ...):
::  it always runs the code of the folder this file sits in, and every
::  window title shows that folder, e.g. "ARS v5 [main] DEV Backend :8080".
::
::  Usage:  START_SERVERS.cmd                 menu
::          START_SERVERS.cmd dev             DEV  - hot-reload backend + Vite dev server
::          START_SERVERS.cmd dev noreload    DEV  - no --reload, so a code edit does not
::                                                   kill a long Get Data load
::          START_SERVERS.cmd prod            PROD - build the frontend, backend serves it,
::                                                   one process, no reload
::          START_SERVERS.cmd stop            STOP - stop this folder's servers
::          START_SERVERS.cmd check           CHECK - list running ARS servers, change nothing
::          START_SERVERS.cmd setup           SETUP - check and install everything this
::                                                   folder needs, then test-load the backend
::          START_SERVERS.cmd setup clean     SETUP - delete backend\venv and
::                                                   frontend\node_modules, rebuild both
::          START_SERVERS.cmd relock          after adding a package to requirements.txt:
::                                            install it and rewrite requirements.lock
::          START_SERVERS.cmd update          UPDATE - check nothing is running, show the new
::                                                   commits, back up local changes (git stash),
::                                                   git pull --ff-only, restart PROD
::          START_SERVERS.cmd restart         RESTART - stop this folder's servers, start PROD
::          START_SERVERS.cmd pages           PAGES - restart only the backend and the frontend; a running
::                                                   Get Data load, report, SAP pull or mail goes on
::          START_SERVERS.cmd jobs            JOBS - start only the jobs window (when it was closed)
::
::  DEV and PROD first run a quick setup check (tools\launcher\setup.ps1).
::  Anything missing or out of date is installed before the servers start:
::  backend\venv, Python packages (exact versions from backend\requirements.lock)
::  and frontend packages (npm ci). Up to date = one line, about 2 seconds.
::
::  DEV  : backend :8080, frontend :3001 (proxies /api to the backend)
::  PROD : frontend :3001 serves the built frontend\dist (vite preview, proxies
::         /api to the backend); backend :8080 serves the API and also
::         frontend\dist (via ARS_STATIC_DIR)
::
::  Second process (2026-12-15): when it is switched on in ARS, Settings - Server (JOBS_PROCESS in
::  backend\.env), PROD also starts a "PROD Jobs" window: Get Data loads, reports, SAP pulls and approval
::  mails run there, and it starts again by itself after a crash (tools\launcher\jobs_loop.cmd).
::
::  If a default port is taken, the next free port is used and the frontend is
::  pointed at THIS backend through API_TARGET.
::  Before starting, it warns if an ARS backend from ANOTHER folder (ars_v3,
::  ars_v4, another branch folder) is running: when both use the same database
::  every scheduled SAP / Get Data / report job runs twice.
::  STOP only touches processes whose command line contains this folder's path,
::  so other folders' servers are never stopped from here.
:: ============================================================
setlocal

set "ROOT=%~dp0"
set "BACKEND=%ROOT%backend"
set "FRONTEND=%ROOT%frontend"
set "VENV_PY=%BACKEND%\venv\Scripts\python.exe"
set "SETUP_PS1=%ROOT%tools\launcher\setup.ps1"
for %%I in ("%ROOT:~0,-1%") do set "FOLDER=%%~nxI"
set "TAG=ARS v5 [%FOLDER%]"
title %TAG% - Launcher

set "MODE=%~1"
set "RELOAD=--reload --reload-dir app"
if /I "%~2"=="noreload" set "RELOAD="
if /I "%MODE%"=="noreload" (set "MODE=dev" & set "RELOAD=")
set "PARTS=all"
set "CLEAN="
if /I "%~2"=="clean" set "CLEAN=-Clean"
if defined MODE goto dispatch

:: ---- menu --------------------------------------------------
echo.
echo  ================================================
echo   %TAG% - Servers
echo   Folder: %ROOT%
echo  ================================================
echo    1  DEV   hot-reload backend :8080 + Vite frontend :3001
echo    2  DEV   same, no reload - safe for long Get Data loads
echo    3  PROD  build frontend, serve it on :3001 + backend :8080
echo    4  STOP  stop this folder's servers
echo    5  CHECK show which ARS servers are running
echo    6  SETUP install or repair what this folder needs
echo    7  UPDATE git pull the latest code and restart PROD
echo    8  PAGES restart only the pages - running loads and reports go on
echo    Q  Quit
echo.
choice /C 12345678Q /N /M "  Select [1-8, Q]: "
if errorlevel 9 exit /b 0
if errorlevel 8 (set "MODE=pages" & goto dispatch)
if errorlevel 7 (set "MODE=update" & goto dispatch)
if errorlevel 6 (set "MODE=setup" & goto dispatch)
if errorlevel 5 (set "MODE=check" & goto dispatch)
if errorlevel 4 (set "MODE=stop" & goto dispatch)
if errorlevel 3 (set "MODE=prod" & goto dispatch)
if errorlevel 2 (set "MODE=dev" & set "RELOAD=" & goto dispatch)
set "MODE=dev"

:dispatch
echo.
if /I "%MODE%"=="dev"    goto do_dev
if /I "%MODE%"=="prod"   goto do_prod
if /I "%MODE%"=="stop"   goto do_stop
if /I "%MODE%"=="check"  goto do_check
if /I "%MODE%"=="setup"  goto do_setup
if /I "%MODE%"=="relock" goto do_relock
if /I "%MODE%"=="update" goto do_update
if /I "%MODE%"=="restart" goto do_restart
if /I "%MODE%"=="pages"  goto do_pages
if /I "%MODE%"=="jobs"   goto do_jobs
echo [ERROR] Unknown option "%MODE%". Use: dev, dev noreload, prod, stop, check, setup, setup clean, relock, update, restart, pages, jobs
goto fail

:: ============================================================
:do_dev
title %TAG% - DEV
call :guard_others
if errorlevel 1 goto fail
call :offer_stop
call :preflight
if errorlevel 1 goto fail

call :free_port 8080 BPORT
call :free_port 3001 FPORT
if not "%BPORT%"=="8080" echo [WARN] Port 8080 is busy - backend will use %BPORT%
if not "%FPORT%"=="3001" echo [WARN] Port 3001 is busy - frontend will use %FPORT%

if defined RELOAD (echo [..] Starting backend on :%BPORT% with hot-reload) else (echo [..] Starting backend on :%BPORT% without reload)
start "%TAG% DEV Backend :%BPORT%" /D "%BACKEND%" cmd /k ""%PY%" -m uvicorn main:app --app-dir "%BACKEND%" --host 0.0.0.0 --port %BPORT% %RELOAD%"

echo [..] Starting frontend on :%FPORT% - /api goes to :%BPORT%
set "API_TARGET=http://127.0.0.1:%BPORT%"
start "%TAG% DEV Frontend :%FPORT%" /D "%FRONTEND%" cmd /k "npm --prefix "%FRONTEND%" run dev -- --port %FPORT% --strictPort"

call :wait_health %BPORT%
if errorlevel 1 goto start_failed
start "" "http://localhost:%FPORT%"

echo.
echo  ================================================
echo   %TAG% DEV running
echo   Frontend : http://localhost:%FPORT%
echo   Backend  : http://localhost:%BPORT%
echo   API docs : http://localhost:%BPORT%/docs
echo  ================================================
echo   Stop: run this again and pick 4, or close the server windows.
echo.
pause
exit /b 0

:: ============================================================
:do_prod
title %TAG% - PROD
call :guard_others
if errorlevel 1 goto fail
call :offer_stop
call :preflight
if errorlevel 1 goto fail

echo [..] Building frontend - npm run build ...
pushd "%FRONTEND%"
call npm run build
set "BUILD_RC=%errorlevel%"
popd
if not "%BUILD_RC%"=="0" (
    echo [ERROR] Frontend build failed - see the output above.
    goto fail
)
if not exist "%FRONTEND%\dist\index.html" (
    echo [ERROR] Build finished but frontend\dist\index.html is missing.
    goto fail
)
echo [OK] Frontend built into frontend\dist

call :free_port 8080 BPORT
call :free_port 3001 FPORT
if not "%BPORT%"=="8080" echo [WARN] Port 8080 is busy - backend will use %BPORT%
if not "%FPORT%"=="3001" echo [WARN] Port 3001 is busy - frontend will use %FPORT%

:: One process, no reload: the Report / SAP / Get Data schedulers start in the
:: app lifespan, so multiple workers would run every scheduled job N times.
:: The backend also serves frontend\dist, so :%BPORT%/login works as well.
echo [..] Starting backend on :%BPORT%
set "ARS_STATIC_DIR=%FRONTEND%\dist"
start "%TAG% PROD Backend :%BPORT%" /D "%BACKEND%" cmd /k ""%PY%" -m uvicorn main:app --app-dir "%BACKEND%" --host 0.0.0.0 --port %BPORT%"

:: vite preview serves the built frontend\dist (no hot reload) and uses the same
:: /api proxy as the dev server (vite.config.js server.proxy -> API_TARGET).
echo [..] Starting frontend on :%FPORT% - serving frontend\dist, /api goes to :%BPORT%
set "API_TARGET=http://127.0.0.1:%BPORT%"
start "%TAG% PROD Frontend :%FPORT%" /D "%FRONTEND%" cmd /k "npm --prefix "%FRONTEND%" run preview -- --port %FPORT% --strictPort"

call :wait_health %BPORT%
if errorlevel 1 goto start_failed
call :start_jobs
start "" "http://localhost:%FPORT%"

echo.
echo  ================================================
echo   %TAG% PROD running
echo   Frontend : http://localhost:%FPORT%
echo   Backend  : http://localhost:%BPORT%
echo   API docs : http://localhost:%BPORT%/docs
echo  ================================================
echo   Stop: run this again and pick 4, or close the server windows.
echo.
pause
exit /b 0

:: ============================================================
:do_stop
title %TAG% - STOP
call :ars_procs stop
echo.
pause
exit /b 0

:: ============================================================
:do_check
title %TAG% - CHECK
call :ars_procs check
if not errorlevel 1 echo [OK] No %TAG% servers running.
call :other_backends
if not errorlevel 1 echo [OK] No ARS backend running from any other folder.
echo.
pause
exit /b 0

:: ============================================================
:do_setup
title %TAG% - SETUP
call :run_setup Setup %CLEAN%
if errorlevel 1 goto fail
echo.
pause
exit /b 0

:: ============================================================
:do_relock
title %TAG% - RELOCK
call :run_setup Relock
if errorlevel 1 goto fail
echo.
pause
exit /b 0

:: ============================================================
:: UPDATE (2026-12-14): one safe command for a prod update.
::   1. refuse while a listing run / background job / Get Data load is running (a restart kills it)
::   2. fetch, show the new commits, ask           - nothing is changed before this answer
::   3. local changes -> a stash backup (kept: git stash list / git stash apply)
::   4. git pull --ff-only (never a merge commit here)
::   5. stop this folder's servers, normal PROD start (setup check, frontend build, backend, /health)
:do_update
title %TAG% - UPDATE
where git >nul 2>&1
if errorlevel 1 (
    echo [ERROR] git is not installed or not on PATH.
    goto fail
)
pushd "%ROOT%"
git rev-parse --is-inside-work-tree >nul 2>&1
if errorlevel 1 (
    echo [ERROR] %ROOT% is not a git checkout - update it by hand.
    popd & goto fail
)

:: 1. nothing may be running
if not exist "%VENV_PY%" goto update_nocheck
"%VENV_PY%" "%ROOT%tools\launcher\busy_check.py"
set "BUSY_RC=%errorlevel%"
if "%BUSY_RC%"=="0" goto update_fetch
if "%BUSY_RC%"=="2" (
    echo [ERROR] Work is running - see the BUSY lines above. A restart now would kill it.
    echo         Nothing was changed. Update when it has finished.
    popd & goto fail
)
if "%BUSY_RC%"=="3" (
    echo [WARN] Long SQL from this server is running - see above. A restart cuts it off.
    choice /C CX /N /M "  [C] Continue anyway   [X] Cancel : "
    if errorlevel 2 (popd & goto fail)
    goto update_fetch
)
choice /C CX /N /M "  Could not check the database. [C] Continue anyway   [X] Cancel : "
if errorlevel 2 (popd & goto fail)
goto update_fetch
:update_nocheck
echo [WARN] backend\venv is missing - cannot check for running work.
choice /C CX /N /M "  [C] Continue anyway   [X] Cancel : "
if errorlevel 2 (popd & goto fail)

:: 2. what is new (nothing changes before the user says yes)
:update_fetch
set "BRANCH="
for /f "delims=" %%B in ('git rev-parse --abbrev-ref HEAD') do set "BRANCH=%%B"
if "%BRANCH%"=="" set "BRANCH=HEAD"
if /I "%BRANCH%"=="HEAD" (
    echo [ERROR] This folder is not on a branch - detached HEAD. Update it by hand.
    popd & goto fail
)
echo [..] Fetching origin/%BRANCH% ...
git fetch origin %BRANCH%
if errorlevel 1 (
    echo [ERROR] git fetch failed - check the network / GitHub login. Nothing was changed.
    popd & goto fail
)
set "NLOCAL=0"
for /f %%N in ('git rev-list --count origin/%BRANCH%..HEAD') do set "NLOCAL=%%N"
if not "%NLOCAL%"=="0" (
    echo [ERROR] This folder has %NLOCAL% commit^(s^) that are not on origin/%BRANCH%:
    git log --oneline -n 10 origin/%BRANCH%..HEAD
    echo         A pull would need a merge. Nothing was changed. Ask the developer.
    popd & goto fail
)
set "NNEW=0"
for /f %%N in ('git rev-list --count HEAD..origin/%BRANCH%') do set "NNEW=%%N"
if not "%NNEW%"=="0" goto update_show
echo [OK] Already up to date - nothing to pull.
popd
choice /C YN /M "  Restart PROD anyway"
if errorlevel 2 (echo. & pause & exit /b 0)
goto do_restart
:update_show
echo [..] %NNEW% new commit^(s^) on origin/%BRANCH%:
git log --oneline -n 20 HEAD..origin/%BRANCH%
choice /C YN /M "  Pull these and restart PROD"
if errorlevel 2 (popd & goto fail)

:: 3. local changes -> stash backup (kept; never silently deleted)
set "STASHED=0"
:: count the lines here: a "find" on PATH may be Git's find, not Windows' find.exe
set "NCHG=0"
for /f "delims=" %%C in ('git status --porcelain --untracked-files^=no') do set /a "NCHG+=1"
if "%NCHG%"=="0" goto update_pull
echo [WARN] This folder has %NCHG% changed file^(s^):
git status --short --untracked-files=no
choice /C YN /M "  Save them as a stash backup and continue"
if errorlevel 2 (popd & goto fail)
git stash push -m "backup before update %DATE% %TIME%"
if errorlevel 1 (
    echo [ERROR] git stash failed. Nothing was pulled.
    popd & goto fail
)
set "STASHED=1"
echo [OK] Saved. To see it: git stash list    To get it back: git stash apply

:: 4. + 5. The pull may change THIS file, and cmd reads a running batch file from disk line by line.
:: So the pull and the hand-off to the (new) file are one block: cmd reads the whole block before it runs it,
:: and nothing of the old file is read after the pull.
:update_pull
(
    git pull --ff-only origin %BRANCH%
    if errorlevel 1 (
        echo [ERROR] git pull failed - see the message above. Nothing was pulled.
        if "%STASHED%"=="1" echo         Your local changes are in the stash: git stash list, git stash apply
        popd
        echo.
        pause
        exit /b 1
    )
    echo [OK] Code updated:
    git log --oneline -1
    popd
    call "%ROOT%START_SERVERS.cmd" restart
    exit /b
)

:: ============================================================
:: RESTART: stop this folder's servers, then the normal PROD start.
:do_restart
title %TAG% - RESTART
call :ars_procs stop
ping -n 3 127.0.0.1 >nul
goto do_prod

:: ============================================================
:: PAGES (2026-12-15): restart the backend and the frontend, leave the jobs window alone.
:: Refuses while work runs that lives in the backend itself (listing run, DO / BDC job ...).
:do_pages
title %TAG% - PAGES
if not exist "%VENV_PY%" (
    echo [ERROR] backend\venv is missing - run option 6 SETUP first.
    goto fail
)
set "PARTS=pages"
call :jobs_on
if errorlevel 10 goto pages_check
set "PARTS=all"
echo [WARN] The second process is switched off on this server ^(ARS, Settings - Server^).
echo        So this is a full restart: it also ends running Get Data loads, reports and mails.
choice /C CX /N /M "  [C] Continue anyway   [X] Cancel : "
if errorlevel 2 goto fail
:pages_check
"%VENV_PY%" "%ROOT%tools\launcher\busy_check.py" --pages
set "BUSY_RC=%errorlevel%"
if "%BUSY_RC%"=="0" goto pages_go
if "%BUSY_RC%"=="2" (
    echo [ERROR] Work is running - see the BUSY lines above. A restart now would kill it.
    echo         Nothing was changed. Restart when it has finished.
    goto fail
)
if "%BUSY_RC%"=="3" echo [WARN] Long SQL from this server is running - see above. It may belong to the jobs window, which goes on.
if "%BUSY_RC%"=="1" echo [WARN] Could not check the database for running work.
choice /C CX /N /M "  [C] Continue   [X] Cancel : "
if errorlevel 2 goto fail
:pages_go
call :ars_procs stop
ping -n 3 127.0.0.1 >nul
goto do_prod

:: ============================================================
:: JOBS (2026-12-15): start the jobs window alone, for example after somebody closed it.
:do_jobs
title %TAG% - JOBS
call :preflight
if errorlevel 1 goto fail
call :jobs_on
if not errorlevel 10 (
    echo [ERROR] The second process is switched off on this server ^(ARS, Settings - Server^).
    goto fail
)
call :start_jobs
echo [OK] The jobs window runs: "%TAG% PROD Jobs". A second one is never started.
echo.
pause
exit /b 0

:: ============================================================
:start_failed
echo.
echo [ERROR] The backend did not answer within 2 minutes - it has not started.
echo         Its window "%TAG% ... :%BPORT%" shows the reason.
echo         Fix it, stop this folder's servers - option 4 - and start again.
goto fail

:fail
echo.
pause
exit /b 1

:: ============================================================
::  helpers
:: ============================================================

:: run_setup <Preflight|Setup|Relock> [-Clean] : tools\launcher\setup.ps1
:run_setup
if not exist "%SETUP_PS1%" (
    echo [ERROR] %SETUP_PS1% is missing - this folder's code is incomplete.
    exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%SETUP_PS1%" -Mode %~1 %~2
exit /b %errorlevel%

:: preflight : install whatever is missing or out of date, then use backend\venv.
:: Never falls back to another Python - wrong package versions break things later.
:preflight
call :run_setup Preflight
if errorlevel 1 exit /b 1
set "PY=%VENV_PY%"
exit /b 0

:: jobs_on : errorlevel 10 = the second process is switched on (JOBS_PROCESS in backend\.env)
:jobs_on
"%VENV_PY%" "%BACKEND%\jobs_main.py" --switch
exit /b %errorlevel%

:: start_jobs : the jobs window, when the second process is switched on and not running yet
:start_jobs
"%VENV_PY%" "%BACKEND%\jobs_main.py" --needed
if not errorlevel 10 exit /b 0
echo [..] Starting the jobs window - Get Data loads, reports, SAP pulls, mails
start "%TAG% PROD Jobs" /D "%BACKEND%" cmd /k ""%ROOT%tools\launcher\jobs_loop.cmd" "%VENV_PY%" "%BACKEND%\jobs_main.py""
exit /b 0

:: guard_others : warn when an ARS backend from ANOTHER folder is running.
:: Same database = every scheduled job runs twice, and a starting backend marks
:: the other one's running MSA jobs as failed. errorlevel 1 = user cancelled.
:guard_others
call :other_backends
if not errorlevel 1 exit /b 0
echo          If its backend\.env points to the same database, every scheduled
echo          SAP / Get Data / report job will run twice.
echo          Best: stop it first - START_SERVERS.cmd in THAT folder, option 4.
choice /C CX /N /M "  [C] Continue anyway   [X] Cancel : "
if errorlevel 2 exit /b 1
exit /b 0

:: other_backends : list uvicorn main:app backends whose command line does NOT
:: contain this folder's path. errorlevel 1 if any.
:other_backends
set "ARS_ROOT=%ROOT%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$r=$env:ARS_ROOT; $p=@(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -match 'uvicorn\s+main:app' }); $ids=@($p | ForEach-Object { $_.ProcessId }); $o=@($p | Where-Object { $ids -notcontains $_.ParentProcessId -and $_.CommandLine.IndexOf($r,[StringComparison]::OrdinalIgnoreCase) -lt 0 }); if(-not $o.Count){ exit 0 }; Write-Host '[WARN] An ARS backend is already running from another folder:'; foreach($x in $o){ $m=[regex]::Match($x.CommandLine,'[A-Za-z]:\\[^\x22\s]*?(?=\\backend)'); $f=if($m.Success){$m.Value}else{'(folder not shown)'}; Write-Host ('         {0}   (PID {1})' -f $f, $x.ProcessId) }; exit 1"
exit /b %errorlevel%

:: offer_stop : if this folder's servers are already up, offer to stop them first
:offer_stop
call :ars_procs check
if not errorlevel 1 exit /b 0
choice /C YN /M "  Stop them before starting"
if errorlevel 2 (
    echo [..] Leaving them running - new servers will take the next free ports.
    exit /b 0
)
call :ars_procs stop
ping -n 3 127.0.0.1 >nul
exit /b 0

:: ars_procs <check|stop> : find this folder's server processes (cmd windows,
:: python/uvicorn, node/vite, the jobs window) by their command line containing ROOT.
:: PARTS=pages leaves the jobs window and what it runs alone.
:: check -> lists them, errorlevel 1 if any.  stop -> kills each process tree.
:ars_procs
set "ARS_ACTION=%~1"
set "ARS_ROOT=%ROOT%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$r=$env:ARS_ROOT; $p=@(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and @('cmd.exe','python.exe','node.exe') -contains $_.Name -and $_.CommandLine -and $_.CommandLine.IndexOf($r,[StringComparison]::OrdinalIgnoreCase) -ge 0 -and $_.CommandLine -match $(if($env:PARTS -eq 'pages'){'uvicorn\s+main:app|vite|run dev|run preview'}else{'uvicorn\s+main:app|vite|run dev|run preview|jobs_main\.py'}) }); if($env:ARS_ACTION -eq 'check'){ if(-not $p.Count){ exit 0 }; Write-Host ('[WARN] {0} servers already running ({1} processes):' -f $env:TAG, $p.Count); $p | ForEach-Object { Write-Host ('         PID {0,-6} {1}' -f $_.ProcessId, $_.Name) }; exit 1 }; if(-not $p.Count){ Write-Host ('[OK] No {0} servers running.' -f $env:TAG); exit 0 }; foreach($x in $p){ Write-Host ('[..] Stopping PID {0,-6} {1}' -f $x.ProcessId, $x.Name); taskkill /PID $x.ProcessId /T /F *> $null }; Write-Host ('[OK] Stopped {0} {1} server processes.' -f $p.Count, $env:TAG)"
exit /b %errorlevel%

:: free_port <start> <outVar> : first port >= start with no LISTENING socket
:free_port
set /a "_p=%~1"
:free_port_loop
netstat -ano | findstr /C:":%_p% " | findstr /C:"LISTENING" >nul
if not errorlevel 1 (
    set /a "_p+=1"
    goto free_port_loop
)
set "%~2=%_p%"
exit /b 0

:: wait_health <port> : poll /health for up to 2 minutes. errorlevel 1 = no answer.
:wait_health
echo [..] Waiting for backend /health on :%~1 ...
set /a "TRIES=0"
:wait_health_loop
curl.exe -s -f -o nul "http://127.0.0.1:%~1/health" >nul 2>&1
if not errorlevel 1 goto wait_health_ok
set /a "TRIES+=1"
if %TRIES% GEQ 60 exit /b 1
ping -n 3 127.0.0.1 >nul
goto wait_health_loop
:wait_health_ok
echo [OK] Backend is up:
curl.exe -s "http://127.0.0.1:%~1/health/deep"
echo.
exit /b 0
