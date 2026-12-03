@echo off
REM Starts FacykeOS (Flask API + Streamlit dashboard). Double-click to run.
cd /d "%~dp0"
REM Do not add a background helper here (start /b ... timeout): it shares this console and froze the start on one Windows 11 machine.
echo FacykeOS will be at http://localhost:8501 once it says "Starting Dashboard". Open that address in your browser.
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\start.ps1"
echo.
echo FacykeOS stopped.
pause
