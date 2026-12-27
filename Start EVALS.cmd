@echo off
setlocal
cd /d "%~dp0"
set "PYTHON=python"
if exist ".venv\Scripts\python.exe" set "PYTHON=.venv\Scripts\python.exe"
if "%~1"=="" (
  "%PYTHON%" preview.py desktop
  if errorlevel 1 pause
  exit /b
)
"%PYTHON%" preview.py %*
