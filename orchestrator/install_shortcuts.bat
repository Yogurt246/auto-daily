@echo off
rem ===================================================================
rem  install_shortcuts.bat  --  one-time setup (run as administrator)
rem  Rebuilds the one-click desktop entries so that double-clicking them
rem  goes through Task Scheduler instead of an elevated shortcut, which
rem  is what triggered the "security warning / unknown publisher" popup.
rem  Safe to run more than once.
rem ===================================================================
setlocal
cd /d "%~dp0"

set "PY=F:\Tools\ok-nte\data\apps\ok-nte\python\python.exe"
if not exist "%PY%" set "PY=python.exe"

echo Requesting administrator rights...
echo (If a security warning appears, uncheck "Always ask before opening this file",
echo  then click Open. This is the last time it should appear.)
echo.
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%PY%' -ArgumentList '\"%~dp0install_shortcuts.py\"' -Verb RunAs"
if errorlevel 1 (
  echo.
  echo Failed to elevate. Right-click install_shortcuts.py, then "Run as administrator".
  pause
)
endlocal
