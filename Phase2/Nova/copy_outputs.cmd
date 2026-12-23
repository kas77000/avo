@echo off
setlocal
rem Copies limitUpDown.csv and TradingData.csv to every Nova environment.
rem Fill in the two input paths and STATIC below. An empty input is skipped.
rem Each copy goes to a .tmp name first, then is renamed, so Nova never
rem reads a half-written file.

set "LULD_IN="
set "TD_IN="

rem The share folder that holds the Test, pilot and prod folders.
set "STATIC=\\server\share\folder"
set FAILED=0

if "%LULD_IN%"=="" (
  echo --  LULD: no input set, skipped
) else (
  call :copy "%LULD_IN%" "%STATIC%\Test\ENT\AP\NOVA\HistoData\limitUpDown.csv"
  call :copy "%LULD_IN%" "%STATIC%\pilot\ENT\AP\NOVA\HistoData\limitUpDown.csv"
  call :copy "%LULD_IN%" "%STATIC%\prod\ENT\AP\NOVA\HistoData\limitUpDown.csv"
)

if "%TD_IN%"=="" (
  echo --  TD: no input set, skipped
) else (
  call :copy "%TD_IN%" "%STATIC%\pilot\ENT\AP\NOVA\TradingData.csv"
  call :copy "%TD_IN%" "%STATIC%\prod\ENT\AP\NOVA\TradingData.csv"
)

echo.
if %FAILED%==0 (echo All copies done.) else (echo SOME COPIES FAILED, see XX above.)
pause
exit /b %FAILED%

:copy
if not exist "%~1" (
  echo XX  input not found: %~1
  set FAILED=1
  exit /b 1
)
copy /y "%~1" "%~2.tmp" >nul 2>&1 && move /y "%~2.tmp" "%~2" >nul 2>&1
if errorlevel 1 (
  echo XX  could not write %~2
  del "%~2.tmp" >nul 2>&1
  set FAILED=1
  exit /b 1
)
echo ok  %~1 -^> %~2
exit /b 0
