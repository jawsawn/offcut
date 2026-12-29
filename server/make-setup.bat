@echo off
cd /d "%~dp0.."
if not exist ".venv\installed" (
  echo Run start.bat once first, then try again.
  pause
  exit /b
)
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check bcrypt
".venv\Scripts\python.exe" server\make-setup.py
pause
