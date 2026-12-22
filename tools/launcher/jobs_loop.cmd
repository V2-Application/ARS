@echo off
:: The jobs window (START_SERVERS.cmd prod / restart / jobs): runs backend\jobs_main.py and starts it again
:: 10 seconds after it ended, however it ended - except exit code 0 (switched off, or Ctrl+C) and
:: 3 (another jobs window of this folder is running).
::   jobs_loop.cmd <python.exe> <jobs_main.py>
:again
"%~1" "%~2"
set "RC=%errorlevel%"
if "%RC%"=="0" echo [OK] The jobs process has ended. Start it again: START_SERVERS.cmd jobs & exit /b 0
if "%RC%"=="3" echo [WARN] Nothing to do here - close this window. & exit /b 0
echo [WARN] %DATE% %TIME% The jobs process stopped (code %RC%). It starts again in 10 seconds.
ping -n 11 127.0.0.1 >nul
goto again
