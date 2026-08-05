@echo off
rem Shade Tracker HK — Windows launcher. Double-click to start.
rem Needs Python 3 installed (python.org). Everything else is built in.
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 desktop.py
) else (
    python desktop.py
)
if %errorlevel% neq 0 (
    echo.
    echo Could not start. Is Python 3 installed? https://www.python.org/downloads/
    pause
)
