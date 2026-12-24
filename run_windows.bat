@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto :install

set "PY="
for %%C in (py python python3) do (
  if not defined PY (
    %%C -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && set "PY=%%C"
  )
)
if not defined PY goto :nopython
%PY% -m venv .venv || goto :fail

:install
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :fail
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 0.0.0.0 --port 8088
pause
exit /b

:nopython
echo.
echo Python 3.11 or newer was not found on this PC.
echo 1. Download it from https://www.python.org/downloads/windows/
echo 2. In the installer, tick "Add python.exe to PATH".
echo 3. Close this window and run run_windows.bat again.
pause
exit /b 1

:fail
echo.
echo Installation failed. Read the error above. The first run needs internet.
pause
exit /b 1
