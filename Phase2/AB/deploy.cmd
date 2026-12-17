@echo off
rem deploy.cmd: installs Phase2 on AB. Run it from this folder, by double
rem click or from a prompt, after putting the config folder in place.
rem Safe to run again: each step checks before it changes anything, and the
rem scheduled task is replaced, not doubled.
rem
rem   1. finds Python (the one on PATH, or deploy.cmd C:\path\to\python.exe)
rem   2. installs paramiko if it is missing (requirements.txt)
rem   3. local_settings.py: made from the example if missing, then stops
rem   4. runs every self-test
rem   5. tick.py --check: the lists, example values left, folders, login
rem   6. registers the "Phase2 AB tick" task, every minute
rem   7. tick.py --dry-run: what the tick would do now
setlocal
cd /d "%~dp0"
set "TASK=Phase2 AB tick"
echo.
echo == Phase2 AB deploy, in %CD%
echo.

rem -- 1. Python
set "PY=%~1"
if not defined PY (
  for /f "delims=" %%p in ('python -c "import sys; print(sys.executable)" 2^>nul') do set "PY=%%p"
)
if not defined PY (
  echo XX  Python not found on PATH: run   deploy.cmd C:\path\to\python.exe
  goto :fail
)
if not exist "%PY%" (
  echo XX  %PY% does not exist
  goto :fail
)
echo ok  Python: %PY%

rem -- 2. paramiko
"%PY%" -c "import paramiko" >nul 2>&1
if errorlevel 1 (
  echo ..  installing paramiko
  "%PY%" -m pip install -r requirements.txt
  "%PY%" -c "import paramiko" >nul 2>&1
  if errorlevel 1 (
    echo !!  paramiko could not be installed: SFTP will not work.
    echo     Install it by hand, or set XFER = "curl" in local_settings.py.
  ) else (
    echo ok  paramiko installed
  )
) else (
  echo ok  paramiko is there
)

rem -- 3. local_settings.py
if not exist local_settings.py (
  copy /y local_settings.py.example local_settings.py >nul
  echo XX  local_settings.py did not exist: it is made from the example.
  echo     Fill it in ^(account, password, SFTP host and port, UPLOAD_DIR,
  echo     the mail^), then run deploy.cmd again.
  goto :fail
)
echo ok  local_settings.py is there

rem -- 4. self-tests
for %%m in (settings logs mailer state schedule xfer curl_xfer jobs tick) do (
  "%PY%" %%m.py --self-test >"%TEMP%\phase2-selftest.txt" 2>&1
  if errorlevel 1 (
    type "%TEMP%\phase2-selftest.txt"
    echo XX  self-test %%m.py failed: see above
    goto :fail
  )
)
echo ok  every self-test passed

rem -- 5. config and login
echo ..  checking the lists and the login (tick.py --check)
"%PY%" tick.py --check
if errorlevel 1 (
  echo XX  the check failed: see above
  goto :fail
)

rem -- 6. the scheduled task
schtasks /create /tn "%TASK%" /sc minute /mo 1 /tr "\"%PY%\" \"%~dp0tick.py\"" /f >nul
if errorlevel 1 (
  echo XX  the task "%TASK%" could not be registered
  goto :fail
)
echo ok  task "%TASK%" registered: tick.py every minute, while you are logged on

rem -- 7. what it would do now
echo ..  what the tick would do now (tick.py --dry-run)
"%PY%" tick.py --dry-run

echo.
echo == done. The day's log: logs\phase2-YYYYMMDD.log, the transfers:
echo    logs\transfers-YYYYMMDD.csv. To stop:  schtasks /delete /tn "%TASK%" /f
echo.
pause
exit /b 0

:fail
echo.
echo == NOT deployed: fix the XX line above and run deploy.cmd again.
echo.
pause
exit /b 1
