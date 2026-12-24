@echo off
cd /d "%~dp0"
if not exist .venv ( py -3 -m venv .venv || goto :fail )
call .venv\Scripts\activate
pip install -r requirements.txt || goto :fail
python -m uvicorn app.main:app --host 0.0.0.0 --port 8088
pause
exit /b
:fail
echo Installation failed. Check that Python 3.11 or newer is installed.
pause
