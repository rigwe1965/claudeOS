@echo off
REM Stops FacykeOS (Flask + Streamlit).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\stop.ps1"
pause
