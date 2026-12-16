@echo off
rem tick.cmd: the Phase2 tick, run every minute by Task Scheduler.
rem No pause at the end: nobody is watching its window.
rem
rem     tick.cmd                  the tick
rem     tick.cmd --dry-run        what is due, doing nothing
rem     tick.cmd --send NAME      send one out row now
rem     tick.cmd --try            put a small test file over SFTP
setlocal

rem R 3.2.2's Rscript on this machine.
set "RSCRIPT=C:\path\to\R-3.2.2\bin\x64\Rscript.exe"

"%RSCRIPT%" "%~dp0tick.r" %*
exit /b %ERRORLEVEL%
