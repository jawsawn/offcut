@echo off
cd /d "%~dp0"
title Offcut
if not exist ".venv\installed" (
  echo First run: setting things up. This takes a minute or two...
  python -m venv .venv || goto fail
  ".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt || goto fail
  echo ok> ".venv\installed"
)
".venv\Scripts\python.exe" app.py --open
pause
exit /b
:fail
echo.
echo Setup failed. Make sure Python 3.10 or newer is installed, then try again.
pause
