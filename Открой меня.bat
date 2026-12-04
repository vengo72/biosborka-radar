@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-Radar.ps1" %*
if errorlevel 1 (
  echo Radar installation failed. See the message above.
  pause
  exit /b 1
)
pause
