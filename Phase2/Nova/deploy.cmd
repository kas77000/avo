@echo off
rem deploy.cmd: installs Phase2 on Nova. Run it from this folder, by double
rem click or from a prompt, after putting the config folder in place.
rem Safe to run again: each step checks before it changes anything, and the
rem scheduled task is replaced, not doubled.
rem
rem   1. finds R 3.2.2's Rscript (deploy.cmd C:\path\to\Rscript.exe, else the
rem      one on PATH, else the usual install folders) and writes rscript.cmd
rem   2. settings.r: made from the example if missing, then stops
rem   3. runs the self-tests
rem   4. tick.cmd --check: the lists, example values left, folders, the key,
rem      the login to the hub (its key saved the first time)
rem   5. registers the "Phase2 Nova tick" task, every minute
rem   6. tick.cmd --dry-run: what the tick would do now
setlocal
cd /d "%~dp0"
set "TASK=Phase2 Nova tick"
echo.
echo == Phase2 Nova deploy, in %CD%
echo.

rem -- 1. Rscript
set "RS=%~1"
if not defined RS for /f "delims=" %%p in ('where Rscript 2^>nul') do if not defined RS set "RS=%%p"
if not defined RS for /d %%d in ("C:\Program Files\R\R-3.2.2" "C:\R\R-3.2.2" "%USERPROFILE%\R-3.2.2" "%USERPROFILE%\Documents\R\R-3.2.2") do (
  if not defined RS if exist "%%~d\bin\x64\Rscript.exe" set "RS=%%~d\bin\x64\Rscript.exe"
)
if not defined RS (
  echo XX  Rscript not found: run   deploy.cmd C:\path\to\R-3.2.2\bin\x64\Rscript.exe
  goto :fail
)
if not exist "%RS%" (
  echo XX  %RS% does not exist
  goto :fail
)
> rscript.cmd echo set "RSCRIPT=%RS%"
echo ok  Rscript: %RS% ^(kept in rscript.cmd^)

rem -- 2. settings.r
if not exist settings.r (
  copy /y settings.r.example settings.r >nul
  echo XX  settings.r did not exist: it is made from the example.
  echo     Fill it in ^(the hub's host, port, account, key file, target
  echo     prefix, the mail^), then run deploy.cmd again.
  goto :fail
)
echo ok  settings.r is there

rem -- 3. self-tests
for %%f in (p2_common.r tick.r) do (
  "%RS%" %%f --self-test >"%TEMP%\phase2-selftest.txt" 2>&1
  if errorlevel 1 (
    type "%TEMP%\phase2-selftest.txt"
    echo XX  self-test %%f failed: see above
    goto :fail
  )
)
echo ok  every self-test passed

rem -- 4. config, key and login
echo ..  checking the lists and the login (tick.cmd --check)
call "%~dp0tick.cmd" --check
if errorlevel 1 (
  echo XX  the check failed: see above
  goto :fail
)

rem -- 5. the scheduled task
schtasks /create /tn "%TASK%" /sc minute /mo 1 /tr "\"%~dp0tick.cmd\"" /f >nul
if errorlevel 1 (
  echo XX  the task "%TASK%" could not be registered
  goto :fail
)
echo ok  task "%TASK%" registered: tick.cmd every minute, while you are logged on

rem -- 6. what it would do now
echo ..  what the tick would do now (tick.cmd --dry-run)
call "%~dp0tick.cmd" --dry-run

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
