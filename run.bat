@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [yhShell] .venv not found. Run setup.ps1 first.
  pause
  exit /b 1
)
rem Dev launcher: restart automatically when app.py / yhshell / web change.
".venv\Scripts\python.exe" dev_watch.py
if errorlevel 1 pause
