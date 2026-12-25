@echo off
rem ScopeOS launcher for Windows. Double-click this file, or run it from any terminal.
rem Installs the backend Python packages on first run, then starts the app.
setlocal
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo [scopeos] ERROR: Python was not found.
  echo [scopeos] Install Python 3.12 or 3.13 from https://www.python.org/downloads/
  echo [scopeos] and tick "Add python.exe to PATH" during setup, then run this file again.
  goto :end
)

echo [scopeos] Using Python: %PY%
%PY% -c "import fastapi, uvicorn, httpx, openai, pydantic, pydantic_settings, dotenv" >nul 2>nul
if errorlevel 1 (
  echo [scopeos] Backend packages are missing. Installing them now ^(first run only, can take a minute^)...
  %PY% -m pip install -r backend\requirements.txt
  if errorlevel 1 (
    echo.
    echo [scopeos] ERROR: The package install failed. Read the messages above.
    echo [scopeos] If they mention pydantic-core, fastapi, or "no matching distribution",
    echo [scopeos] your Python is too new for some packages. Install Python 3.12 or 3.13 and try again.
    goto :end
  )
  echo [scopeos] Packages installed.
)

%PY% run.py

:end
echo.
echo [scopeos] Press any key to close this window.
pause >nul
endlocal
