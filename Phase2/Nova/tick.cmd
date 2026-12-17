@echo off
rem tick.cmd: the Phase2 tick, run every minute by Task Scheduler.
rem No pause at the end: nobody is watching its window.
rem
rem     tick.cmd                  the tick
rem     tick.cmd --dry-run        what is due, doing nothing
rem     tick.cmd --send NAME      send one out row now
rem     tick.cmd --check          the lists, the folders, the login
rem     tick.cmd --try            put a small test file over SFTP
setlocal

rem R 3.2.2's Rscript: rscript.cmd beside this file, written by deploy.cmd
rem (set "RSCRIPT=C:\...\Rscript.exe"); else the Rscript on PATH.
set "RSCRIPT=Rscript"
if exist "%~dp0rscript.cmd" call "%~dp0rscript.cmd"

"%RSCRIPT%" "%~dp0tick.r" %*
exit /b %ERRORLEVEL%
