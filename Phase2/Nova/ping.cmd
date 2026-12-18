@echo off
rem ping.cmd: is the link to AB working, both ways? Sends a ping to AB and
rem lists the pings AB sent, with the minutes each took. Run ping.cmd on AB
rem too, then this again.
setlocal
call "%~dp0tick.cmd" --ping
echo.
pause
