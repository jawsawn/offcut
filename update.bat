@echo off
cd /d "%~dp0"
echo Getting the latest video downloader...
".venv\Scripts\python.exe" -m pip install -U --disable-pip-version-check "yt-dlp[default]"
echo.
echo Done. Close Offcut if it is running, then open start.bat again.
pause
