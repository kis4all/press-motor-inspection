@echo off
rem Press + motor inspection, one program (app.py). Options: --auto, --data-dir DIR
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo .venv not found. See README.md for setup.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" app.py %*
