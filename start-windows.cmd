@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv 2>nul || py -3 -m venv .venv 2>nul || python -m venv .venv || goto fail
)
".venv\Scripts\python.exe" -c "import sys; assert sys.version_info >= (3,11)" || goto fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
echo Open http://127.0.0.1:8000 in your browser once the server is running.
echo Press Ctrl+C here to stop the server.
set PORT=8000
".venv\Scripts\python.exe" -m tomato --demo
if errorlevel 1 goto fail
exit /b 0
:fail
echo Setup failed. Check Python 3.12, internet access and the error above.
pause
exit /b 1
