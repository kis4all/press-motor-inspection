@echo off
rem Motor current real-time viewer (LeCroy WaveRunner HRO 64Zi, C4)
cd /d "%~dp0"
".venv\Scripts\python.exe" viewer.py %*
if errorlevel 1 pause
