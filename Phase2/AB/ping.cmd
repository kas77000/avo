@echo off
rem ping.cmd: is the link to Nova working, both ways? Sends a ping to Nova and
rem lists the pings Nova sent, with the minutes each took. Run ping.cmd on
rem Nova too, then this again.
setlocal
python "%~dp0tick.py" --ping
echo.
pause
